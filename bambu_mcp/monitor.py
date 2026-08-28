"""Long-running watcher: subscribe to every configured printer and alert.

The printer's own .log files are encrypted by Bambu and unreadable locally, so
the MQTT report stream is the only usable fault source. Events are also
appended as JSONL on the NAS, giving a readable history the encrypted logs can
never provide - and that the MCP server reads back via bambu_recent_events.

Run:  python -m bambu_mcp.monitor
"""

import json
import logging
import shutil
import ssl
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import paho.mqtt.client as mqtt

from . import diagnose as dg
from . import filament as fl
from . import maintenance as mt
from .config import load_config, setup_logging
from .models import hms_code
from .notify import Notifier, Rules
from .printer import BambuPrinter

logger = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc).astimezone()


class Watcher:
    """Tracks one printer and turns report deltas into events."""

    def __init__(self, spec, cfg, notifier, rules):
        self.spec = spec
        self.cfg = cfg
        self.notify = notifier
        self.rules = rules

        self.events_dir = cfg.nas_path(spec.name, "events")
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self.statefile = Path(cfg.state_dir).expanduser() / f"{spec.name}.json"
        self.state = self._load_state()
        self.last_msg = 0.0
        self.last_snapshot = 0.0

    # ---------------------------------------------------------------- state

    def _load_state(self) -> dict:
        try:
            return json.loads(self.statefile.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {"hms": [], "gcode_state": None, "print_error": 0}

    def _save_state(self):
        self.statefile.parent.mkdir(parents=True, exist_ok=True)
        self.statefile.write_text(json.dumps(self.state, indent=2))

    # ------------------------------------------------------------ snapshot

    # The state file holds only what delta detection needs - hms, gcode_state,
    # print_error. Nothing that a dashboard wants (temperatures, progress, AMS
    # trays) ever reached disk, so a reader had no way to show a printer's
    # CURRENT condition without opening a second MQTT connection - and a second
    # client makes both machines return empty reports with no error at all.
    # So the monitor, which already owns the only connection, writes it down.
    SNAPSHOT_EVERY_SECONDS = 20

    def snapshot_path(self) -> Path:
        return Path(self.cfg.state_dir).expanduser() / f"snapshot-{self.spec.name}.json"

    def write_snapshot(self, p: dict, force: bool = False):
        """Persist the fields a dashboard needs, throttled.

        Reports arrive several times a second while printing; writing each one
        would hammer the NAS for no benefit. A state change forces a write so
        the transition is never missed.
        """
        if not self.cfg.state_dir:
            return
        now_s = time.time()
        if not force and now_s - self.last_snapshot < self.SNAPSHOT_EVERY_SECONDS:
            return
        self.last_snapshot = now_s

        # Merge into the previous snapshot: the printer sends a full dump on
        # request and thin DELTAS afterwards, so a report carrying only
        # nozzle_temper must not blank the progress that arrived a second ago.
        try:
            prev = json.loads(self.snapshot_path().read_text())
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            prev = {}

        keep = ("gcode_state", "subtask_name", "gcode_file", "mc_percent",
                "mc_remaining_time", "layer_num", "total_layer_num",
                "nozzle_temper", "nozzle_target_temper", "bed_temper",
                "bed_target_temper", "chamber_temper", "job_id", "lan_task_id",
                "print_error", "wifi_signal")
        fields = dict(prev.get("fields") or {})
        for k in keep:
            if k in p:
                fields[k] = p[k]

        trays = fl.trays_from_report(p)
        snap = {
            "printer": self.spec.name,
            "vendor": "bambu",
            "ts": now().isoformat(),
            "fields": fields,
            # Only overwrite trays when this report actually carried them.
            "trays": [{"key": t["_key"], "type": t.get("tray_type") or "",
                       "colour": t.get("tray_color") or "",
                       "remain": t.get("remain", -1)}
                      for t in trays] if trays else (prev.get("trays") or []),
        }
        try:
            self.snapshot_path().parent.mkdir(parents=True, exist_ok=True)
            self.snapshot_path().write_text(json.dumps(snap, indent=2))
        except OSError as e:                      # NAS unmounted, disk full
            logger.warning("%s: cannot write snapshot: %s", self.spec.name, e)

    def event(self, kind: str, **detail):
        rec = {"ts": now().isoformat(), "printer": self.spec.name,
               "kind": kind, **detail}
        with (self.events_dir / f"{now():%Y-%m}.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
        logger.info("%s", json.dumps(rec))

    # ----------------------------------------------------------------- mqtt

    def client(self) -> mqtt.Client:
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                        client_id=f"monitor-{self.spec.name}")
        c.username_pw_set("bblp", self.spec.access_code)
        c.tls_set(cert_reqs=ssl.CERT_NONE)
        c.tls_insecure_set(True)
        c.on_connect = self._on_connect
        c.on_message = self._on_message
        c.reconnect_delay_set(min_delay=5, max_delay=120)
        return c

    def _on_connect(self, client, _u, _f, rc, _p=None):
        if rc != 0:
            logger.error("%s: connect refused rc=%s", self.spec.name, rc)
            return
        client.subscribe(f"device/{self.spec.serial}/report")
        client.publish(f"device/{self.spec.serial}/request",
                       json.dumps({"pushing": {"sequence_id": "1",
                                               "command": "pushall"}}))
        logger.info("%s: connected", self.spec.name)

    def _on_message(self, _c, _u, msg):
        self.last_msg = time.time()
        try:
            data = json.loads(msg.payload)
        except json.JSONDecodeError:
            return
        block = data.get("print")
        if isinstance(block, dict):
            self.inspect(block)

    # ------------------------------------------------------------- analysis

    # ------------------------------------------------------------ filament

    def charge_filament(self, job: str, report: dict):
        """Bill a finished job's filament to the slots that supplied it.

        The P1S does not decrement its own figures, so without this a spool
        silently empties. Failures here must never take the monitor down - a
        missing 3mf is not worth losing fault alerting over.
        """
        try:
            trays = fl.trays_from_report(report)
            if not trays:
                return
            led = fl.load_ledger(self.cfg, self.spec.name)
            fl.sync_slots(led, trays)

            printer = BambuPrinter(self.spec)
            path = fl.find_job_file(printer, job)
            if path is None:
                logger.warning("%s: no .3mf found for job %r - not charged",
                               self.spec.name, job)
                return

            data = printer.download_bytes(path)
            info = fl.parse_slice_info(data)
            charged = fl.apply_job(led, info, trays)
            fl.save_ledger(self.cfg, self.spec.name, led)

            for c in charged:
                self.event("filament_used", slot=c["slot"],
                           grams=round(c["grams"], 2), color=c["color"])

            for row in fl.report(led):
                if row["low"]:
                    self.notify.send(
                        f"{self.spec.name}: slot {row['slot']} running low",
                        f"{row['type']} {row['color']} is at about "
                        f"{row['remaining_pct']:.0f}% "
                        f"({row['remaining_g']:.0f}g left).\n\n"
                        "Estimated from slicer figures - check the spool.",
                        priority="high", tags="warning")
        except Exception as e:                      # never break the monitor
            logger.warning("%s: filament accounting failed: %s",
                           self.spec.name, e)

    def clock_maintenance(self):
        """Add this job's runtime to the machine's hours and nag if due."""
        try:
            started = self.state.get("run_started")
            if not started:
                return
            secs = max(0.0, time.time() - started)
            self.state["run_started"] = None

            led = mt.add_job(mt.load(self.cfg, self.spec.name), secs)
            rules = mt.load_rules(self.cfg.maintenance_path)
            due_before = {t["task"] for t in mt.status(
                mt.load(self.cfg, self.spec.name), rules, self.spec.name)
                if t["due"]}
            mt.save(self.cfg, self.spec.name, led)

            self.event("runtime", hours=round(secs / 3600, 3),
                       total_hours=led["hours"], jobs=led["jobs"])

            newly_due = [t for t in mt.status(led, rules, self.spec.name)
                         if t["due"] and t["task"] not in due_before]
            for t in newly_due:
                self.notify.send(
                    f"{self.spec.name}: maintenance due",
                    f"{t['task']}\n\n"
                    f"{t['hours_since']:.0f} print hours since last done "
                    f"(every {t['every_hours']:.0f}h)."
                    + (f"\n\n{t['note']}" if t["note"] else ""),
                    priority="default", tags="wrench")
        except Exception as e:
            logger.warning("%s: maintenance clock failed: %s",
                           self.spec.name, e)

    def explain_failure(self, job: str, report: dict):
        """Follow a failure alert with a second push saying why.

        Deliberately separate from the alert itself and wrapped like the rest:
        the alert must land whatever happens here. A diagnosis that throws is
        worth losing; a fault notification is not.
        """
        try:
            d = dg.diagnose(self.cfg, self.spec.name, job, report)
            self.event("diagnosis", verdict=d["verdict"],
                       reasons=d.get("reasons", []),
                       failed_at_mm=d.get("failed_at_mm"))
            title, body = dg.summarise(d)
            self.notify.send(title, body,
                             priority=self.rules.for_kind("diagnosis", "default"),
                             tags="mag")
            if d["verdict"] == "design" and (d.get("source") or {}).get("params"):
                # A sweep is a dozen OpenSCAD renders. inspect() runs on paho's
                # callback thread, so doing that inline would stall telemetry
                # for minutes and trip the staleness alert. Hand it off.
                threading.Thread(target=self._propose_fix, args=(d,),
                                 daemon=True).start()
        except Exception as e:
            logger.warning("%s: diagnosis failed: %s", self.spec.name, e)

    def verify_finish(self, job: str):
        """Attach the last timelapse frame to the completion notification.

        Pulled straight off the printer rather than waiting for the hourly NAS
        sync, because the useful moment is now. If no recent timelapse exists,
        that is itself worth reporting - recording had been silently OFF on the
        P1S for eight days and nothing said so.
        """
        title = f"{self.spec.name}: print finished"
        body = job or "Job complete."
        prio = self.rules.for_kind("finished", "default")
        tmp = None
        try:
            from . import frames
            printer = BambuPrinter(self.spec)
            vids = [f for f in printer.list_dir("/timelapse")
                    if f.get("name", "").lower().endswith(".avi")]
            newest = max(vids, key=lambda f: f["name"]) if vids else None

            age_ok = False
            if newest:
                # names look like video_2026-08-23_04-31-58.avi
                stamp = newest["name"][6:25].replace("_", " ")
                try:
                    when = datetime.strptime(stamp, "%Y-%m-%d %H-%M-%S")
                    age_ok = (datetime.now() - when) < timedelta(hours=2)
                except ValueError:
                    age_ok = False

            if not age_ok:
                self.event("finish_unverified", job=job,
                           reason="no recent timelapse on the printer")
                self.notify.send(
                    title,
                    f"{body}\n\nUNVERIFIED - no timelapse was recorded, so "
                    "there is no picture of the plate. Turn timelapse on in "
                    "the slicer; the printer will report FINISH even when the "
                    "result is a bird's nest.",
                    priority=prio, tags="warning")
                return

            tmp = Path(tempfile.mkdtemp(prefix="finish-"))
            local = tmp / newest["name"]
            printer.download(f"/timelapse/{newest['name']}", local)
            shots = frames.extract(local, tmp, count=1, last_only=True)
            self.event("finish_verified", job=job, frame=shots[0].name)
            self.notify.send_file(title, body, shots[0], priority=prio,
                                  tags="white_check_mark")
        except Exception as e:
            logger.warning("%s: finish verification failed: %s",
                           self.spec.name, e)
            self.notify.send(title, f"{body}\n\n(could not fetch a frame: {e})",
                             priority=prio, tags="white_check_mark")
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    def _propose_fix(self, d: dict):
        """Search for a parameter change that measurably lints better."""
        try:
            from . import repair
            src = d["source"]
            r = repair.propose(Path(src["source"]), src["params"], self.spec.name)
            text = repair.summarise(r, src["params"])
            self.event("repair", improved=bool(r.get("improved")),
                       baseline=r.get("baseline"),
                       best=(r.get("best") or {}).get("param"))
            self.notify.send(f"{self.spec.name}: proposed fix", text,
                             priority=self.rules.for_kind("repair", "default"),
                             tags="hammer_and_wrench")
        except Exception as e:
            logger.warning("%s: repair search failed: %s", self.spec.name, e)

    def inspect(self, p: dict):
        changed = False
        name = self.spec.name

        if "hms" in p:
            # Track each fault's OWN timestamp, not just whether the code is
            # present. Some faults fire at print start during resonance
            # calibration and auto-dismiss from the display: the code stays in
            # the array but gets a fresh timestamp each job. Keyed on the code
            # alone, the monitor saw "already known" and stayed silent while a
            # belt-tension fault recurred on every single print. De-duplicating
            # a RECURRING fault into silence is exactly the failure this is
            # supposed to prevent.
            current = {}
            urls = {}
            for e in (p["hms"] or []):
                code, url = hms_code(e)
                current[code] = e.get("timestamp", 0)
                urls[code] = url

            previous = self.state.get("hms", {})
            if isinstance(previous, list):        # pre-timestamp state file
                previous = {c: None for c in previous}

            for code, ts in current.items():
                seen = previous.get(code, "absent")
                if seen != "absent" and seen == ts:
                    continue                      # same fault, same firing
                again = seen != "absent"
                priority, note = self.rules.for_hms(code)
                self.event("hms_raised", code=code, url=urls[code],
                           priority=priority, repeat=again, hms_ts=ts)
                body = (f"Fault raised AGAIN on {name} - it recurred rather "
                        "than persisting, so the display may show nothing."
                        if again else f"Fault raised on {name}.")
                if note:
                    body += f"\n\n{note}"
                body += f"\n\n{urls[code]}"
                self.notify.send(f"{name}: {code}", body,
                                 priority=priority, tags="warning")

            for code in previous:
                if code not in current:
                    self.event("hms_cleared", code=code)

            if current != previous:
                self.state["hms"] = current
                changed = True

        err = p.get("print_error")
        if err is not None and err != self.state.get("print_error"):
            if err:
                self.event("print_error", code=err)
                self.notify.send(f"{name}: print error {err}",
                                 "Printer reported a print error.",
                                 priority=self.rules.for_kind("print_error", "high"),
                                 tags="rotating_light")
            self.state["print_error"] = err
            changed = True

        # The printer reports subtask_name during SLICING/PREPARE and then
        # blanks it, so by FINISH - the one moment the name is needed, to find
        # the .3mf and bill its filament - it is gone. Hold on to the last one
        # we saw.
        seen_job = (p.get("subtask_name") or "").strip()
        if seen_job and seen_job != self.state.get("last_job"):
            self.state["last_job"] = seen_job
            changed = True

        gs = p.get("gcode_state")
        if gs and gs != self.state.get("gcode_state"):
            prev = self.state.get("gcode_state")
            job = (p.get("subtask_name") or "").strip() \
                or self.state.get("last_job", "")
            self.event("state", **{"from": prev, "to": gs, "job": job})
            if gs == "FAILED":
                self.notify.send(f"{name}: print FAILED", f"{prev} -> FAILED\n{job}",
                                 priority=self.rules.for_kind("failed", "urgent"),
                                 tags="x")
                self.explain_failure(job, p)
            elif gs == "PAUSE":
                self.notify.send(f"{name}: paused",
                                 f"{job}\nMay need attention.",
                                 priority=self.rules.for_kind("paused", "high"),
                                 tags="pause_button")
                self.explain_failure(job, p)
            elif gs == "RUNNING" and prev != "RUNNING":
                self.state["run_started"] = time.time()
                changed = True
            elif gs == "FINISH" and prev == "RUNNING":
                self.charge_filament(job, p)
                self.clock_maintenance()
                # FINISH is the printer's opinion, not evidence. The P1S ran a
                # six-hour job to completion while extruding into a bird's nest
                # and reported success; anything built on gcode_state alone
                # relays that as good news. So the completion alert now carries
                # a picture of the plate, or says plainly that it could not.
                threading.Thread(target=self.verify_finish, args=(job,),
                                 daemon=True).start()
            self.state["gcode_state"] = gs
            changed = True

        self.write_snapshot(p, force=changed)

        if changed:
            self._save_state()


def main() -> int:
    cfg = load_config()
    setup_logging(cfg)

    notifier = Notifier(cfg.ntfy)
    rules = Rules(cfg.rules_path)

    watchers = []
    for spec in cfg.printers.values():
        if not spec.configured:
            logger.warning("%s: no access code in creds.toml - skipping",
                           spec.name)
            continue
        watchers.append(Watcher(spec, cfg, notifier, rules))

    if not watchers:
        logger.error("no printers with credentials - nothing to watch")
        return 1

    for w in watchers:
        c = w.client()
        try:
            c.connect(w.spec.host, 8883, keepalive=60)
        except OSError as e:
            logger.error("%s: %s: %s", w.spec.name, type(e).__name__, e)
        c.loop_start()
        w.mqtt = c

    stale_after = cfg.monitor.stale_after_seconds
    warned = set()
    try:
        while True:
            time.sleep(30)
            for w in watchers:
                if not w.last_msg:
                    continue
                quiet = time.time() - w.last_msg
                if quiet > stale_after and w.spec.name not in warned:
                    w.event("stale", seconds=int(quiet))
                    w.notify.send(
                        f"{w.spec.name}: no telemetry",
                        f"Nothing received for {int(quiet / 60)} min. "
                        "Link may be down - quiet is not the same as healthy.",
                        priority=rules.for_kind("stale", "high"), tags="mute")
                    warned.add(w.spec.name)
                elif quiet <= stale_after:
                    warned.discard(w.spec.name)
    except KeyboardInterrupt:
        pass
    finally:
        for w in watchers:
            w.mqtt.loop_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
