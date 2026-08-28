"""Pull still frames out of the synced timelapses.

Why this rather than the live camera: the P1 series serves its chamber stream
over a proprietary protocol on port 6000, and that service only responds once
"LAN Mode Liveview" is enabled on the printer itself. Until then the port
accepts a TLS connection and sends nothing.

Timelapses need none of that. They are already on the NAS, they are one frame
per layer, and that is arguably the more useful view anyway: a print's history
rather than a single moment.
"""

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"


def latest_timelapse(cfg, printer: str) -> Path | None:
    d = cfg.nas_path(printer, "timelapse")
    if not d.is_dir():
        return None
    vids = sorted(d.glob("*.avi"), key=lambda p: p.stat().st_mtime)
    return vids[-1] if vids else None


def frame_count(video: Path) -> int:
    r = subprocess.run(
        [FFPROBE, "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of",
         "default=nokey=1:noprint_wrappers=1", str(video)],
        capture_output=True, text=True, timeout=120, check=False)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return 0


def extract(video: Path, out_dir: Path, count: int = 6,
            last_only: bool = False) -> list[Path]:
    """Evenly spaced frames across the print, or the final few."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("frame_*.jpg"):
        old.unlink()

    n = frame_count(video)
    if n == 0:
        raise RuntimeError(f"could not read frames from {video.name}")

    if last_only:
        idx = [max(0, n - 1 - i) for i in range(count)][::-1]
    else:
        # skip the first frame: it is usually an empty plate
        step = max(1, (n - 1) // max(1, count - 1))
        idx = list(range(1, n, step))[:count]

    written = []
    for k, f in enumerate(idx):
        dst = out_dir / f"frame_{k:02d}.jpg"
        r = subprocess.run(
            [FFMPEG, "-v", "error", "-y",
             "-i", str(video),
             "-vf", f"select=eq(n\\,{f})", "-vsync", "0",
             "-frames:v", "1", str(dst)],
            capture_output=True, text=True, timeout=180, check=False)
        if dst.exists() and dst.stat().st_size > 0:
            written.append(dst)
        else:
            logger.warning("frame %s failed: %s", f, r.stderr.strip()[:200])
    return written
