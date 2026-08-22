"""Track filament consumption per AMS slot.

The P1S never decrements its own remaining figure - it shows whatever the RFID
tag said when the spool went in and leaves it there, so the bar chart is
decorative. The H2D does track consumption properly. This fills the gap for
machines that do not, by counting what the slicer said each job would use.

Where the numbers come from: every sliced .3mf on the printer contains
Metadata/slice_info.config, which lists each filament with its colour and
`used_g`. Matching those colours against the AMS slots at print time tells us
which spool paid for which grams.

This is an ESTIMATE. It inherits the slicer's own error, and it cannot see
filament spent on purging during a colour change, so it will read low on
multi-colour work. It is meant to warn you before a spool runs out, not to be
an inventory system.
"""

import io
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_CAPACITY_G = 1000.0
LOW_THRESHOLD = 0.15          # warn under 15% remaining


# ------------------------------------------------------------------ parsing

def parse_slice_info(data: bytes) -> dict:
    """Pull per-filament usage out of a .3mf."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next((n for n in z.namelist() if n.endswith("slice_info.config")),
                    None)
        if name is None:
            raise ValueError("no slice_info.config in this 3mf")
        root = ET.fromstring(z.read(name))

    out = {"total_g": 0.0, "filaments": []}
    for plate in root.iter("plate"):
        for md in plate.findall("metadata"):
            if md.get("key") == "weight":
                out["total_g"] += float(md.get("value") or 0)
        for f in plate.findall("filament"):
            out["filaments"].append({
                "id": f.get("id"),
                "type": f.get("type") or "",
                "color": (f.get("color") or "").lstrip("#").upper(),
                "used_g": float(f.get("used_g") or 0),
            })
    return out


def norm_colour(c: str) -> str:
    return (c or "").lstrip("#").upper()[:8]


# -------------------------------------------------------------- the ledger

def ledger_path(cfg, printer: str) -> Path:
    return Path(cfg.state_dir).expanduser() / f"filament-{printer}.json"


def load_ledger(cfg, printer: str) -> dict:
    p = ledger_path(cfg, printer)
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"slots": {}}


def save_ledger(cfg, printer: str, led: dict) -> None:
    p = ledger_path(cfg, printer)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(led, indent=2, sort_keys=True))


def sync_slots(led: dict, trays: list[dict]) -> list[str]:
    """Reconcile the ledger against what is physically in the AMS.

    A slot whose colour, type or RFID tag has changed is a new spool, so its
    counter resets - otherwise a fresh spool would inherit the old one's usage
    and read as nearly empty.
    """
    changed = []
    for tray in trays:
        try:
            slot = str(int(tray.get("id", 0)) + 1)
        except (TypeError, ValueError):
            continue
        colour = norm_colour(tray.get("tray_color"))
        ftype = tray.get("tray_type") or ""
        tag = tray.get("tag_uid") or ""
        cur = led["slots"].get(slot)

        # capacity: the RFID tag knows it for Bambu spools; assume 1kg otherwise
        try:
            cap = float(tray.get("tray_weight") or 0) or DEFAULT_CAPACITY_G
        except ValueError:
            cap = DEFAULT_CAPACITY_G

        if cur is None or cur.get("color") != colour or cur.get("type") != ftype \
                or cur.get("tag") != tag:
            led["slots"][slot] = {
                "color": colour, "type": ftype, "tag": tag,
                "capacity_g": cap, "used_g": 0.0,
                "since": datetime.now(timezone.utc).astimezone().isoformat(),
            }
            if cur is not None:
                changed.append(slot)
    return changed


def apply_job(led: dict, slice_info: dict, trays: list[dict]) -> list[dict]:
    """Charge a finished job's filament to the slots that supplied it."""
    by_colour = {}
    for tray in trays:
        try:
            slot = str(int(tray.get("id", 0)) + 1)
        except (TypeError, ValueError):
            continue
        by_colour.setdefault(norm_colour(tray.get("tray_color")), slot)

    charged = []
    for f in slice_info["filaments"]:
        if f["used_g"] <= 0:
            continue
        slot = by_colour.get(f["color"])
        if slot is None or slot not in led["slots"]:
            logger.warning("no AMS slot matches colour %s - %.1fg uncharged",
                           f["color"], f["used_g"])
            continue
        led["slots"][slot]["used_g"] += f["used_g"]
        charged.append({"slot": slot, "grams": f["used_g"],
                        "color": f["color"], "type": f["type"]})
    return charged


def report(led: dict) -> list[dict]:
    rows = []
    for slot in sorted(led.get("slots", {}), key=lambda s: int(s)):
        s = led["slots"][slot]
        cap = s.get("capacity_g") or DEFAULT_CAPACITY_G
        used = s.get("used_g", 0.0)
        left = max(0.0, cap - used)
        rows.append({
            "slot": int(slot), "type": s.get("type", ""),
            "color": s.get("color", ""), "used_g": round(used, 1),
            "capacity_g": cap, "remaining_g": round(left, 1),
            "remaining_pct": round(100 * left / cap, 1) if cap else 0.0,
            "low": cap > 0 and (left / cap) < LOW_THRESHOLD,
        })
    return rows


# ------------------------------------------------- finding the job's 3mf

def find_job_file(printer, job_name: str) -> str | None:
    """Locate the .3mf on the SD card that matches a job name."""
    stem = re.sub(r"_plate_\d+$", "", (job_name or "").strip())
    if not stem:
        return None
    for folder in ("cache", "model", "/"):
        try:
            entries = printer.list_dir(folder)
        except Exception:
            continue
        for e in entries:
            if e["dir"] or not e["name"].lower().endswith(".3mf"):
                continue
            if Path(e["name"]).stem.startswith(stem[:24]):
                return f"{folder.rstrip('/')}/{e['name']}".lstrip("/")
    return None
