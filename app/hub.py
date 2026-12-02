"""Serving the Hub's preview clips through this site.

**Why this exists.** The catalogue's preview videos live on huggingface.co,
and the template pointed the visitor's browser straight at them. That request
never touches this server -- so none of what this side has (a Cloudflare edge,
a warm disk cache, an origin whose route to the Hub is fast) can help a
visitor whose own route to the Hub is slow. The same 733 KB clip measured
0.064 s from this server and 62 s from a visitor in China: the file is the
same size, the route is not. Fetching the clip here and serving it back puts
the slow leg where it is fast and leaves the visitor's fast leg fast.

**What it is not.** An open proxy. It serves exactly one file per policy --
the preview clip the catalogue already names -- and only for a repo that is
in the catalogue. Every other shape of request is a 404. The site is not a
way to pull arbitrary files off the Hub, and it is not a way to pull a whole
repo: the policy model is 15 MB and the catalogue's own previews are the
thing people come here to watch.

**The cache.** A clip is written to disk once and served from there after
that, so the second visitor costs the origin nothing and the Hub is asked
once per clip rather than once per view. The cache is capped; past the cap
the oldest files go first.

**When the fetch fails.** We redirect to the Hub and let the visitor's
browser try. For a visitor whose route to the Hub is good, that works; for
one whose is not, nothing we could do would have worked anyway.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path, PurePosixPath

import httpx
from fastapi.responses import FileResponse, RedirectResponse, Response

from . import catalog
from .config import (
    HF_API,
    HF_CACHE_DIR,
    HF_CACHE_MAX_BYTES,
    HF_TIMEOUT_S,
    HF_TOKEN,
)

log = logging.getLogger("hub")

# The content types the previews actually come in. A file we do not recognise
# is served as bytes: the browser will not play it, but it will not be
# mistaken for HTML either.
_MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".gif": "image/gif",
}

# One lock per file, so a page of cards that all want the same clip fetch it
# once instead of once each.
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

# How much disk the cache is using, roughly. The walk below makes it exact.
_CACHE_BYTES = 0


def _lock_for(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def _media_type(path: str) -> str:
    return _MEDIA_TYPES.get(PurePosixPath(path).suffix.lower(), "application/octet-stream")


def _catalogue_preview(repo_id: str) -> str | None:
    """The preview clip this policy has, if the catalogue knows the policy.

    `preview_url` is the path inside the repo, which is what the catalogue
    worked out from the Hub's file listing (or what the site's own metadata
    says). Empty means the policy has no preview.
    """
    for entry in catalog.load_catalogue():
        if entry.repo_id == repo_id:
            return entry.preview_url or None
    return None


def _cache_path(repo_id: str, path: str) -> Path | None:
    """Where the cached copy of one clip lives, or None if we will not cache it.

    The path comes from the catalogue, which took it from the Hub's file
    listing -- but it is still a path, and paths are what people write
    traversal into. Only plain names: no `..`, no absolute paths, no
    separators inside a name.
    """
    owner, _, repo = repo_id.partition("/")
    if not owner or not repo:
        return None
    if "://" in path or path.startswith("/"):
        return None
    parts = PurePosixPath(path).parts
    if not parts:
        return None
    for part in parts:
        if part in ("", ".", "..") or "/" in part or "\\" in part:
            return None
    return HF_CACHE_DIR / owner / repo / Path(*parts)


def _fetch(repo_id: str, path: str, target: Path) -> str:
    """Fetch one file from the Hub into the cache. "ok", "missing" or "error"."""
    url = f"{HF_API}/{repo_id}/resolve/main/{path}"
    headers = {"Authorization": f"Bearer {HF_TOKEN}"} if HF_TOKEN else {}
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    try:
        # The Hub redirects a file to its CDN with a signed URL, so the
        # redirect has to be followed -- and the signature is short-lived,
        # which is fine: we write the bytes to disk once.
        with httpx.stream(
            "GET", url, headers=headers, timeout=HF_TIMEOUT_S, follow_redirects=True
        ) as response:
            if response.status_code == 404:
                return "missing"
            if response.status_code >= 400:
                log.warning("hub: %s -> HTTP %s", url, response.status_code)
                return "error"
            with open(temporary, "wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        os.replace(temporary, target)
        return "ok"
    except Exception as exc:  # the network is the Hub's problem, not ours
        log.warning("hub: could not fetch %s: %s", url, exc)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        return "error"


def _enforce_cache_limit() -> None:
    """Keep the cache under its cap, dropping the oldest clips first."""
    global _CACHE_BYTES
    if _CACHE_BYTES < HF_CACHE_MAX_BYTES:
        return
    if not HF_CACHE_DIR.exists():
        return
    files = []
    for path in HF_CACHE_DIR.rglob("*"):
        try:
            if path.is_file():
                files.append(path)
        except OSError:
            continue
    files.sort(key=lambda p: p.stat().st_mtime)
    total = 0
    for path in files:
        try:
            total += path.stat().st_size
        except OSError:
            continue
    for path in files:
        if total <= HF_CACHE_MAX_BYTES:
            break
        try:
            size = path.stat().st_size
            path.unlink()
            total -= size
        except OSError:
            continue
    _CACHE_BYTES = total


def preview_response(repo_id: str, path: str) -> Response:
    """Serve one preview clip, through us rather than straight from the Hub."""
    global _CACHE_BYTES
    expected = _catalogue_preview(repo_id)
    if not expected or path != expected:
        # Not a preview of a policy in the catalogue. This is the line that
        # keeps the site from being a way to pull anything off the Hub.
        return Response(
            "no such preview: the catalogue does not list this clip\n",
            status_code=404,
            media_type="text/plain; charset=utf-8",
        )

    cached = _cache_path(repo_id, path)
    if cached is None:
        return Response("no such preview\n", status_code=404, media_type="text/plain; charset=utf-8")

    if cached.is_file() and cached.stat().st_size > 0:
        return FileResponse(cached, media_type=_media_type(path))

    lock = _lock_for(str(cached))
    with lock:
        # Another request may have filled the cache while we waited.
        if cached.is_file() and cached.stat().st_size > 0:
            return FileResponse(cached, media_type=_media_type(path))

        outcome = _fetch(repo_id, path, cached)
        if outcome == "missing":
            return Response(
                "the Hub does not have this file\n",
                status_code=404,
                media_type="text/plain; charset=utf-8",
            )
        if outcome == "error":
            # We could not fetch it. Let the visitor's browser try the Hub
            # directly: for a visitor whose route there is good, that works.
            return RedirectResponse(
                f"{HF_API}/{repo_id}/resolve/main/{path}", status_code=302
            )

        try:
            _CACHE_BYTES += cached.stat().st_size
        except OSError:
            pass
        _enforce_cache_limit()

    return FileResponse(cached, media_type=_media_type(path))
