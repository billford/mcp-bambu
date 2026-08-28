"""Render a model, check it, and remember where it came from.

Three things always had to happen together and never did. The model got
rendered, then sliced, then printed - and the linting was skipped because it
was a separate command, and the manifest was never written because nothing
asked for it. So a failure arrived with no source and no prior check.

Doing all three in one step is the whole point: skipping the check now takes
more effort than running it.

  python -m bambu_mcp.export ufo.scad -o ufo_body.stl -D part=body --printer p1s
"""

import argparse
import logging
import shutil
import subprocess
import sys
from pathlib import Path

from . import manifest
from .config import load_config

logger = logging.getLogger(__name__)

OPENSCAD_CANDIDATES = [
    "/opt/homebrew/bin/openscad",
    "/usr/local/bin/openscad",
    "/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD",
]


def find_openscad() -> str | None:
    for c in OPENSCAD_CANDIDATES:
        if Path(c).exists():
            return c
    return shutil.which("openscad")


def _fmt(v) -> str:
    """OpenSCAD -D needs strings quoted and numbers bare."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    try:
        float(s)
        return s
    except ValueError:
        return f'"{s}"'


def render(scad: Path, out: Path, params: dict, timeout: int = 900) -> None:
    """Run OpenSCAD to STL. Always --render; preview misrenders booleans."""
    exe = find_openscad()
    if exe is None:
        raise RuntimeError("openscad not found")
    cmd = [exe, "--render"]
    for k, v in params.items():
        cmd += ["-D", f"{k}={_fmt(v)}"]
    cmd += ["-o", str(out), str(scad)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       check=False)
    if p.returncode != 0 or not out.exists():
        raise RuntimeError(f"openscad failed: {p.stderr.strip()[:400]}")


def parse_defines(pairs: list[str]) -> dict:
    params = {}
    for item in pairs or []:
        if "=" not in item:
            raise SystemExit(f"bad -D {item!r}, expected name=value")
        k, v = item.split("=", 1)
        try:
            params[k] = int(v)
        except ValueError:
            try:
                params[k] = float(v)
            except ValueError:
                params[k] = v
    return params


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("scad")
    ap.add_argument("-o", "--out", required=True, help="STL to write")
    ap.add_argument("-D", dest="defines", action="append", metavar="name=value")
    ap.add_argument("--job", help="Job name as the printer will see it "
                                  "(defaults to the STL stem)")
    ap.add_argument("--printer", default="p1s")
    ap.add_argument("--layer-height", type=float, default=0.2,
                    help="mm the part will be sliced at. The overhang limit "
                         "derives from this - 45 degrees is only safe at 0.2. "
                         "With adaptive layers, pass the MAXIMUM.")
    ap.add_argument("--nozzle", type=float, default=0.4)
    ap.add_argument("--no-lint", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    scad, out = Path(args.scad).expanduser(), Path(args.out).expanduser()
    params = parse_defines(args.defines)

    print(f"rendering {scad.name} -> {out.name}")
    render(scad, out, params)

    worst = 0
    if not args.no_lint:
        from .diagnose import lint_source
        findings = lint_source(out, args.printer, args.layer_height,
                               args.nozzle)
        if findings is None:
            print("  lint unavailable")
        elif not findings:
            print("  lint: clean")
        else:
            rank = {"error": 2, "warning": 1, "advice": 0}
            for f in sorted(findings, key=lambda x: -rank[x["severity"]]):
                worst = max(worst, rank[f["severity"]])
                print(f"  [{f['severity'].upper()}] {f['id']}")
                print(f"      {f['message'].splitlines()[0]}")

    cfg = load_config()
    job = args.job or out.stem
    params = dict(params, _layer_mm=args.layer_height, _nozzle_mm=args.nozzle)
    manifest.record(cfg, job, str(scad), params, str(out))
    print(f"recorded {job!r} -> {scad}")

    if worst >= 2:
        print("\nERRORS present - do not slice this.")
    elif worst == 1:
        print("\nWarnings present - look before slicing.")
    return worst


if __name__ == "__main__":
    sys.exit(main())
