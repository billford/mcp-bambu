"""Job name -> source model. The link the printer does not keep.

The printer knows it printed "Jack O_Lantern Pumpkin.3mf". It has no idea that
came from a particular .scad at particular parameters, so after a failure there
is nothing to re-check and nothing to fix. This records that link at export
time.

Matching is deliberately fuzzy. A job arrives at the printer having been
through a slicer and a filesystem: spaces become underscores, apostrophes are
stripped, plate numbers get appended. Comparing raw strings misses almost
every real case, so both sides are reduced to alphanumerics before comparing.
"""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


def path_for(cfg) -> Path:
    return Path(cfg.state_dir).expanduser() / "manifest.json"


def _key(name: str) -> str:
    """Reduce a job name to something that survives slicing and filesystems."""
    stem = re.sub(r"\.(3mf|gcode|gcode\.3mf|stl)$", "", (name or "").strip(),
                  flags=re.I)
    stem = re.sub(r"[_\s]*plate[_\s]*\d+$", "", stem, flags=re.I)
    return re.sub(r"[^a-z0-9]", "", stem.lower())


def load(cfg) -> dict:
    try:
        return json.loads(path_for(cfg).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(cfg, data: dict) -> None:
    p = path_for(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, sort_keys=True))


def record(cfg, job: str, source: str, params: dict | None = None,
           stl: str | None = None) -> dict:
    """Remember what a job was built from. Overwrites any previous entry."""
    data = load(cfg)
    entry = {
        "job": job,
        "source": str(Path(source).expanduser()),
        "params": params or {},
        "stl": str(Path(stl).expanduser()) if stl else None,
        "recorded": datetime.now(timezone.utc).astimezone().isoformat(),
    }
    data[_key(job)] = entry
    save(cfg, data)
    return entry


def lookup(cfg, job: str) -> dict | None:
    """Find the source for a job name, tolerating slicer mangling.

    Falls back to a containment match because plate exports routinely append
    or prepend text that no normalisation rule anticipates.
    """
    if not job:
        return None
    data = load(cfg)
    k = _key(job)
    if k in data:
        return data[k]
    for cand, entry in data.items():
        if cand and (cand in k or k in cand):
            return entry
    return None
