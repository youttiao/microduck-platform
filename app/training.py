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

**When a run ends.** That one repository holds ONE run at a time: the next run
overwrites `status.json`, and the clips the file names are deleted from the
Hub as new ones are pushed. A run that has ended is therefore copied into our
own database, and its clip into our own directory, before it disappears --
otherwise the last success goes with it and there is nothing left to look back
at. The panel then shows what is running NOW and the archive holds what has
already run.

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
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi.responses import FileResponse, RedirectResponse, Response

from . import db
from .config import (
    HF_API,
    HF_CACHE_DIR,
    HF_TIMEOUT_S,
    HF_TOKEN,
    TRAINING_CLIP_DIR,
    TRAINING_FRESH_MAX_S,
)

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
#: When the training box last wrote, and the commit that says so.
_commit_cache: dict[str, Any] = {"sha": "", "written_at": 0.0}


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {HF_TOKEN}"} if HF_TOKEN else {}


def _fetch(path: str, target: Path, revision: str = "main",
           meta: dict[str, str] | None = None) -> str:
    """Fetch one file from the preview repository. "ok", "missing" or "error".

    `revision` is a commit when we want the file as it was then -- the repo
    holds one run at a time, so a finished run's own numbers live in its
    history and nowhere else. `meta`, if given, is filled with the commit the
    file came from.
    """
    url = f"{HF_API}/{REPO}/resolve/{revision}/{path}"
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
            if meta is not None:
                commit = response.headers.get("x-repo-commit", "")
                if commit:
                    meta["commit"] = commit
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


def _written_at(commit: str) -> float:
    """When the training box last wrote, in seconds since the epoch.

    The file itself only says when the box thinks it wrote ("2026-12-08
    22:42"), and it says it in the box's own timezone. The Hub knows better:
    it knows which commit the file came from, and when that commit was made.
    """
    if not commit:
        return 0.0
    with _lock:
        if _commit_cache["sha"] == commit and _commit_cache["written_at"]:
            return float(_commit_cache["written_at"])
    written = 0.0
    try:
        with httpx.Client(timeout=HF_TIMEOUT_S, follow_redirects=True) as client:
            response = client.get(f"{HF_API}/api/models/{REPO}", headers=_headers())
        response.raise_for_status()
        stamp = str(response.json().get("lastModified") or "")
        if stamp:
            written = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except Exception as exc:  # noqa: BLE001 - the network is the Hub's problem
        log.warning("training: could not read the preview repo's age: %s", exc)
    if written:
        with _lock:
            _commit_cache.update({"sha": commit, "written_at": written})
    return written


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
    meta: dict[str, str] = {}
    outcome = _fetch(STATUS_FILE, target, meta=meta)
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
    written_at = _written_at(meta.get("commit", "")) if outcome == "ok" else 0.0
    with _lock:
        if data is None and _cache["data"] is not None:
            # Keep the last good reading; only the freshness note changes.
            data = _cache["data"]
            stale = True
        _cache.update({"at": now, "data": data, "error": error, "stale": stale})
        if written_at:
            _cache["written_at"] = written_at
        if meta.get("commit"):
            _cache["commit"] = meta["commit"]
    if data is not None and not stale:
        # A fresh reading is also the moment to copy out a run that has ended,
        # while the numbers are still there to copy.
        try:
            _archive_finished(data)
        except Exception as exc:  # noqa: BLE001 - the archive is not the panel
            log.warning("training: archive sweep failed: %s", exc)
    return data


def status_error() -> str | None:
    """Why there is nothing to show, in one sentence."""
    with _lock:
        return _cache.get("error")


def status_is_stale() -> bool:
    """Whether this is the last good reading rather than a fresh one."""
    with _lock:
        return bool(_cache.get("stale"))


def status_outdated_for_s() -> float:
    """How long ago the training box last wrote. 0 when we do not know."""
    with _lock:
        written = float(_cache.get("written_at") or 0.0)
    if not written:
        return 0.0
    return max(0.0, time.time() - written)


def status_outdated() -> bool:
    """Whether the training box has stopped writing.

    The box writes every half hour. A file that has not moved for hours means
    the box is gone -- asleep, shut down, off the network -- and nothing is
    being trained, whatever the file still claims. This is the difference
    between "the Hub did not answer" (a network hiccup, the last thing we
    know stays on screen) and "the box has gone quiet" (the run is over).
    """
    return status_outdated_for_s() > TRAINING_FRESH_MAX_S


def last_write() -> str:
    """When the box says it last wrote, in the box's own words."""
    data = status()
    if not data:
        return ""
    return str(data.get("updated_at") or "")


def runs() -> list[dict]:
    """The runs that are going on right now.

    A run that has ended is not one of these. It is over when it has spent the
    iterations it was given, or when it has been archived by hand -- and an
    archived run is kept, not shown: the archive is where the panel's past
    lives.

    And a run in a file the training box has stopped writing is not one of
    these either. The file says a run was going on; the box says otherwise.
    """
    data = status()
    if not data:
        return []
    if status_outdated():
        return []
    items = data.get("runs")
    if not isinstance(items, list):
        return []
    source = str(data.get("source") or "")
    archived = {row["run_key"] for row in db.training_runs()}
    out = []
    for run in items:
        if not isinstance(run, dict):
            continue
        if run_key(run, source) in archived:
            continue
        if budget_spent(run):
            continue
        out.append(run)
    return out


# --------------------------------------------------------------------------- a run's identity, and its end
#
# The status file says which run it came from in `source`: "microduck_rl ·
# 2026-12-08_13-08-47_...". The trailing part is the run's directory, and it
# is the same string the published manifest carries in `training.run` -- so
# that is how a finished run is matched to the policy it produced.

def run_id(source: str) -> str:
    """The run directory a status file came from."""
    if not source:
        return ""
    return source.split("·")[-1].strip()


def run_key(run: dict, source: str) -> str:
    """What makes a run a run: the directory it ran in, and the task in it."""
    return f"{run_id(source)}|{run.get('task_id') or ''}"


def budget_spent(run: dict) -> bool:
    """Whether the run has used up the iterations it was given.

    The iteration number is the checkpoint index and the count is the number of
    iterations, so a run that finished its last one sits at `total - 1`: a
    4500-iteration run ends on checkpoint 4499. That is what "over" means
    here, and it is the only thing the status file can tell us about it.
    """
    try:
        total = int(run.get("total_iters") or 0)
        iteration = int(run.get("iteration") or 0)
    except (TypeError, ValueError):
        return False
    if total <= 0:
        return False
    return iteration + 1 >= total


def published_repo(run: dict, source: str) -> str | None:
    """The policy WE published from this run, if it is on the shelf.

    Only our own account counts: a stranger's policy trained on the same task
    is a different thing, and calling it "the result of our run" would be a
    claim we cannot back.
    """
    from . import catalog  # imported here to avoid a cycle at module load

    ident = run_id(source)
    if not ident:
        return None
    task_id = str(run.get("task_id") or "")
    for entry in catalog.load_catalogue():
        if not entry.ours:
            continue
        block = entry.training
        if block.get("run") != ident:
            continue
        if task_id and block.get("task_id") not in (None, "", task_id):
            continue
        return entry.repo_id
    return None


def policy_url(repo_id: str) -> str | None:
    """The site's own page for a policy, by repo id."""
    from . import catalog

    for entry in catalog.load_catalogue():
        if entry.repo_id == repo_id:
            return f"/p/{entry.slug}"
    return None


def _keep_clip(row_id: int, name: str, revision: str = "") -> str | None:
    """Copy one clip out of the Hub into the archive.

    The Hub deletes a run's clips as the next run pushes its own, so the copy
    is what makes the film of a finished run survive.

    `revision` matters more than it looks. A clip name carries the iteration
    and not the run -- "flamingo-v2-ramp-it1000-stages.mp4" is a name two runs
    can both use -- so the file on the Hub today may be a DIFFERENT run's
    measurement at the same iteration. Reading it at the commit the run's own
    status file came from is the only way to be sure the film belongs to the
    numbers next to it. The training box pushes the clip before the next
    status, so it is already there at that commit.

    Returns the name the clip was stored under, or None if it could not be
    kept.
    """
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    cached = HF_CACHE_DIR / REPO.replace("/", "_") / name
    source = cached
    if revision:
        at_commit = HF_CACHE_DIR / REPO.replace("/", "_") / f"{revision}-{name}"
        if _fetch(name, at_commit, revision=revision) == "ok":
            source = at_commit
    if not (source.is_file() and source.stat().st_size > 0):
        if _fetch(name, cached) != "ok":
            return None
        source = cached
    stored = f"{row_id}-{name}"
    target = TRAINING_CLIP_DIR / stored
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    except OSError as exc:
        log.warning("training: could not keep the clip %s: %s", name, exc)
        return None
    return stored


def status_at(revision: str) -> dict | None:
    """The status file as it was at a given revision of the preview repo.

    The repo holds one run at a time: the next run overwrites the status
    file, and the clips the file names are deleted. When a run has ended and
    the next one has already started, the finished run's own numbers are in
    the repo's history -- and that is where they are read from.
    """
    target = HF_CACHE_DIR / REPO.replace("/", "_") / f"status-{revision}.json"
    if _fetch(STATUS_FILE, target, revision=revision) != "ok":
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("training: the status file at %s is not readable: %s", revision, exc)
        return None


def archive_run(run: dict, source: str, revision: str = "") -> dict | None:
    """Copy one finished run into the archive: its numbers, and its clip.

    The payload is the status file's own run block, kept whole -- the numbers,
    the curve, the note. It is the only copy that will exist once the
    training box overwrites the file it came from.

    `revision` is the commit the status file came from, when we know it: the
    clip is read from there, so it is the run's own film and not a later
    run's file with the same name.
    """
    key = run_key(run, source)
    if not key.strip("|"):
        return None
    row = db.training_run_put(
        key,
        task_id=str(run.get("task_id") or ""),
        label=run.get("label"),
        source=source,
        iteration=run.get("iteration"),
        total_iters=run.get("total_iters"),
        updated_at=run.get("updated_at"),
        published_repo=published_repo(run, source),
        payload=run,
    )
    clip = run.get("clip")
    if isinstance(clip, str) and clip:
        stored = _keep_clip(int(row["id"]), clip, revision)
        if stored:
            row = db.training_run_put(key, clip=stored)
    log.info("training: archived %s (%s)", key, row.get("label") or "")
    return row


def sweep(force: bool = False) -> list[dict]:
    """Archive the runs that have ended. Returns the ones just archived.

    Called whenever the status file is read, so a run is copied out of the
    way as soon as it is over -- not when somebody happens to look at the
    page. `force` archives whatever is there, which is what the CLI does when
    a run was stopped before it spent its budget.
    """
    data = status()
    if not data:
        return []
    return _archive_finished(data, force=force)


def _archive_finished(data: dict, force: bool = False, revision: str = "") -> list[dict]:
    """Copy the runs in one status reading that have ended into the archive."""
    items = data.get("runs")
    if not isinstance(items, list):
        return []
    source = str(data.get("source") or "")
    if not revision:
        with _lock:
            revision = str(_cache.get("commit") or "")
    known = {row["run_key"]: row for row in db.training_runs()}
    archived: list[dict] = []
    for run in items:
        if not isinstance(run, dict):
            continue
        key = run_key(run, source)
        row = known.get(key)
        if row is not None:
            # A run that moved on after we archived it was not over: put it
            # back on the panel.
            try:
                moved = int(run.get("iteration") or 0) > int(row.get("iteration") or 0)
            except (TypeError, ValueError):
                moved = False
            if moved:
                db.training_run_delete(key)
            continue
        if not (force or budget_spent(run)):
            continue
        try:
            new = archive_run(run, source, revision)
        except Exception as exc:  # noqa: BLE001 - one bad run must not stop the rest
            log.warning("training: could not archive %s: %s", key, exc)
            continue
        if new:
            archived.append(new)
    return archived


def archived_runs(limit: int = 5) -> list[dict]:
    """The finished runs, newest first, ready to be shown."""
    out = []
    for row in db.training_runs():
        run = dict(row.get("payload") or {})
        run["archived_id"] = row.get("id")
        run["archived_at"] = row.get("archived_at")
        run["clip"] = row.get("clip")
        repo = row.get("published_repo")
        if not repo:
            # The policy may have been put on the shelf after the run was
            # archived -- the run is finished either way, but the link to it
            # should appear as soon as there is one.
            repo = published_repo(run, str(row.get("source") or ""))
        run["published_repo"] = repo
        run["policy_url"] = policy_url(repo) if repo else None
        out.append(run)
        if len(out) >= limit:
            break
    return out


def archive_clip_response(row_id: int) -> Response:
    """Serve an archived clip, from our own copy of it.

    The Hub's copy is gone by now -- the training box deletes a run's clips as
    the next run pushes its own -- so this is the only copy there is.
    """
    row = db.training_run_by_id(row_id)
    name = (row or {}).get("clip")
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return Response(
            "no such archived clip\n", status_code=404, media_type="text/plain; charset=utf-8"
        )
    target = TRAINING_CLIP_DIR / name
    if not target.is_file():
        return Response(
            "the archived clip is not on this disk\n",
            status_code=404,
            media_type="text/plain; charset=utf-8",
        )
    return FileResponse(target, media_type="video/mp4")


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


def chart_svg(series: list[dict], total_iters: int, threshold: float = THRESHOLD_MM,
              aria: str = "训练中策略的弱侧离地高度随迭代的变化") -> str:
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
        f'aria-label="{aria}">'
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

