"""The 3D replays recorded from the simulator.

`microduck-sim/tools/export_replays.py` runs each published policy through the
same rollout that produces its preview clip and writes, into `app/static/replay/`:

    scene-<scene>.json / .bin   the robot: bodies, geoms, decimated meshes
    <slug>.json / .bin          one policy's body poses, frame by frame
    index.json                  which slugs have one

This module is the site's side of that: it answers "does this policy have a
replay, and where are its files", so a policy without one simply gets no 3D
section and keeps its clip. Nothing here reaches the network -- the files are
static, and the browser loads them directly.
"""

from __future__ import annotations

import json
from typing import Any

from .config import BASE_DIR

REPLAY_DIR = BASE_DIR / "app" / "static" / "replay"
STATIC_DIR = BASE_DIR / "app" / "static"

#: Read once and kept until the file changes. It is a kilobyte, but the policy
#: page is the busiest page on the site and this is on its request path.
_cache: dict[str, Any] = {"mtime": None, "index": {}}


def _index() -> dict:
    path = REPLAY_DIR / "index.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if _cache["mtime"] != mtime:
        try:
            _cache["index"] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A half-written index must not take the policy page down with it.
            _cache["index"] = {}
        _cache["mtime"] = mtime
    return _cache["index"] or {}


def _version(name: str, base: Path = REPLAY_DIR) -> str:
    """A cache-buster for one static file, so a redeploy is not served stale.

    Size and mtime rather than a content hash: the mesh buffer is over a megabyte
    and this runs on every policy page request.
    """
    try:
        stat = (base / name).stat()
    except OSError:
        return "0"
    return f"{int(stat.st_mtime)}-{stat.st_size}"


def for_policy(slug: str) -> dict | None:
    """The replay for one policy slug, or None when none was recorded.

    The URLs carry a version so the browser's cache cannot outlive the files;
    the binary mesh and pose buffers are named inside the JSON documents, and the
    viewer appends the scene's version to the mesh and this policy's version to
    its own buffers.
    """
    record = (_index().get("policies") or {}).get(slug)
    if not record:
        return None
    scene = record.get("scene") or "walk"
    scene_json = f"scene-{scene}.json"
    poses_json = record.get("file")
    if not poses_json:
        return None
    scene_version = _version(scene_json)
    return {
        "base": "/assets/replay/",
        "version": _version(poses_json),
        # The mesh buffer is versioned with the scene rather than with this
        # policy: the scene can change while every policy's poses stay the same,
        # and nginx serves /assets/ as immutable for 30 days.
        "sceneVersion": scene_version,
        "sceneUrl": f"/assets/replay/{scene_json}?v={scene_version}",
        "posesUrl": f"/assets/replay/{poses_json}?v={_version(poses_json)}",
        # three.js is imported by the viewer at run time rather than statically,
        # so that it carries a version like every other asset: nginx serves
        # /assets/ as immutable, and a static import inside a module cannot be
        # cache-busted.
        "threeUrl": (
            "/assets/vendor/three.module.min.js"
            f"?v={_version('vendor/three.module.min.js', STATIC_DIR)}"
        ),
        "scene": scene,
        "frames": record.get("frames"),
        "hz": record.get("hz"),
        "bodies": record.get("bodies"),
        "bytes": record.get("bytes"),
        "duration_s": record.get("duration_s"),
        "duck_time_s": record.get("duck_time_s"),
        "fell_over": record.get("fell_over"),
    }


def slugs_with_replay() -> set[str]:
    """Every slug that has one, for the pages that mark the ones that do not.

    Cheap enough to call on the catalogue page: the index is already cached, and
    this is a set of names rather than a stat per policy.
    """
    return set((_index().get("policies") or {}).keys())


def scene_url(scene: str) -> str:
    """The scene document, for anything that needs it without a policy."""
    name = f"scene-{scene}.json"
    return f"/assets/replay/{name}?v={_version(name)}"
