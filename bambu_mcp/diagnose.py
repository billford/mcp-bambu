"""Turn a failure alert into an explanation, and where possible a fix.

Alerting stops at "something went wrong". The expensive part is the half hour
afterwards spent working out why, which is judgement over history: what the
geometry looked like, how high it got, whether this has happened before. That
is what this does.

The first job is classification, and it matters more than the diagnosis. A
clog, a tangle, a warped plate or foam left in a sensor are not design
problems, and something that answers every failure by editing geometry would
happily "fix" a model that was never wrong. So the machine's own fault
reporting wins: if the printer raised an HMS code, that is the answer, and the
geometry is not touched.
"""

import importlib.util
import logging
import math
from pathlib import Path

from . import manifest
from .models import hms_code

logger = logging.getLogger(__name__)

LINT_PATH = Path("~/Projects/print-lint/print_lint.py").expanduser()


def _load_lint():
    """Import print-lint from its own project without installing it.

    Returns None rather than raising - a missing linter degrades the report to
    'could not check geometry', which is still more useful than no report.
    """
    try:
        spec = importlib.util.spec_from_file_location("print_lint", LINT_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception as e:
        logger.warning("print-lint unavailable (%s): %s", LINT_PATH, e)
        return None


def lint_source(stl: Path, printer: str | None = None,
                layer_mm: float = 0.2, nozzle_mm: float = 0.4) -> list[dict] | None:
    lint = _load_lint()
    if lint is None or not stl.exists():
        return None
    try:
        key = printer.lower() if printer and printer.lower() in lint.PRINTERS else None
        return lint.lint(stl, key, layer_mm, nozzle_mm)
    except Exception as e:
        logger.warning("lint failed on %s: %s", stl, e)
        return None


def model_height(stl: Path) -> float | None:
    """Z span of the mesh, straight from the file.

    Originally this was scavenged from a lint finding, which was wrong: the
    only finding carrying a height is the contact-patch one, and that fires
    rarely - so on a healthy model the height silently came back None and the
    failure could not be located.
    """
    lint = _load_lint()
    if lint is None or not stl.exists():
        return None
    try:
        lo, hi = lint.bbox(lint.load_stl(stl))
        return round(hi[2] - lo[2], 1)
    except Exception:
        return None


def failure_height(report: dict, span: float | None) -> float | None:
    """Roughly how high the print got, in model millimetres.

    The printer counts layers, the linter measures millimetres, so neither can
    be compared to the other directly. Scaling by layer fraction is crude but
    close enough to say which feature was on the bed at the time.
    """
    try:
        cur = int(report.get("layer_num") or 0)
        total = int(report.get("total_layer_num") or 0)
    except (TypeError, ValueError):
        return None
    if cur <= 0 or total <= 0 or not span:
        return None
    return round(span * cur / total, 1)


def geometry_suspects(findings: list[dict], at_z: float | None) -> list[str]:
    """Which findings plausibly explain a failure at this height."""
    out = []
    for f in findings:
        fid = f.get("id", "")
        if fid == "support.overhang_severe":
            by_h = (f.get("detail") or {}).get("by_height_mm2") or {}
            near = []
            for band, area in by_h.items():
                try:
                    lo = float(band.lstrip("z").split("-")[0])
                except ValueError:
                    continue
                if at_z is None or abs(lo - at_z) <= 6:
                    near.append((band, area))
            if near:
                worst = max(near, key=lambda x: x[1])
                out.append(
                    f"{worst[1]:.0f}mm2 of 60-80 degree overhang at {worst[0]}"
                    + ("" if at_z is None else f", where it stopped (~{at_z}mm)"))
        elif fid == "bed.contact_patch":
            out.append("too little contact with the plate - it can peel mid-print")
        elif fid in ("mesh.not_manifold", "mesh.internal_void",
                     "mesh.separate_body"):
            out.append(f"{fid} - the slicer cannot be trusted with this mesh")
    return out


def diagnose(cfg, printer: str, job: str, report: dict) -> dict:
    """Classify a failure and, where it is the model, say what is wrong."""
    codes = [hms_code(e) for e in (report.get("hms") or [])]
    err = report.get("print_error") or 0

    result = {
        "printer": printer, "job": job,
        "verdict": "unknown", "reasons": [], "source": None,
        "hms": [{"code": c, "url": u} for c, u in codes],
    }

    # The machine's own fault reporting outranks anything we infer.
    if codes or err:
        result["verdict"] = "machine"
        if codes:
            result["reasons"] = [f"printer raised {c}" for c, _ in codes]
        if err:
            result["reasons"].append(f"print_error {err}")
        result["reasons"].append(
            "This is the machine reporting a fault, not the model. "
            "Geometry was not changed.")
        return result

    entry = manifest.lookup(cfg, job)
    if entry is None:
        result["verdict"] = "unknown"
        result["reasons"] = [
            f"No source recorded for {job!r}, so the geometry could not be "
            "checked. Record it with bambu_manifest to make future failures "
            "diagnosable."]
        return result

    result["source"] = entry
    stl = Path(entry["stl"]) if entry.get("stl") else None
    if stl is None or not stl.exists():
        result["reasons"] = [f"Source recorded ({entry['source']}) but its STL "
                             "is missing, so it could not be re-checked."]
        return result

    findings = lint_source(stl, printer)
    if findings is None:
        result["reasons"] = ["Could not run print-lint on the source."]
        return result

    result["findings"] = findings
    at_z = failure_height(report, model_height(stl))
    result["failed_at_mm"] = at_z
    suspects = geometry_suspects(findings, at_z)

    if suspects:
        result["verdict"] = "design"
        result["reasons"] = suspects
    else:
        result["verdict"] = "unclear"
        result["reasons"] = [
            "The geometry checks clean, and the printer reported no fault. "
            "Nothing in the model explains this - look at the machine: "
            "filament path, plate adhesion, nozzle."]
    return result


def summarise(d: dict) -> tuple[str, str]:
    """Render a diagnosis as an ntfy title and body."""
    job = d.get("job") or "print"
    verdict = d["verdict"]
    head = {"machine": "machine fault", "design": "the model is at fault",
            "unclear": "no cause found", "unknown": "not diagnosable"}[verdict]
    title = f"{d['printer']}: {head}"

    lines = [job, ""]
    lines += [f"- {r}" for r in d.get("reasons", [])]
    if verdict == "design" and d.get("source"):
        lines += ["", f"Source: {d['source']['source']}"]
        if d["source"].get("params"):
            ps = ", ".join(f"{k}={v}" for k, v in d["source"]["params"].items())
            lines.append(f"Built with: {ps}")
    for h in d.get("hms", []):
        lines.append(h["url"])
    return title, "\n".join(lines)
