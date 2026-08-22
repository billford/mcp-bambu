"""Propose a parameter change that makes a model printable.

Explicitly NOT a model rewriting geometry it reasoned about. Every candidate
here is rendered by OpenSCAD and scored by print-lint, so a proposal is only
ever reported because it measurably beat the original - not because it seemed
plausible. If nothing improves the score, that is the answer.

The search is deliberately narrow: one recorded parameter at a time, a handful
of multiples, a hard cap on renders. A combinatorial sweep would be slower
than the failed print it is trying to prevent.
"""

import logging
import tempfile
from pathlib import Path

from .diagnose import lint_source
from .export import render

logger = logging.getLogger(__name__)

FACTORS = (1.15, 1.3, 0.85, 0.7)
MAX_RENDERS = 12
RANK = {"error": 100.0, "warning": 1.0, "advice": 0.0}


def score(findings: list[dict] | None) -> float:
    """Lower is better. Errors dominate; severe overhang is the tiebreak.

    Area is scaled down so that trading one manifold error for a little extra
    overhang is never counted as an improvement.
    """
    if findings is None:
        return float("inf")
    s = 0.0
    for f in findings:
        s += RANK.get(f.get("severity", "advice"), 0.0)
        d = f.get("detail") or {}
        if "severe_mm2" in d:
            s += float(d["severe_mm2"]) / 1000.0
    return round(s, 3)


def numeric_params(params: dict) -> list[str]:
    return [k for k, v in params.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)]


def propose(scad: Path, params: dict, printer: str = "p1s",
            baseline: float | None = None) -> dict:
    """Try single-parameter changes; return the best measured improvement."""
    tmp = Path(tempfile.mkdtemp(prefix="repair-"))
    tried, budget = [], MAX_RENDERS

    if baseline is None:
        out = tmp / "base.stl"
        try:
            render(scad, out, params)
            baseline = score(lint_source(out, printer))
        except Exception as e:
            return {"ok": False, "error": f"baseline render failed: {e}"}
    best = {"score": baseline, "param": None, "value": None}

    for name in numeric_params(params):
        for fac in FACTORS:
            if budget <= 0:
                break
            budget -= 1
            val = params[name] * fac
            val = round(val) if isinstance(params[name], int) else round(val, 2)
            if val == params[name]:
                continue
            cand = dict(params, **{name: val})
            out = tmp / f"{name}-{val}.stl"
            try:
                render(scad, out, cand, timeout=300)
                sc = score(lint_source(out, printer))
            except Exception as e:
                logger.debug("candidate %s=%s failed: %s", name, val, e)
                continue
            tried.append({"param": name, "value": val, "score": sc})
            if sc < best["score"]:
                best = {"score": sc, "param": name, "value": val,
                        "params": cand, "stl": str(out)}

    return {"ok": True, "baseline": baseline, "best": best, "tried": tried,
            "improved": best["param"] is not None}


def summarise(r: dict, params: dict) -> str:
    if not r.get("ok"):
        return f"Could not test a fix: {r.get('error')}"
    if not r["improved"]:
        n = len(r.get("tried", []))
        return (f"Tried {n} parameter variations; none improved the score "
                f"({r['baseline']}). This needs a shape change, not a number.")
    b = r["best"]
    return (f"Proposed fix: {b['param']} {params[b['param']]} -> {b['value']}\n"
            f"Lint score {r['baseline']} -> {b['score']} (lower is better).\n"
            f"Rendered and checked at {b['stl']} - not printed.")
