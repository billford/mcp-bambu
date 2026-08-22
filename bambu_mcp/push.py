"""Push sliced files from a local queue folder onto the printers' SD cards.

Bambu printers cannot mount a network share - there is no SMB or NFS client in
the firmware. They read from their own SD card, from Bambu's cloud, or from
whatever a slicer pushes over FTPS. This is the third route: treat a folder on
the NAS (or the Mac) as a drop box and mirror it to each printer.

Only sliced files are worth pushing. An .stl on the SD card is inert - the
printer has no slicer - so anything that is not .3mf or .gcode is skipped with
a warning rather than silently copied.

Run:  python -m bambu_mcp.push [--printer P1S] [--force]
"""

import argparse
import logging
import sys
from pathlib import Path

from .config import load_config
from .printer import BambuPrinter, PrinterError

logger = logging.getLogger(__name__)

PRINTABLE = {".3mf", ".gcode"}
SLICE_ME = {".stl", ".step", ".stp", ".obj", ".scad"}


def push_printer(spec, queue: Path, force: bool = False) -> int:
    p = BambuPrinter(spec)

    try:
        on_card = {e["name"] for e in p.list_dir("/") if not e["dir"]}
    except PrinterError as e:
        logger.error("%s: %s", spec.name, e)
        return 0

    sent = 0
    for f in sorted(queue.iterdir()):
        if not f.is_file() or f.name.startswith("."):
            continue
        ext = f.suffix.lower()

        if ext in SLICE_ME:
            logger.warning("%s: skipping %s - needs slicing first, the printer "
                           "cannot open it", spec.name, f.name)
            continue
        if ext not in PRINTABLE:
            continue
        if f.name in on_card and not force:
            continue

        logger.info("%s: sending %s (%.1f MB)", spec.name, f.name,
                    f.stat().st_size / 1e6)
        try:
            p.upload(f)
            sent += 1
        except PrinterError as e:
            logger.error("%s: failed %s: %s", spec.name, f.name, e)
    return sent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--printer", help="just this one; default is all configured")
    ap.add_argument("--queue", help="folder to push from")
    ap.add_argument("--force", action="store_true",
                    help="re-send files already on the card")
    args = ap.parse_args()

    cfg = load_config()
    logging.basicConfig(level=logging.INFO, format="%(message)s",
                        handlers=[logging.StreamHandler(sys.stderr)])

    queue = Path(args.queue).expanduser() if args.queue else cfg.queue_path()
    if not queue.is_dir():
        logger.error("queue folder not found: %s", queue)
        return 1

    targets = ([cfg.get(args.printer)] if args.printer
               else [s for s in cfg.printers.values() if s.configured])
    if not targets:
        logger.error("no printers with credentials")
        return 1

    for spec in targets:
        n = push_printer(spec, queue, args.force)
        print(f"{spec.name}: {n} file(s) sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
