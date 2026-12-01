"""Discovering policies on the Hugging Face Hub.

The catalogue is not hand-maintained. It is whatever repos carry our tag right
now, and each repo's `manifest.json` is the contract -- the site reads the
manifest and derives everything else from it.

Two practical notes about the Hub, both learned the hard way:

* The API (`/api/models`) rate-limits anonymous callers by IP, so listing wants
  an `HF_TOKEN`. The file endpoints (`/raw/`, `/resolve/`) do not.
* `manifest.json` never names the preview video. The daemon resolves it by path
  convention, in this order: `media/preview.mp4`, `preview.mp4`, any video whose
  name starts with `preview`, any video at all, then any gif. We mirror that.

Everything is cached in SQLite. A listing is one API call every CATALOG_TTL_S
seconds; if it fails we serve the cache and say so, rather than showing an empty
site.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import db
from .config import CATALOG_TTL_S, HF_API, HF_OWNER, HF_TAG, HF_TOKEN
from .policy import InstallPlan, build_plan, derive_class

log = logging.getLogger("catalog")

# The daemon's preview resolution order, in full. We can only probe the concrete
# names without a file listing, but those cover everything we publish.
PREVIEW_NAMES = (
    "media/preview.mp4",
    "preview.mp4",
    "media/preview.webm",
    "preview.webm",
    "media/preview.mov",
    "preview.mov",
    "replay.mp4",
)


@dataclass
class PolicyEntry:
    """One policy: the manifest the Hub holds, plus whatever the site knows."""

    repo_id: str
    manifest: dict
    meta: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.meta.get("name") or self.manifest.get("name") or self.repo_id.rsplit("/", 1)[-1].removeprefix("microduck-")

    @property
    def klass(self) -> str:
        override = (self.meta.get("install_class") or "").strip().upper()
        if override in ("A", "B", "C", "S"):
            return override
        return derive_class(self.manifest)

    @property
    def description(self) -> str:
        return self.meta.get("zh") or self.manifest.get("description") or ""

    @property
    def licence(self) -> str:
        eval_block = self.manifest.get("eval") or {}
        return self.meta.get("licence") or eval_block.get("license") or eval_block.get("licence") or ""

    @property
    def training(self) -> dict:
        return self.manifest.get("training") or {}

    @property
    def task_id(self) -> str:
        return str(self.training.get("task_id") or "")

    @property
    def preview_url(self) -> str:
        if self.meta.get("preview_url"):
            return str(self.meta["preview_url"])
        cached = self.meta.get("_preview")
        return cached or ""

    def plan(self, period_s: float | None = None) -> InstallPlan:
        return build_plan(self.manifest, self.repo_id, name=self.name, period_s=period_s)


def _client() -> httpx.Client:
    headers = {"User-Agent": "microduck-platform/1.0"}
    if HF_TOKEN:
        headers["Authorization"] = f"Bearer {HF_TOKEN}"
    return httpx.Client(headers=headers, timeout=20.0, follow_redirects=True)


def list_repos(client: httpx.Client | None = None) -> tuple[list[str], str | None]:
    """Repo ids under our owner carrying our tag. Returns (ids, error)."""
    own = client or _client()
    url = f"{HF_API}/api/models"
    params = {"author": HF_OWNER, "filter": f"tag:{HF_TAG}", "full": "true", "limit": "200"}
    try:
        resp = own.get(url, params=params)
        if resp.status_code == 429:
            return [], "Hub 对本机 IP 限流了。设置 HF_TOKEN 之后重试。"
        if resp.status_code >= 400:
            return [], f"Hub 返回 {resp.status_code}。"
        payload = resp.json()
    except Exception as exc:  # network, DNS, timeout
        return [], f"连不上 Hugging Face：{exc}"

    if isinstance(payload, dict) and "error" in payload:
        return [], str(payload["error"])
    if not isinstance(payload, list):
        return [], "Hub 返回了意料之外的格式。"

    return [item["id"] for item in payload if isinstance(item, dict) and item.get("id")], None


def fetch_manifest(repo_id: str, client: httpx.Client | None = None) -> tuple[dict | None, str | None]:
    """A repo's manifest.json. A repo without one is still a policy."""
    own = client or _client()
    url = f"{HF_API}/{repo_id}/raw/main/manifest.json"
    try:
        resp = own.get(url)
    except Exception as exc:
        return None, f"连不上 Hugging Face：{exc}"
    if resp.status_code == 404:
        return None, None
    if resp.status_code >= 400:
        return None, f"Hub 返回 {resp.status_code}。"
    try:
        data = json.loads(resp.text)
    except ValueError:
        return None, "manifest.json 不是合法的 JSON。"
    return (data if isinstance(data, dict) else None), None


def resolve_preview(repo_id: str, client: httpx.Client | None = None) -> str | None:
    """The preview video path, by the daemon's own convention."""
    own = client or _client()
    for name in PREVIEW_NAMES:
        url = f"{HF_API}/{repo_id}/resolve/main/{name}"
        try:
            resp = own.head(url)
        except Exception:
            return None
        if resp.status_code == 200:
            return name
    return None


def refresh(force: bool = False) -> dict:
    """Re-discover the catalogue and cache it. Returns a summary."""
    age = db.cache_age_seconds()
    if not force and age is not None and age < CATALOG_TTL_S:
        return {"refreshed": False, "reason": f"缓存还有 {int(CATALOG_TTL_S - age)} 秒新鲜", "count": len(db.cache_all())}

    with _client() as client:
        repos, error = list_repos(client)
        if error:
            # Keep the cache. An empty catalogue because the Hub hiccuped would be
            # worse than a slightly stale one.
            cached = db.cache_all()
            return {"refreshed": False, "error": error, "count": len(cached)}
        for repo_id in repos:
            manifest, err = fetch_manifest(repo_id, client)
            if err:
                db.cache_put(repo_id, None, None, error=err)
                continue
            if manifest is None:
                # No manifest: the daemon would still load it, but there is nothing
                # to build a policy entry from.
                db.cache_put(repo_id, None, None, error="没有 manifest.json")
                continue
            preview = resolve_preview(repo_id, client)
            siblings = [{"rfilename": preview}] if preview else []
            db.cache_put(repo_id, manifest, siblings)

    # Drop repos that no longer carry the tag -- but only if we actually got a
    # listing. An empty result can mean "no repos yet" or "the listing came back
    # short", and wiping the cache on that is how the site ends up empty for no
    # reason.
    if repos:
        with db.db() as conn:
            placeholders = ",".join("?" for _ in repos)
            conn.execute(
                f"DELETE FROM catalog_cache WHERE repo_id NOT IN ({placeholders})",
                tuple(repos),
            )

    return {"refreshed": True, "count": len(db.cache_all())}


def load_catalogue() -> list[PolicyEntry]:
    """Every cached policy, with the site's own metadata merged in."""
    metas = db.all_policy_meta()
    entries: list[PolicyEntry] = []
    for row in db.cache_all():
        manifest = row.get("manifest")
        if not manifest:
            continue
        repo_id = row["repo_id"]
        meta = dict(metas.get(repo_id) or {})
        siblings = row.get("siblings") or []
        if not meta.get("preview_url") and siblings:
            meta["_preview"] = siblings[0].get("rfilename")
        entries.append(PolicyEntry(repo_id=repo_id, manifest=manifest, meta=meta))
    entries.sort(key=lambda e: (e.klass, e.name))
    return entries


def catalogue_status() -> dict[str, Any]:
    age = db.cache_age_seconds()
    return {
        "owner": HF_OWNER,
        "tag": HF_TAG,
        "authenticated": bool(HF_TOKEN),
        "age_s": age,
        "stale": age is None or age > CATALOG_TTL_S,
        "count": len(db.cache_all()),
    }
