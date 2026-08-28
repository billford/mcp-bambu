"""The read model: files on disk turned into one vendor-neutral fleet view.

READS ONLY. This module must never open an MQTT connection, and neither must
anything that calls it. The monitor daemon owns exactly one client per machine;
a second one does not fail loudly, it makes BOTH printers return empty reports
with no error, no refusal and no log line. Everything here comes from files the
monitor already wrote.

The shape is deliberately not Bambu's. A third machine is likely to be an
Elegoo speaking SDCP - no HMS codes, no AMS, no gcode_state - so every reading
is normalised to a canonical field here, at the boundary, and whatever the
vendor said is kept beside it rather than shaping the schema.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from . import filament as fl
from . import freshness as fr
from . import maintenance as mt

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- vendor maps

# Canonical states. Anything a vendor can say maps onto one of these, so the
# page never branches on a vendor string.
IDLE, RUNNING, PAUSED, FINISHED, FAILED = (
    "idle", "running", "paused", "finished", "failed")
PREPARING, UNKNOWN = "preparing", "unknown"

BAMBU_STATES = {
    "IDLE": IDLE, "RUNNING": RUNNING, "PAUSE": PAUSED, "PAUSED": PAUSED,
    "FINISH": FINISHED, "FAILED": FAILED, "PREPARE": PREPARING,
    "SLICING": PREPARING,
}

# Elegoo/SDCP PrintInfo.Status, from the published protocol tables. UNVERIFIED
# against a real Saturn: those tables document the Centauri Carbon, an FDM
# machine, and the protocol reference states plainly that status codes are a
# per-printer specification. Check these against the machine before trusting
# them - they are here so the shape exists, not because they are confirmed.
SDCP_STATES = {
    0: IDLE, 5: PAUSED, 8: PREPARING, 9: PREPARING,
    10: PAUSED, 13: RUNNING, 20: RUNNING,
}

# Which machines report a real chamber temperature. Empty, and that is the
# finding: the P1S pins chamber_temper at exactly 5 through a 180C swing - it
# is a constant, not a sensor - and the H2D omits the key entirely. One lies
# and one is silent, so defaulting either to zero and plotting it draws a
# straight line that looks like data.
CHAMBER_CAPABLE: set[str] = set()

ACTIVE_STATES = {RUNNING, PAUSED, PREPARING}


# -------------------------------------------------------------- file readers

def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def state_path(cfg, name: str) -> Path:
    return Path(cfg.state_dir).expanduser() / f"{name}.json"


def snapshot_path(cfg, name: str) -> Path:
    return Path(cfg.state_dir).expanduser() / f"snapshot-{name}.json"


def read_events(cfg, name: str, limit: int = 400) -> list[dict]:
    """The most recent events for one printer, oldest first.

    Reads at most the two newest monthly files: a month boundary would
    otherwise empty the history on the 1st, which looks exactly like a printer
    that has never done anything.
    """
    events_dir = cfg.nas_path(name, "events")
    try:
        files = sorted(p for p in events_dir.glob("*.jsonl") if p.is_file())
    except OSError:
        return []
    out = []
    for path in files[-2:]:
        try:
            for line in path.read_text().splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue                      # a torn final line
        except OSError:
            continue
    return out[-limit:]


# ------------------------------------------------------------ normalisation

def canonical_state(vendor: str, raw) -> str:
    if raw is None or raw == "":
        return UNKNOWN
    if vendor == "elegoo":
        try:
            return SDCP_STATES.get(int(raw), UNKNOWN)
        except (TypeError, ValueError):
            return UNKNOWN
    return BAMBU_STATES.get(str(raw).upper(), UNKNOWN)


def _num(value):
    """A number, or None. Never a silent zero."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def css_colour(raw: str) -> str | None:
    """A tray colour as CSS. Bambu sends RRGGBBAA; the alpha is not wanted."""
    hexpart = (raw or "").lstrip("#")
    if len(hexpart) < 6:
        return None
    return f"#{hexpart[:6].upper()}"


def chamber_reading(printer_id: str, fields: dict) -> dict:
    """The chamber temperature, or an honest statement that there isn't one."""
    if printer_id in CHAMBER_CAPABLE:
        return {"value": _num(fields.get("chamber_temper")), "reported": True,
                "reason": ""}
    reason = ("reported as a constant, not measured"
              if "chamber_temper" in fields else "not reported by this model")
    return {"value": None, "reported": False, "reason": reason}


def materials(snapshot: dict, ledger: dict) -> list[dict]:
    """AMS trays, keyed by UNIT and tray, with each figure's confidence.

    Two rules, both paid for:
      * The key is A1..A4 / B1..B4, never a bare number. Two AMS units both
        number their trays 0-3, so a bare number named two different spools.
      * `remain` is real on the H2D and permanently -1 on the P1S. Falling
        back to the ledger is right, but showing an ESTIMATE identically to a
        measurement is how a spool runs out mid-print.
    """
    by_key = {row["slot"]: row for row in fl.report(ledger or {})}
    out = []
    for tray in snapshot.get("trays") or []:
        key = tray.get("key")
        if not key:
            continue
        reported = tray.get("remain", -1)
        reported = reported if isinstance(reported, (int, float)) else -1
        estimate = by_key.get(key) or {}
        if reported >= 0:
            pct, source = float(reported), "printer"
        elif estimate.get("remaining_pct") is not None:
            pct, source = float(estimate["remaining_pct"]), "estimate"
        else:
            pct, source = None, "unknown"
        out.append({
            "key": key,
            "type": tray.get("type") or "",
            "colour": css_colour(tray.get("colour")),
            "remain_pct": pct,
            "remain_source": source,
            "low": bool(estimate.get("low")) if source == "estimate"
                   else (pct is not None and pct < 15),
        })
    return sorted(out, key=lambda t: t["key"])


def faults(state: dict, rules) -> list[dict]:
    """Active faults, routed through alert_rules.toml.

    The rules file is honoured rather than banner-ing every non-empty hms
    array, because HMS_0300_1100_0002_0001 fires during startup calibration on
    very nearly every print and has never once cost a part. A dashboard that
    shouts about it is a dashboard nobody reads by the second day.
    """
    raw = state.get("hms")
    codes = list(raw) if isinstance(raw, (dict, list)) else []
    out = []
    for code in codes:
        priority, note = rules.for_hms(code) if rules else ("high", "")
        if priority == "mute":
            continue
        out.append({"code": code, "priority": priority, "note": note})
    return out


# ------------------------------------------------------------ printer view

def printer_view(cfg, name: str, rules=None, now=None,
                 redact_jobs: bool = False) -> dict:
    """Everything the dashboard knows about one machine, canonically."""
    now = now or datetime.now(timezone.utc)
    state = _load_json(state_path(cfg, name), {})
    snapshot = _load_json(snapshot_path(cfg, name), {})
    fields = snapshot.get("fields") or {}
    vendor = snapshot.get("vendor", "bambu")

    # gcode_state lives in the state file; the snapshot may carry a fresher
    # one. Prefer the snapshot, fall back so a fleet with no snapshot yet
    # still shows something true.
    raw_state = fields.get("gcode_state") or state.get("gcode_state")
    canon = canonical_state(vendor, raw_state)

    job_name = (fields.get("subtask_name") or state.get("last_job") or "").strip()
    events = read_events(cfg, name)

    # FINISH is the printer's opinion, not evidence: the P1S ran a six-hour job
    # to completion while extruding into a bird's nest and reported success.
    # If the monitor could not corroborate the last completion, say so beside
    # the state rather than rendering a clean tick.
    unverified = None
    for ev in reversed(events):
        if ev.get("kind") in ("finish_verified", "finish_unverified"):
            if ev["kind"] == "finish_unverified":
                unverified = {"job": None if redact_jobs else ev.get("job"),
                              "reason": ev.get("reason", ""),
                              "at": ev.get("ts")}
            break

    telemetry = fr.telemetry_freshness(snapshot.get("ts"), now)
    ledger = _load_json(
        Path(cfg.state_dir).expanduser() / f"filament-{name}.json", {})

    return {
        "id": name,
        "vendor": vendor,
        "state": canon,
        "vendor_state": raw_state,
        "active": canon in ACTIVE_STATES,
        "job": {
            "name": None if redact_jobs else (job_name or None),
            "id": fields.get("job_id") or fields.get("lan_task_id"),
            "progress": _num(fields.get("mc_percent")),
            "layer": _num(fields.get("layer_num")),
            "total_layers": _num(fields.get("total_layer_num")),
            "remaining_min": _num(fields.get("mc_remaining_time")),
        },
        "temps": {
            "nozzle": {"value": _num(fields.get("nozzle_temper")),
                       "target": _num(fields.get("nozzle_target_temper"))},
            "bed": {"value": _num(fields.get("bed_temper")),
                    "target": _num(fields.get("bed_target_temper"))},
            "chamber": chamber_reading(name, fields),
        },
        "materials": materials(snapshot, ledger),
        "faults": faults(state, rules),
        "finish_unverified": unverified,
        "telemetry": telemetry,
        "maintenance": mt.status(
            mt.load(cfg, name), mt.load_rules(cfg.maintenance_path), name),
    }


# ----------------------------------------------------------------- alerting

def alerts_for(views: list[dict]) -> list[dict]:
    """Everything wrong right now, computed from the data every time.

    There is no stored alert state anywhere in this system and there must not
    be: an alert exists because its condition is true, and it disappears when
    the condition stops being true. Marking maintenance done moves the hours
    baseline; it does not clear a flag.
    """
    out = []
    for v in views:
        pid = v["id"]
        for f in v["faults"]:
            out.append({"printer": pid, "kind": "fault",
                        "priority": f["priority"], "code": f["code"],
                        "text": f"{pid}: {f['code']}", "note": f["note"]})
        if v["state"] == FAILED:
            out.append({"printer": pid, "kind": "failed", "priority": "urgent",
                        "text": f"{pid}: last print FAILED"})
        if v["telemetry"]["stale"]:
            out.append({
                "printer": pid, "kind": "stale", "priority": "high",
                "text": f"{pid}: no telemetry for "
                        f"{v['telemetry']['describe']}",
                "note": "The monitor has not heard from this machine. Quiet "
                        "has meant broken here before."})
        if v["finish_unverified"]:
            out.append({
                "printer": pid, "kind": "unverified", "priority": "default",
                "text": f"{pid}: last completion could not be verified",
                "note": v["finish_unverified"].get("reason", "")})
        for task in v["maintenance"]:
            if task["due"]:
                out.append({
                    "printer": pid, "kind": "maintenance", "priority": "low",
                    "text": f"{pid}: {task['task']} is due",
                    "note": f"{task['hours_since']}h since last done, "
                            f"every {task['every_hours']}h. {task['note']}"})
    order = {"urgent": 0, "high": 1, "default": 2, "low": 3, "min": 4}
    out.sort(key=lambda a: order.get(a["priority"], 2))
    return out


def build_payload(cfg, now=None, rules=None, redact_jobs: bool = False) -> dict:
    """The whole fleet, ready to serialise.

    Carries NOTHING that identifies the installation: no IP addresses, no
    serial numbers, no access codes, no hostnames, no filesystem paths. This
    payload is published to a public URL.
    """
    now = now or datetime.now(timezone.utc)
    views = [printer_view(cfg, name, rules, now, redact_jobs)
             for name in sorted(cfg.printers)]
    generated = now.isoformat()
    return {
        "generated_at": generated,
        "freshness": fr.publish_freshness(generated, now),
        "printers": views,
        "alerts": alerts_for(views),
        "any_active": any(v["active"] for v in views),
    }
