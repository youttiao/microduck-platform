"""The training-in-progress panel.

A policy that is still being trained is not in the catalogue: the catalogue is
what is on the shelf. But the people who care about a run need to see it WHILE
it runs -- the point of a training run is that it can be watched and called,
not only read about afterwards. The complaint that started all of this was
"the flamingo keeps both feet on the ground", and the only way to answer it
during a six-hour run is to look at the duck.

So the training box writes what it knows into ONE repository on the Hub
(`microduck-training-preview`): a `status.json` and the clips that file names.
This module reads that file and serves the clips back through the site, so a
visitor whose route to the Hub is slow does not have to suffer it -- the same
reason `app/hub.py` exists.

**What it is not.** A way to pull arbitrary files off the Hub. The only files
this serves are the plain names that `status.json` itself lists: no paths, no
separators, no traversal. A name the status file does not know is a 404.

**Why the numbers name their instrument.** The panel shows how high the swing
foot got. There are two ways to measure that and they do not agree: the
absolute height of the foot above the floor (which a duck hopping with BOTH
feet in the air also produces) and the clearance over the OTHER foot, read
together with the contact sensor (which cannot). So the status file carries
the instrument it used, and this module shows that line verbatim rather than
paraphrasing it.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.responses import FileResponse, RedirectResponse, Response

from .config import HF_API, HF_CACHE_DIR, HF_TIMEOUT_S, HF_TOKEN

log = logging.getLogger("training")

#: The repository the training box writes to. One repository for every
#: in-flight run: a repo per run would leave a trail of half-finished
#: repositories on the Hub, and the panel only ever shows what is running now.
REPO = os.environ.get("TRAINING_REPO", "youttiao/microduck-training-preview")

#: How long a fetched status file is trusted. The panel is a page a person
#: looks at while a run goes on, so a couple of minutes of staleness is
#: nothing -- but it also means the Hub is not asked on every request.
STATUS_TTL_S = float(os.environ.get("TRAINING_STATUS_TTL_S", "120"))

STATUS_FILE = "status.json"

_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "data": None, "error": None}


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {HF_TOKEN}"} if HF_TOKEN else {}


def _fetch(path: str, target: Path) -> str:
    """Fetch one file from the preview repository. "ok", "missing" or "error"."""
    url = f"{HF_API}/{REPO}/resolve/main/{path}"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    try:
        with httpx.stream("GET", url, headers=_headers(), timeout=HF_TIMEOUT_S,
                          follow_redirects=True) as response:
            if response.status_code == 404:
                return "missing"
            if response.status_code >= 400:
                log.warning("training: %s -> HTTP %s", url, response.status_code)
                return "error"
            with open(temporary, "wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        os.replace(temporary, target)
        return "ok"
    except Exception as exc:  # noqa: BLE001 - the network is the Hub's problem
        log.warning("training: could not fetch %s: %s", url, exc)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        return "error"


def status(force: bool = False) -> dict | None:
    """What the training box last wrote, or None if there is nothing to show.

    A failed refresh does NOT empty the panel. The Hub is a network service:
    a TLS handshake that ends early is not a statement about the training run,
    and a board that goes blank because of one flaky connection is worse than
    a board that shows the last thing it knows. So the last good status file
    stays in use, and `status_is_stale()` says so out loud.
    """
    now = time.time()
    with _lock:
        if (not force and _cache["data"] is not None
                and now - float(_cache["at"]) < STATUS_TTL_S):
            return _cache["data"]
    target = HF_CACHE_DIR / REPO.replace("/", "_") / STATUS_FILE
    outcome = _fetch(STATUS_FILE, target)
    data: dict | None = None
    error: str | None = None
    stale = False
    if outcome == "ok":
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            error = f"the status file is not readable: {exc}"
    elif outcome == "missing":
        error = "the preview repository has no status file yet"
    else:
        error = "the preview repository could not be reached"
    with _lock:
        if data is None and _cache["data"] is not None:
            # Keep the last good reading; only the freshness note changes.
            data = _cache["data"]
            stale = True
        _cache.update({"at": now, "data": data, "error": error, "stale": stale})
    return data


def status_error() -> str | None:
    """Why there is nothing to show, in one sentence."""
    with _lock:
        return _cache.get("error")


def status_is_stale() -> bool:
    """Whether this is the last good reading rather than a fresh one."""
    with _lock:
        return bool(_cache.get("stale"))


def runs() -> list[dict]:
    """The runs the status file describes."""
    data = status()
    if not data:
        return []
    items = data.get("runs")
    return [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []


def _known_clip(name: str) -> bool:
    """Whether the status file itself names this clip."""
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return False
    for run in runs():
        clip = run.get("clip")
        if isinstance(clip, str) and clip == name:
            return True
        clips = run.get("clips")
        if isinstance(clips, list):
            for item in clips:
                if isinstance(item, str) and item == name:
                    return True
                if isinstance(item, dict) and item.get("file") == name:
                    return True
    return False


def preview_response(name: str) -> Response:
    """Serve one preview clip, through us rather than straight from the Hub."""
    if not _known_clip(name):
        return Response(
            "no such preview: the training status does not name this clip\n",
            status_code=404,
            media_type="text/plain; charset=utf-8",
        )
    target = HF_CACHE_DIR / REPO.replace("/", "_") / name
    if target.is_file() and target.stat().st_size > 0:
        return FileResponse(target, media_type="video/mp4")
    outcome = _fetch(name, target)
    if outcome == "missing":
        return Response("the preview repository does not have this file\n",
                        status_code=404, media_type="text/plain; charset=utf-8")
    if outcome == "error":
        return RedirectResponse(f"{HF_API}/{REPO}/resolve/main/{name}", status_code=302)
    return FileResponse(target, media_type="video/mp4")


# --------------------------------------------------------------------------- the chart
#
# The panel's job is to answer one question while the run is going: is the weak
# side catching up? A table of the latest numbers cannot answer that -- the
# answer is in the SHAPE of the last hour's measurements. So the panel draws
# them: the weak side (the worse of the two stances) against the iteration
# count, with the published version's own curve underneath as the reference.
#
# It is a static SVG, because a page that needs JavaScript to draw its own
# numbers is a page that shows nothing when the script is blocked.

THRESHOLD_MM = 60.0
CHART_W = 720
CHART_H = 260
PAD_L = 54
PAD_R = 18
PAD_T = 34
PAD_B = 38


def chart_svg(series: list[dict], total_iters: int, threshold: float = THRESHOLD_MM) -> str:
    """One SVG with every series on it. `series` items:
    {"label": str, "color": str, "dash": bool, "points": [(iteration, mm)]}"""
    points = [p for s in series for p in s["points"]]
    if not points:
        return ""
    max_x = max(max(p[0] for p in points), total_iters or 0, 1)
    max_y = max(max(p[1] for p in points), threshold * 2.0, 100.0)
    # A round top of the axis, so the grid lines land on readable numbers.
    step = 50.0 if max_y <= 250 else 100.0
    max_y = (int(max_y / step) + 1) * step

    plot_w = CHART_W - PAD_L - PAD_R
    plot_h = CHART_H - PAD_T - PAD_B

    def sx(x: float) -> float:
        return PAD_L + (x / max_x) * plot_w

    def sy(y: float) -> float:
        return PAD_T + plot_h - (y / max_y) * plot_h

    out: list[str] = [
        f'<svg viewBox="0 0 {CHART_W} {CHART_H}" class="chart" role="img" '
        f'aria-label="训练中策略的弱侧离地高度随迭代的变化">'
    ]

    # The grid: every step, with the number on the left.
    y = 0.0
    while y <= max_y + 0.1:
        yy = sy(y)
        out.append(f'<line x1="{PAD_L}" y1="{yy:.1f}" x2="{CHART_W - PAD_R}" y2="{yy:.1f}" '
                   f'class="chart__grid"/>')
        out.append(f'<text x="{PAD_L - 8}" y="{yy + 4:.1f}" class="chart__label" '
                   f'text-anchor="end">{int(y)}</text>')
        y += step

    # The threshold: the number the publish gate holds both sides to.
    if threshold <= max_y:
        ty = sy(threshold)
        out.append(f'<line x1="{PAD_L}" y1="{ty:.1f}" x2="{CHART_W - PAD_R}" y2="{ty:.1f}" '
                   f'class="chart__threshold"/>')
        out.append(f'<text x="{CHART_W - PAD_R}" y="{ty - 6:.1f}" class="chart__label" '
                   f'text-anchor="end">{int(threshold)} mm 两侧都要过这条线</text>')

    # The x axis: the iteration count at both ends and in the middle.
    for fraction in (0.0, 0.5, 1.0):
        x = max_x * fraction
        xx = sx(x)
        out.append(f'<text x="{xx:.1f}" y="{CHART_H - 14}" class="chart__label" '
                   f'text-anchor="middle">{int(x)} 轮</text>')

    # The series themselves.
    for item in series:
        pts = item.get("points") or []
        if len(pts) < 1:
            continue
        dash = ' stroke-dasharray="6 5"' if item.get("dash") else ""
        path = " ".join(
            f"{'M' if i == 0 else 'L'}{sx(px):.1f},{sy(py):.1f}"
            for i, (px, py) in enumerate(pts)
        )
        out.append(f'<path d="{path}" fill="none" stroke="{item.get("color", "var(--cyan)")}" '
                   f'stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"{dash}/>')
        for px, py in pts:
            out.append(f'<circle cx="{sx(px):.1f}" cy="{sy(py):.1f}" r="3.5" '
                       f'fill="{item.get("color", "var(--cyan)")}"/>')

    # The legend, along the top: the axis labels own the bottom edge.
    lx = PAD_L
    for item in series:
        dash = ' stroke-dasharray="6 5"' if item.get("dash") else ""
        out.append(f'<line x1="{lx}" y1="14" x2="{lx + 22}" y2="14" '
                   f'stroke="{item.get("color", "var(--cyan)")}" stroke-width="2.5"{dash}/>')
        out.append(f'<text x="{lx + 28}" y="18" class="chart__label">'
                   f'{item.get("label", "")}</text>')
        lx += 34 + 7.2 * len(str(item.get("label", "")))
    out.append("</svg>")
    return "".join(out)

