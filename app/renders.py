"""What we rendered ourselves, for the policies that shipped without a clip.

Most of the catalogue is somebody else's policy: a manifest, some weights, and
often no preview at all. The website's own simulator can render a policy on
demand -- except that it runs on the website's box, which has one core, no GPU
and about a gigabyte of RAM, so it is configured to refuse rather than spend
minutes and 600 MB per clip.

That rendering does not have to happen there. `microduck-sim/tools/render_catalogue.py`
runs the same simulator on a machine that can afford it and writes the results
into a renders root; this module is the website's side of that.

Everything is addressed by the website's own **slug**, which is unique (two
policies by different people can share a name) and is what the catalogue
already uses. The files are served by nginx straight out of the renders root,
so nothing here proxies anything: this module only decides whether a file is
there and builds its URL.

    renders/
      clips/<slug>.mp4         the preview clip
      thumbs/<slug>.jpg        a poster frame, for the catalogue grid
      replay/<slug>.bin        the body poses, for the 3D view
      replay/<slug>.json       the replay document
      replay/scene-walk.json   the robot, shared by every replay
      meta/<slug>.json         the render report
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from .config import BASE_DIR

log = logging.getLogger("renders")

#: Where the batch wrote its results. The same box serves them, so this is a
#: local path, not a URL.
RENDERS_ROOT = Path(os.environ.get("MICRODUCK_RENDERS", "/var/lib/microduck-renders"))

#: The prefix nginx serves them under.
RENDERS_URL = "/renders/"

STATIC_DIR = BASE_DIR / "app" / "static"

#: The render reports, by slug, with the mtime they were read at. A page of
#: cards asks for a few dozen of them.
_meta_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _version(name: str, base: Path = RENDERS_ROOT) -> str:
    """A cache-buster for one file in the renders root.

    nginx serves /renders/ with a long max-age, so an unversioned file stays
    stale for a month. Size and mtime rather than a content hash: the files
    are megabytes and this runs on the page's request path.
    """
    try:
        stat = (base / name).stat()
    except OSError:
        return "0"
    return f"{int(stat.st_mtime)}-{stat.st_size}"


def _exists(kind: str, slug: str, suffix: str) -> bool:
    if not slug or "/" in slug or slug.startswith("."):
        return False
    try:
        return (RENDERS_ROOT / kind / f"{slug}{suffix}").is_file()
    except OSError:
        return False


def thumb_url(slug: str) -> str | None:
    """The poster frame for a policy, when there is one."""
    if not _exists("thumbs", slug, ".jpg"):
        return None
    return f"{RENDERS_URL}thumbs/{slug}.jpg?v={_version(f'thumbs/{slug}.jpg')}"


def clip_url(slug: str) -> str | None:
    """The preview clip for a policy, when there is one."""
    if not _exists("clips", slug, ".mp4"):
        return None
    return f"{RENDERS_URL}clips/{slug}.mp4?v={_version(f'clips/{slug}.mp4')}"


def report(slug: str) -> dict[str, Any] | None:
    """The render report: did it fall over, how long, how fast it was."""
    if not _exists("meta", slug, ".json"):
        return None
    path = RENDERS_ROOT / "meta" / f"{slug}.json"
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    hit = _meta_cache.get(slug)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    _meta_cache[slug] = (stamp, data)
    return data


def fell_over(slug: str) -> bool | None:
    """Whether the duck fell over in the render, when we have one.

    This is the one fact that makes a render worth having on a card: a policy
    that topples in the simulation is not one anybody should spend a training
    run on, and the grid is where that is noticed.
    """
    data = report(slug)
    if not data:
        return None
    value = data.get("fell_over")
    return value if isinstance(value, bool) else None


def replay_for(slug: str) -> dict | None:
    """The 3D replay of a policy we rendered, in the viewer's own shape.

    The same fields `app.replays.for_policy` returns for the replays recorded
    from a trained policy, so the page does not have to know which is which.
    The difference is where the bytes live: the recorded replays are in the
    website's own repository, these are in the renders root.
    """
    doc_name = f"replay/{slug}.json"
    if not _exists("replay", slug, ".json"):
        return None
    try:
        doc = json.loads((RENDERS_ROOT / doc_name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None

    scene = doc.get("scene") or "walk"
    scene_json = f"scene-{scene}.json"
    if not (RENDERS_ROOT / "replay" / scene_json).is_file():
        # The scene travels with the replays: the viewer fetches the robot's
        # mesh from the same place it fetches the poses from, and the mesh is
        # one file for every policy.
        log.warning("renders: no scene %s for %s", scene_json, slug)
        return None

    version = _version(doc_name)
    return {
        "base": f"{RENDERS_URL}replay/",
        "version": version,
        # The robot is one file for every replay, so it carries its own version
        # and does not change when one policy is re-rendered.
        "sceneVersion": _version(f"replay/{scene_json}"),
        "sceneUrl": f"{RENDERS_URL}replay/{scene_json}",
        "posesUrl": f"{RENDERS_URL}replay/{slug}.json",
        "threeUrl": (
            "/assets/vendor/three.module.min.js"
            f"?v={_version('vendor/three.module.min.js', STATIC_DIR)}"
        ),
        "scene": scene,
        "frames": doc.get("frames"),
        "hz": doc.get("hz"),
        "bodies": doc.get("bodies"),
        "bytes": doc.get("poseBytes"),
        "duration_s": doc.get("duration_s"),
        "duck_time_s": doc.get("duck_time_s"),
        "fell_over": doc.get("fell_over"),
        # Our own render, not a clip the policy was published with. The page
        # says so, because a visitor has to know which one they are looking at.
        "rendered": True,
    }


def rendered_slugs() -> set[str]:
    """Every slug with a render, for the pages that mark the ones that do not."""
    try:
        return {p.stem for p in (RENDERS_ROOT / "clips").glob("*.mp4")}
    except OSError:
        return set()
