"""Pull timelapse videos off every configured printer onto the NAS.

Only timelapses are worth syncing - logger/ and recorder/ are encrypted by
Bambu and unreadable without their tooling. The point is to keep footage that
would otherwise be lost when the SD card gets cleared.

Safe to re-run: existing files are skipped and nothing on the printer is
deleted. Downloads land on a .part file and are renamed only on success, so an
interrupted run never leaves a truncated video looking complete.

Run:  python -m bambu_mcp.sync
"""

import logging
import sys
from datetime import datetime

from .config import load_config
from .printer import BambuPrinter, PrinterError

logger = logging.getLogger(__name__)


def sync_printer(spec, cfg) -> int:
    p = BambuPrinter(spec)
    dest = cfg.nas_path(spec.name, "timelapse")
    dest.mkdir(parents=True, exist_ok=True)

    try:
        entries = p.list_dir("timelapse")
    except PrinterError as e:
        logger.error("%s: %s", spec.name, e)
        return 0

    new = 0
    for entry in entries:
        if entry["dir"] or not entry["name"].lower().endswith(".avi"):
            continue
        target = dest / entry["name"]
        if target.exists():
            continue
        logger.info("%s: fetching %s", spec.name, entry["name"])
        try:
            p.download(f"timelapse/{entry['name']}", target)
            new += 1
        except PrinterError as e:
            logger.error("%s: failed %s: %s", spec.name, entry["name"], e)
    return new


def main() -> int:
    cfg = load_config()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
    )

    nas = cfg.nas_path()
    if not nas.is_dir():
        logger.error("NAS not mounted at %s - skipping", nas)
        return 0

    for spec in cfg.printers.values():
        if not spec.configured:
            logger.info("%s: no access code - skipping", spec.name)
            continue
        n = sync_printer(spec, cfg)
        print(f"{datetime.now().isoformat(timespec='seconds')} "
              f"{spec.name}: {n} new timelapse file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
