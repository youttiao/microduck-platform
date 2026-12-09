"""The motion library: the human motions the duck is being taught, and the votes on them.

The library is BUILT offline, by
`microduck_rl/scripts/retarget/build_motion_showcase.py`, and committed here as
static files:

    motions.json          the manifest: one entry per motion
    scene-motions.json    the scene: the duck's bodies plus the human's bones
    scene-motions.bin     the meshes
    <slug>.json / .bin    one motion's body poses, frame by frame
    <slug>.svg            the poster: the human's motion, drawn as a stick figure

Nothing here runs a simulator. The poses were computed once, by the same
retargeting that produces the training references, so what the page shows and
what the policy is asked to copy are the same motion.

The votes are the point of the page: the library is bigger than the training
budget, so the order it gets trained in is the visitors' call.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import BASE_DIR

MOTION_DIR = BASE_DIR / "app" / "static" / "motions"
STATIC_DIR = BASE_DIR / "app" / "static"

#: Read once and kept until the file changes.
_cache: dict[str, Any] = {"mtime": None, "motions": []}


def _version(name: str, base: Path = MOTION_DIR) -> str:
    """A cache-buster for one static file, so a redeploy is not served stale."""
    try:
        stat = (base / name).stat()
    except OSError:
        return "0"
    return f"{int(stat.st_mtime)}-{stat.st_size}"


def load() -> list[dict]:
    """Every motion in the library, in the manifest's order."""
    path = MOTION_DIR / "motions.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    if _cache["mtime"] != mtime:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            _cache["motions"] = list(data.get("motions") or [])
        except (OSError, ValueError):
            # A half-written manifest must not take the page down with it.
            _cache["motions"] = []
        _cache["mtime"] = mtime
    return _cache["motions"]


def get(slug: str) -> dict | None:
    for motion in load():
        if motion.get("slug") == slug:
            return motion
    return None


def replay_config(slug: str) -> dict | None:
    """The viewer's configuration for one motion, or None when there is none.

    The URLs carry a version so the browser's cache cannot outlive the files.
    The scene is shared by every motion of one family, so it carries the
    scene's version and each motion carries its own.

    The scene is PER FAMILY: the CMU clips' human is a 30-bone skeleton with
    fingers and a thumb, and the generated clips' is SMPL-H's 21 bones with no
    fingers at all, so the two cannot share one scene -- the bodies a scene
    does not have would be drawn as a pile of boxes at the origin. Each
    motion therefore says which scene file it is drawn against.
    """
    motion = get(slug)
    if not motion:
        return None
    scene_json = motion.get("sceneFile") or "scene-motions.json"
    poses_json = f"{slug}.json"
    if not (MOTION_DIR / scene_json).exists() or not (MOTION_DIR / poses_json).exists():
        return None
    scene_version = _version(scene_json)
    poses_version = _version(poses_json)
    doc_path = MOTION_DIR / poses_json
    try:
        doc = json.loads(doc_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {
        "base": "/assets/motions/",
        "version": poses_version,
        "sceneVersion": scene_version,
        "sceneUrl": f"/assets/motions/{scene_json}?v={scene_version}",
        "posesUrl": f"/assets/motions/{poses_json}?v={poses_version}",
        "threeUrl": (
            "/assets/vendor/three.module.min.js"
            f"?v={_version('vendor/three.module.min.js', STATIC_DIR)}"
        ),
        "scene": "motions",
        "frames": doc.get("frames"),
        "hz": doc.get("hz"),
        "bodies": doc.get("bodies"),
        "bytes": doc.get("poseBytes"),
        "duration_s": doc.get("duration_s"),
    }
