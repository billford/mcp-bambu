"""Exports the fleet state into site/data/*.json for the static dashboard.

Reads what the monitor already wrote - state files, snapshots, filament and
maintenance ledgers, the JSONL event log - and writes a flat payload the page
can fetch. It opens no network connection to anything.

Run:  python -m bambu_mcp.publish
      python -m bambu_mcp.publish step-failed "<label>" "<detail>"

CADENCE. A pool can be sampled twice a day; a printer mid-job cannot. The
interesting states last minutes, and a dashboard that is half an hour behind
during a print is decoration. So publish fast while anything is RUNNING and
slowly when the fleet is idle - `any_active` in the payload is there for a
wrapper to make exactly that decision. The recommendation is in the example
plist; nothing here installs it.
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import fleet
from .config import load_config, setup_logging
from .notify import Notifier, Rules

HERE = Path(__file__).resolve().parent.parent
OUT_DIR = HERE / "site" / "data"

# Publish every 2 minutes while a printer is working, every 30 when the fleet
# is idle. Chosen against freshness.PUBLISH_STALE_MINUTES (75), which must
# tolerate one missed slow run without crying wolf.
CADENCE_ACTIVE_SECONDS = 120
CADENCE_IDLE_SECONDS = 1800

# Job names appear on a PUBLIC page. Set publish.redact_jobs = true in
# config.toml to replace them with nothing; everything else in the payload is
# already anonymous.
REDACT_DEFAULT = False


def _redact_jobs(cfg) -> bool:
    return bool(getattr(cfg, "redact_jobs", REDACT_DEFAULT))


def build(cfg, now=None) -> dict:
    now = now or datetime.now(timezone.utc)
    return fleet.build_payload(cfg, now, Rules(cfg.rules_path),
                               redact_jobs=_redact_jobs(cfg))


def history(cfg, redact_jobs: bool = False) -> dict:
    """Recent events per printer, for the timeline and the graphs."""
    out = {}
    for name in sorted(cfg.printers):
        rows = []
        for ev in fleet.read_events(cfg, name):
            row = dict(ev)
            row.pop("url", None)                  # rebuildable from the code
            if redact_jobs and "job" in row:
                row["job"] = None
            rows.append(row)
        out[name] = rows
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "printers": out}


def export(cfg=None, out_dir: Path | None = None) -> dict:
    cfg = cfg or load_config()
    out = out_dir or OUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    payload = build(cfg)
    (out / "fleet.json").write_text(json.dumps(payload, indent=2))
    (out / "history.json").write_text(
        json.dumps(history(cfg, _redact_jobs(cfg)), indent=2))
    return payload


def notify_step_failure(label: str, detail: str) -> bool:
    """Report a failed pipeline step.

    The publisher and the deploy are the two steps whose failure nothing else
    can report: if either dies, Cloudflare simply keeps serving the last good
    build, and a frozen dashboard looks exactly like a quiet workshop.
    """
    cfg = load_config()
    if not cfg.ntfy.enabled:
        print(f"{label} failed: {detail}", file=sys.stderr)
        return False
    return Notifier(cfg.ntfy).send(
        f"Printer dashboard: {label} failed",
        f"{detail}\n\nThe published page is now STALE and will keep serving "
        "its last build until this is fixed.",
        priority="high", tags="warning")


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "step-failed":
        args = (sys.argv[2:4] + ["", ""])[:2]
        return 0 if notify_step_failure(args[0] or "publish",
                                        args[1] or "exited non-zero.") else 1
    cfg = load_config()
    setup_logging(cfg)
    payload = export(cfg)
    active = "yes" if payload["any_active"] else "no"
    print(f"Wrote {OUT_DIR}/fleet.json - {len(payload['printers'])} printers, "
          f"{len(payload['alerts'])} alerts, active: {active}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
