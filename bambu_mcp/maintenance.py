"""Usage-based maintenance tracking.

The printed checklists say "monthly" and "every 3 months", which is a poor
proxy: the P1S does far more work than the H2D, so a calendar treats a machine
that ran 200 hours the same as one that sat idle. This counts actual print
hours and jobs, and tells you what is due.

Intervals live in maintenance.toml, not in code - so adding a task, or deciding
the rods want doing more often, is an edit rather than a change.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

try:
    import tomllib
except ImportError:                                  # pragma: no cover
    import tomli as tomllib

logger = logging.getLogger(__name__)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


# ---------------------------------------------------------------- the ledger

def path_for(cfg, printer: str) -> Path:
    return Path(cfg.state_dir).expanduser() / f"maintenance-{printer}.json"


def load(cfg, printer: str) -> dict:
    try:
        return json.loads(path_for(cfg, printer).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"hours": 0.0, "jobs": 0, "done": {}}


def save(cfg, printer: str, led: dict) -> None:
    p = path_for(cfg, printer)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(led, indent=2, sort_keys=True))


def add_job(led: dict, seconds: float) -> dict:
    led["hours"] = round(led.get("hours", 0.0) + max(0.0, seconds) / 3600, 3)
    led["jobs"] = led.get("jobs", 0) + 1
    return led


def mark_done(led: dict, task: str) -> dict:
    led.setdefault("done", {})[task] = {
        "at_hours": led.get("hours", 0.0),
        "at_jobs": led.get("jobs", 0),
        "at": now_iso(),
    }
    return led


# ----------------------------------------------------------------- the rules

def load_rules(path: Path) -> list[dict]:
    """A missing or broken rules file yields NO tasks rather than an error.

    Deliberate: maintenance nagging must never be able to break the monitor
    that does fault alerting. It fails quiet, unlike the alert rules, which
    fail loud - a missed reminder is an inconvenience, a missed fault is not.
    """
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return []
    except (tomllib.TOMLDecodeError, OSError) as e:
        logger.error("maintenance rules unreadable (%s): %s", path, e)
        return []
    return data.get("task", [])


def status(led: dict, rules: list[dict], printer: str) -> list[dict]:
    """What is due, and how overdue."""
    hours = led.get("hours", 0.0)
    out = []
    for r in rules:
        only = r.get("printers")
        if only and printer not in only:
            continue
        name = r.get("name", "?")
        every = float(r.get("every_hours", 0) or 0)
        if every <= 0:
            continue
        done_at = (led.get("done", {}).get(name) or {}).get("at_hours", 0.0)
        since = hours - done_at
        out.append({
            "task": name,
            "every_hours": every,
            "hours_since": round(since, 1),
            "hours_left": round(every - since, 1),
            "due": since >= every,
            "note": r.get("note", ""),
        })
    out.sort(key=lambda t: t["hours_left"])
    return out
