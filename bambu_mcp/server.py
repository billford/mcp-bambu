"""
MCP server for Bambu Lab 3D printers.

Speaks to printers over the LAN only - MQTT on 8883 for state and control,
FTPS on 990 for the SD card. Works with printers still bound to Bambu's cloud;
LAN Only mode is not required.

MCP Protocol:
    JSON-RPC over stdin/stdout. All logging goes to stderr so it cannot
    corrupt the transport.

Available Tools:
    - bambu_list_printers: which printers are configured and reachable
    - bambu_status:        state, progress, temperatures, faults, AMS
    - bambu_list_files:    browse the SD card
    - bambu_upload:        put a .3mf on the SD card
    - bambu_start_print:   start a job already on the card (needs confirm)
    - bambu_pause / bambu_resume / bambu_stop
    - bambu_light:         chamber light on/off
    - bambu_recent_events: fault/state history recorded by printer-monitor

Usage:
    python -m bambu_mcp.server
"""

import asyncio
import json
import logging
import sys
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

from .config import load_config
from .models import PrinterStatus
from .printer import BambuPrinter, PrinterError

config = load_config()

logging.basicConfig(
    level=getattr(logging, config.log_level.upper(), logging.INFO),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger(__name__)

server = Server("bambu")

PRINTER_ARG = {
    "printer": {
        "type": "string",
        "description": "Printer name. Defaults to "
                       f"{config.default_printer or 'the only configured one'}.",
    }
}


def _printer(arguments: dict) -> BambuPrinter:
    return BambuPrinter(config.get(arguments.get("printer")))


def _text(s: str) -> list[TextContent]:
    return [TextContent(type="text", text=s)]


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="bambu_list_printers",
            description="List configured printers and whether each has an "
                        "access code and is reachable.",
            inputSchema={"type": "object", "properties": {}},
        ),
        Tool(
            name="bambu_status",
            description="Current state of a printer: job, progress, layer, "
                        "time remaining, temperatures, active HMS faults and "
                        "AMS slots.",
            inputSchema={"type": "object", "properties": dict(PRINTER_ARG)},
        ),
        Tool(
            name="bambu_list_files",
            description="List a directory on the printer's SD card. Use '/' "
                        "for the root, 'timelapse' for recorded videos. Note "
                        "that logger/ and recorder/ files are encrypted by "
                        "Bambu and cannot be read.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "path": {"type": "string",
                                        "description": "Directory, default '/'"}},
            },
        ),
        Tool(
            name="bambu_upload",
            description="Upload a sliced .3mf from this machine to the "
                        "printer's SD card. Does not start printing.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "local_path": {"type": "string"},
                               "remote_name": {"type": "string"}},
                "required": ["local_path"],
            },
        ),
        Tool(
            name="bambu_start_print",
            description="Start a .3mf that is already on the SD card. This "
                        "moves real hardware and consumes filament, so it "
                        "requires confirm=true and refuses if the printer is "
                        "already busy.",
            inputSchema={
                "type": "object",
                "properties": {
                    **PRINTER_ARG,
                    "filename": {"type": "string",
                                 "description": "File on the SD card, e.g. 'part.3mf'"},
                    "plate": {"type": "integer", "description": "Plate number, default 1"},
                    "use_ams": {"type": "boolean", "description": "Default true"},
                    "bed_leveling": {"type": "boolean", "description": "Default true"},
                    "timelapse": {"type": "boolean", "description": "Default true"},
                    "confirm": {"type": "boolean",
                                "description": "Must be true to actually start"},
                },
                "required": ["filename", "confirm"],
            },
        ),
        Tool(
            name="bambu_pause",
            description="Pause the running print.",
            inputSchema={"type": "object", "properties": dict(PRINTER_ARG)},
        ),
        Tool(
            name="bambu_resume",
            description="Resume a paused print.",
            inputSchema={"type": "object", "properties": dict(PRINTER_ARG)},
        ),
        Tool(
            name="bambu_stop",
            description="Abort the running print. Cannot be undone - the "
                        "partial part is scrap. Requires confirm=true.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "confirm": {"type": "boolean"}},
                "required": ["confirm"],
            },
        ),
        Tool(
            name="bambu_light",
            description="Turn the chamber light on or off.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG, "on": {"type": "boolean"}},
                "required": ["on"],
            },
        ),
        Tool(
            name="bambu_push_queue",
            description="Mirror sliced files from the local print-queue folder "
                        "onto the printer's SD card. Skips STLs (the printer "
                        "has no slicer) and files already there. Does not start "
                        "anything printing.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "force": {"type": "boolean",
                                         "description": "Re-send files already on the card"}},
            },
        ),
        Tool(
            name="bambu_manifest",
            description="Link a printed job back to the model it came from. "
                        "Without this a failure can be alerted but not "
                        "diagnosed, because the printer only knows a filename. "
                        "Call with job+source+stl after exporting; call with "
                        "job alone to look one up.",
            inputSchema={
                "type": "object",
                "properties": {
                    "job": {"type": "string",
                            "description": "Job/file name as the printer sees it"},
                    "source": {"type": "string",
                               "description": "Path to the .scad or source model"},
                    "stl": {"type": "string",
                            "description": "Path to the exported STL that was sliced"},
                    "params": {"type": "object",
                               "description": "Parameters it was built with"},
                },
                "required": ["job"],
            },
        ),
        Tool(
            name="bambu_diagnose",
            description="Explain why a job failed: classifies machine fault vs "
                        "design fault, and for design faults re-lints the source "
                        "and locates the problem at the height the print stopped. "
                        "Runs automatically on FAILED/PAUSE; use this to re-run "
                        "one by hand.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "job": {"type": "string",
                                       "description": "Job name. Defaults to the "
                                                      "printer's current/last job."}},
            },
        ),
        Tool(
            name="bambu_repair",
            description="Search for a parameter change that makes a recorded "
                        "model print better. Renders each candidate with "
                        "OpenSCAD and scores it with print-lint, so a proposal "
                        "is only returned if it measurably beat the original. "
                        "Never prints; writes candidate STLs to a temp dir.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "job": {"type": "string",
                                       "description": "Recorded job name to repair"}},
                "required": ["job"],
            },
        ),
        Tool(
            name="bambu_maintenance",
            description="Maintenance due for a printer, based on actual print "
                        "hours rather than the calendar. Pass done=\"<task "
                        "name>\" to record one as just completed, which resets "
                        "its counter.",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "done": {"type": "string",
                                        "description": "Task just completed"}},
            },
        ),
        Tool(
            name="bambu_filament",
            description="Estimated filament remaining per AMS slot. The P1S "
                        "never decrements its own figure, so this counts what "
                        "the slicer said each finished job used. It is an "
                        "estimate and reads low on multi-colour work, because "
                        "purge waste is not counted.",
            inputSchema={"type": "object", "properties": dict(PRINTER_ARG)},
        ),
        Tool(
            name="bambu_frames",
            description="Extract still frames (1280x720) from the printer's "
                        "most recent timelapse and return their file paths, so "
                        "they can be looked at directly. One frame per layer is "
                        "recorded, so this shows the print's history rather "
                        "than only the current moment.",
            inputSchema={
                "type": "object",
                "properties": {
                    **PRINTER_ARG,
                    "count": {"type": "integer",
                              "description": "How many frames, default 6"},
                    "last_only": {"type": "boolean",
                                  "description": "Take the final frames rather "
                                                 "than spreading across the print"},
                },
            },
        ),
        Tool(
            name="bambu_recent_events",
            description="Recent faults and state changes recorded by the "
                        "printer-monitor daemon (NAS event log).",
            inputSchema={
                "type": "object",
                "properties": {**PRINTER_ARG,
                               "limit": {"type": "integer",
                                         "description": "Default 20"}},
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    handlers = {
        "bambu_list_printers": handle_list_printers,
        "bambu_status": handle_status,
        "bambu_list_files": handle_list_files,
        "bambu_upload": handle_upload,
        "bambu_start_print": handle_start_print,
        "bambu_pause": handle_pause,
        "bambu_resume": handle_resume,
        "bambu_stop": handle_stop,
        "bambu_light": handle_light,
        "bambu_push_queue": handle_push_queue,
        "bambu_maintenance": handle_maintenance,
        "bambu_manifest": handle_manifest,
        "bambu_diagnose": handle_diagnose,
        "bambu_repair": handle_repair,
        "bambu_filament": handle_filament,
        "bambu_frames": handle_frames,
        "bambu_recent_events": handle_recent_events,
    }
    handler = handlers.get(name)
    if handler is None:
        return _text(f"Unknown tool: {name}")
    try:
        return await asyncio.to_thread(handler, arguments or {})
    except (PrinterError, KeyError) as e:
        return _text(f"Error: {e}")
    except Exception as e:                              # pragma: no cover
        logger.exception("tool %s failed", name)
        return _text(f"Unexpected error in {name}: {type(e).__name__}: {e}")


# ------------------------------------------------------------------ handlers

def handle_list_printers(_a: dict) -> list[TextContent]:
    if not config.printers:
        return _text("No printers configured.")
    lines = []
    for spec in config.printers.values():
        mark = "*" if spec.name == config.default_printer else " "
        if not spec.configured:
            lines.append(f"{mark} {spec.name} ({spec.host}) - NO ACCESS CODE")
            continue
        try:
            BambuPrinter(spec).get_report(timeout=8)
            state = "reachable"
        except PrinterError as e:
            state = f"unreachable ({e})"
        lines.append(f"{mark} {spec.name} ({spec.host}, {spec.serial}) - {state}")
    return _text("\n".join(lines) + "\n\n* = default")


def handle_status(a: dict) -> list[TextContent]:
    p = _printer(a)
    status = PrinterStatus.from_report(p.spec.name, p.get_report())
    out = [status.summary()]
    if status.chamber_temp:
        out.append(f"chamber {status.chamber_temp:.0f}C")
    if status.wifi:
        out.append(f"wifi {status.wifi}")
    if status.print_error:
        out.append(f"print_error {status.print_error}")
    for f in status.faults:
        out.append(f"FAULT {f['code']} -> {f['url']}")
    if status.ams:
        out.append("AMS:")
        for slot in status.ams:
            remain = f"{slot.remain}%" if slot.remain >= 0 else "unknown"
            out.append(f"  slot {slot.slot}: {slot.material or 'empty'} "
                       f"{slot.colour} (remaining {remain})")
    return _text("\n".join(out))


def handle_list_files(a: dict) -> list[TextContent]:
    p = _printer(a)
    path = a.get("path", "/")
    entries = p.list_dir(path)
    if not entries:
        return _text(f"{path}: empty")
    lines = []
    for e in sorted(entries, key=lambda x: (not x["dir"], x["name"])):
        if e["dir"]:
            lines.append(f"  {e['name']}/")
        else:
            lines.append(f"  {e['name']}  ({e['size'] / 1e6:.1f} MB)")
    return _text(f"{p.spec.name}:{path}\n" + "\n".join(lines))


def handle_upload(a: dict) -> list[TextContent]:
    p = _printer(a)
    local = Path(a["local_path"]).expanduser()
    name = p.upload(local, a.get("remote_name"))
    return _text(f"Uploaded {local.name} -> {p.spec.name}:/{name}\n"
                 f"Not started. Use bambu_start_print with confirm=true.")


def handle_start_print(a: dict) -> list[TextContent]:
    if not config.allow_start_print:
        return _text("Starting prints is disabled in config.toml "
                     "(allow_start_print = false).")
    if not a.get("confirm"):
        return _text("Refused: starting a print needs confirm=true. "
                     "This moves hardware and consumes filament.")
    p = _printer(a)

    status = PrinterStatus.from_report(p.spec.name, p.get_report())
    if status.busy:
        return _text(f"Refused: {p.spec.name} is {status.state} "
                     f"({status.job} at {status.percent}%). "
                     "Stop it first if you really mean to replace it.")
    if status.faults:
        codes = ", ".join(f["code"] for f in status.faults)
        return _text(f"Refused: {p.spec.name} has active faults ({codes}). "
                     "Clear them before printing.")

    p.start_print(
        a["filename"],
        plate=int(a.get("plate", 1)),
        use_ams=bool(a.get("use_ams", True)),
        bed_leveling=bool(a.get("bed_leveling", True)),
        timelapse=bool(a.get("timelapse", True)),
    )
    return _text(f"Sent start command to {p.spec.name} for {a['filename']}. "
                 "Check bambu_status in a minute to confirm it took.")


def _control(a: dict, action: str) -> list[TextContent]:
    if not config.allow_control:
        return _text("Control is disabled in config.toml (allow_control = false).")
    p = _printer(a)
    getattr(p, action)()
    return _text(f"Sent {action} to {p.spec.name}.")


def handle_pause(a: dict) -> list[TextContent]:
    return _control(a, "pause")


def handle_resume(a: dict) -> list[TextContent]:
    return _control(a, "resume")


def handle_stop(a: dict) -> list[TextContent]:
    if not a.get("confirm"):
        return _text("Refused: stopping a print needs confirm=true. "
                     "The partial part becomes scrap.")
    return _control(a, "stop")


def handle_light(a: dict) -> list[TextContent]:
    if not config.allow_control:
        return _text("Control is disabled in config.toml.")
    p = _printer(a)
    on = bool(a["on"])
    p.set_light(on)
    return _text(f"{p.spec.name} chamber light {'on' if on else 'off'}.")


def handle_push_queue(a: dict) -> list[TextContent]:
    from .push import push_printer
    queue = config.queue_path()
    if not queue.is_dir():
        return _text(f"Queue folder not found: {queue}")
    spec = config.get(a.get("printer"))
    n = push_printer(spec, queue, bool(a.get("force")))
    return _text(f"{spec.name}: {n} file(s) sent from {queue}.\n"
                 "Nothing started - use bambu_start_print with confirm=true.")


def handle_manifest(a: dict) -> list[TextContent]:
    from . import manifest
    job = a["job"]
    if not a.get("source"):
        e = manifest.lookup(config, job)
        if e is None:
            return _text(f"No source recorded for {job!r}.")
        ps = ", ".join(f"{k}={v}" for k, v in (e.get("params") or {}).items())
        return _text(f"{e['job']}\n  source: {e['source']}\n"
                     f"  stl:    {e.get('stl') or '-'}\n"
                     f"  params: {ps or '-'}\n  recorded: {e['recorded']}")
    e = manifest.record(config, job, a["source"], a.get("params"), a.get("stl"))
    return _text(f"Recorded {e['job']!r} -> {e['source']}")


def handle_diagnose(a: dict) -> list[TextContent]:
    from . import diagnose as dg
    spec = config.get(a.get("printer"))
    printer = BambuPrinter(spec)
    report = printer.get_report() or {}
    job = a.get("job") or report.get("subtask_name") or ""
    if not job:
        return _text("No job given and the printer is not reporting one.")
    d = dg.diagnose(config, spec.name, job, report)
    title, body = dg.summarise(d)
    extra = ""
    if d.get("failed_at_mm") is not None:
        extra = f"\n\n(stopped around {d['failed_at_mm']}mm up the model)"
    return _text(f"{title}\n\n{body}{extra}")


def handle_repair(a: dict) -> list[TextContent]:
    from pathlib import Path as _P
    from . import manifest, repair
    spec = config.get(a.get("printer"))
    e = manifest.lookup(config, a["job"])
    if e is None:
        return _text(f"No source recorded for {a['job']!r}. Export it with "
                     "bambu_mcp.export, or record it with bambu_manifest.")
    if not e.get("params"):
        return _text(f"{e['job']!r} has no recorded parameters, so there is "
                     "nothing to sweep.")
    r = repair.propose(_P(e["source"]), e["params"], spec.name)
    lines = [repair.summarise(r, e["params"])]
    if r.get("tried"):
        lines.append("\nAll candidates (lower is better):")
        for c in sorted(r["tried"], key=lambda x: x["score"]):
            lines.append(f"  {c['param']}={c['value']:<10} {c['score']}")
    return _text("\n".join(lines))


def handle_maintenance(a: dict) -> list[TextContent]:
    from . import maintenance as mt
    name = config.get(a.get("printer")).name
    led = mt.load(config, name)

    if a.get("done"):
        task = a["done"]
        rules = mt.load_rules(config.maintenance_path)
        known = [r.get("name") for r in rules]
        if task not in known:
            return _text(f"Unknown task {task!r}. Known tasks:\n  "
                         + "\n  ".join(known))
        mt.mark_done(led, task)
        mt.save(config, name, led)
        return _text(f"Recorded {task!r} as done on {name} at "
                     f"{led['hours']:.1f} print hours.")

    rules = mt.load_rules(config.maintenance_path)
    rows = mt.status(led, rules, name)
    if not rows:
        return _text(f"No maintenance tasks defined (check maintenance.toml).")

    lines = [f"{name}: {led['hours']:.1f} print hours over {led['jobs']} jobs",
             ""]
    due = [r for r in rows if r["due"]]
    soon = [r for r in rows if not r["due"]]
    if due:
        lines.append("DUE NOW:")
        for r in due:
            lines.append(f"  {r['task']} — {r['hours_since']:.0f}h since last "
                         f"(every {r['every_hours']:.0f}h)")
            if r["note"]:
                lines.append(f"      {r['note']}")
    if soon:
        lines.append("")
        lines.append("Coming up:")
        for r in soon:
            lines.append(f"  {r['task']} — in {r['hours_left']:.0f}h")
    return _text("\n".join(lines))


def handle_filament(a: dict) -> list[TextContent]:
    from . import filament as fl
    spec = config.get(a.get("printer"))
    p = BambuPrinter(spec)
    rep = p.get_report()
    trays = [tr for unit in (rep.get("ams") or {}).get("ams", [])
             for tr in unit.get("tray", [])]

    led = fl.load_ledger(config, spec.name)
    swapped = fl.sync_slots(led, trays)
    fl.save_ledger(config, spec.name, led)

    rows = fl.report(led)
    if not rows:
        return _text(f"No AMS slots seen on {spec.name}.")

    lines = [f"{spec.name} filament (estimated):"]
    for r in rows:
        bar = "#" * int(r["remaining_pct"] / 10) + \
              "." * (10 - int(r["remaining_pct"] / 10))
        flag = "  <-- LOW" if r["low"] else ""
        lines.append(f"  slot {r['slot']}: {r['type']:6} {r['color']:9} "
                     f"[{bar}] {r['remaining_pct']:5.1f}%  "
                     f"{r['remaining_g']:.0f}g of {r['capacity_g']:.0f}g left"
                     f"{flag}")
    if swapped:
        lines.append("")
        lines.append(f"Counter reset on slot(s) {', '.join(swapped)} - the "
                     "spool changed since last check.")
    lines.append("")
    lines.append("Estimated from slicer figures, not measured. Purge waste on "
                 "colour changes is not counted, so real usage is higher.")
    return _text("\n".join(lines))


def handle_frames(a: dict) -> list[TextContent]:
    from . import frames as fr
    from datetime import datetime

    spec = config.get(a.get("printer"))
    name = spec.name

    # A timelapse is only written when a print ENDS. While one is running the
    # newest file on the NAS belongs to the PREVIOUS job, so reporting on it
    # would describe the wrong print entirely.
    warning = ""
    try:
        status = PrinterStatus.from_report(name, BambuPrinter(spec).get_report())
        if status.busy:
            warning = (f"NOTE: {name} is currently {status.state}"
                       + (f" printing {status.job} ({status.percent}%)"
                          if status.job else "")
                       + ". The timelapse for THIS print does not exist yet - "
                         "it is only written when the print finishes. The "
                         "frames below are from the previous job.\n\n")
    except PrinterError as e:
        warning = f"NOTE: could not reach {name} to check status ({e}).\n\n"

    video = fr.latest_timelapse(config, name)
    if video is None:
        return _text(f"No timelapse found for {name}. They sync hourly from "
                     "the printer's SD card - check the sync agent has run.")
    out = Path.home() / ".cache" / "bambu-frames" / name
    got = fr.extract(video, out, count=int(a.get("count", 6)),
                     last_only=bool(a.get("last_only")))
    if not got:
        return _text(f"Could not extract frames from {video.name}.")
    age = datetime.now() - datetime.fromtimestamp(video.stat().st_mtime)
    hrs = age.total_seconds() / 3600
    lines = [f"{len(got)} frame(s) from {video.name} "
             f"({hrs:.1f}h old):"]
    lines += [f"  {p}" for p in got]
    return _text(warning + "\n".join(lines))


def handle_recent_events(a: dict) -> list[TextContent]:
    if not config.nas:
        return _text("No NAS path configured.")
    name = config.get(a.get("printer")).name
    root = config.nas_path(name, "events")
    if not root.is_dir():
        return _text(f"No event log for {name} at {root}")
    limit = int(a.get("limit", 20))
    rows: list[str] = []
    for path in sorted(root.glob("*.jsonl")):
        rows.extend(path.read_text().splitlines())
    if not rows:
        return _text(f"No events recorded for {name} yet.")
    out = []
    for line in rows[-limit:]:
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        extra = {k: v for k, v in r.items()
                 if k not in {"ts", "printer", "kind"}}
        out.append(f"{r['ts']}  {r['kind']}  {extra}")
    return _text("\n".join(out))


async def main():
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def run():
    asyncio.run(main())


if __name__ == "__main__":
    run()
