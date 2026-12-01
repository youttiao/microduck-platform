"""Discovering policies on the Hugging Face Hub.

The catalogue is not hand-maintained. It is whatever repos under our account
look like policies, and each repo's `manifest.json` is the contract -- the site
reads the manifest and derives everything else from it.

Three practical things about the Hub, all learned the hard way:

* The API (`/api/models`, `/api/spaces`) rate-limits anonymous callers by IP,
  so listing wants an `HF_TOKEN`. The file endpoints (`/raw/`, `/resolve/`) do
  not.
* A repo being a policy is decided by its **files**, not by its tags. A repo
  counts when it carries both `policy.onnx` and `manifest.json`. Tags are easy
  to forget when a repo is created outside our publisher, and a policy that
  exists but is not tagged is invisible -- the exact thing a user would report
  as "my policy is missing from the site". The `microduck` tag and the
  `microduck-slot:<slot>` tag are still read, but as metadata and as a filter
  you can apply on top, not as the admission criterion.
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
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import db
from .config import CATALOG_TTL_S, HF_API, HF_OWNER, HF_TAG, HF_TOKEN
from .policy import InstallPlan, build_plan, derive_class, validate_manifest

log = logging.getLogger("catalog")

# The two files that together make a repo a policy.
POLICY_FILE = "policy.onnx"
MANIFEST_FILE = "manifest.json"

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

# The tag our publisher puts on a policy repo, and the one it puts on a
# slot policy to say which slot it belongs to.
SLOT_TAG_PREFIX = "microduck-slot:"


@dataclass
class Repo:
    """One repository under our account on the Hub."""

    repo_id: str
    kind: str = "model"  # "model" | "space"
    tags: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    library_name: str | None = None
    front_matter_tags: list[str] = field(default_factory=list)

    @property
    def is_policy(self) -> bool:
        return POLICY_FILE in self.files and MANIFEST_FILE in self.files

    @property
    def tagged(self) -> bool:
        """Carries our tag, so it is discoverable as a policy from the Hub itself."""
        return HF_TAG in self.tags or HF_TAG in self.front_matter_tags

    @property
    def slot_hint(self) -> str | None:
        """The slot this policy belongs to, from the `microduck-slot:<slot>` tag.

        A hint, not a fact: the daemon reads the slot from the `policy load`
        argument, and the install class is decided by the manifest.
        """
        for source in (self.tags, self.front_matter_tags):
            for tag in source:
                if tag.startswith(SLOT_TAG_PREFIX):
                    slot = tag[len(SLOT_TAG_PREFIX) :].strip()
                    if slot:
                        return slot
        return None


@dataclass
class PolicyEntry:
    """One policy: the manifest the Hub holds, plus whatever the site knows.

    The manifest is the contract. Everything the page shows that is not the
    manifest -- the Chinese description, whether it walks, whether it falls --
    is site-owned metadata and may be absent.
    """

    repo_id: str
    manifest: dict
    meta: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return (
            self.meta.get("name")
            or self.manifest.get("name")
            or self.repo_id.rsplit("/", 1)[-1].removeprefix("microduck-")
        )

    @property
    def slot_hint(self) -> str | None:
        """The slot this policy claims, from the `microduck-slot:<slot>` tag."""
        return self.meta.get("_slot_hint")

    @property
    def klass(self) -> str:
        """Which install path this policy takes.

        The publisher writes the class into the manifest's `eval` block, having
        read the training config as well as the manifest -- so that is the
        authority. We derive the same answer from the manifest alone as a
        fallback, and a disagreement between the two is itself worth showing,
        because it means the manifest says one thing and the run says another.
        """
        published = (self.eval.get("install_class") or "").strip().upper()
        derived = derive_class(self.manifest, self.slot_hint)
        override = (self.meta.get("install_class") or "").strip().upper()
        if override in ("A", "B", "C", "S"):
            # A human corrected it on this site. That beats everything else.
            return override
        if published in ("A", "B", "C", "S"):
            return published
        return derived

    @property
    def class_mismatch(self) -> bool:
        """The published class and the one the manifest implies disagree."""
        published = (self.eval.get("install_class") or "").strip().upper()
        if published not in ("A", "B", "C", "S"):
            return False
        return published != derive_class(self.manifest, self.slot_hint)

    @property
    def problems(self) -> list[str]:
        """What the daemon would make of this manifest. Empty list = it survives."""
        return validate_manifest(self.manifest)

    @property
    def render(self) -> dict:
        """The render report the publisher shipped inside the manifest.

        This is the evidence: it was produced when the policy was published and
        reviewed then. It is also the only version of it that still exists
        when the simulator service is down.
        """
        report = self.eval.get("render")
        return report if isinstance(report, dict) else {}

    @property
    def command_prose(self) -> list[tuple[str, str]]:
        """The command channel, described for a human.

        `command.twist` / `head` / `body` are prose the publisher writes for
        the reader -- "flag: 0 = stand on two feet" -- not numbers. The daemon
        reads none of it.
        """
        command = self.manifest.get("command") or {}
        rows = []
        for key, label in (("twist", "转向"), ("head", "头部"), ("body", "身体")):
            value = command.get(key)
            if isinstance(value, str) and value.strip():
                rows.append((label, value.strip()))
        return rows

    @property
    def description(self) -> str:
        return self.meta.get("zh") or self.manifest.get("description") or ""

    @property
    def licence(self) -> str:
        eval_block = self.manifest.get("eval") or {}
        return (
            self.meta.get("licence")
            or eval_block.get("license")
            or eval_block.get("licence")
            or ""
        )

    @property
    def training(self) -> dict:
        return self.manifest.get("training") or {}

    @property
    def eval(self) -> dict:
        return self.manifest.get("eval") or {}

    @property
    def task_id(self) -> str:
        return str(self.training.get("task_id") or "")

    @property
    def preview_url(self) -> str:
        if self.meta.get("preview_url"):
            return str(self.meta["preview_url"])
        cached = self.meta.get("_preview")
        return cached or ""

    @property
    def tagged(self) -> bool:
        return HF_TAG in (self.meta.get("_tags") or []) or HF_TAG in (
            self.meta.get("_front_matter_tags") or []
        )

    def plan(self, period_s: float | None = None) -> InstallPlan:
        return build_plan(
            self.manifest,
            self.repo_id,
            name=self.name,
            period_s=period_s,
            slot_hint=self.slot_hint,
            klass=self.klass,
        )


def _parse_front_matter(text: str) -> tuple[list[str], dict[str, str]]:
    """The YAML front matter of a model card: its tags and its scalars.

    Hand-parsed on purpose -- the whole file is a list of `- tag` lines and
    `key: value` lines, and a YAML dependency is not worth a 1 GB server.
    """
    if not text.startswith("---"):
        return [], {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return [], {}
    body = parts[1]

    tags: list[str] = []
    scalars: dict[str, str] = {}
    in_tags = False
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- "):
            if in_tags:
                tags.append(line[2:].strip().strip("\"'"))
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip().strip("\"'")
        if key == "tags":
            in_tags = True
            if value:
                tags.append(value)
            continue
        in_tags = False
        scalars[key] = value
    return tags, scalars


def _client() -> httpx.Client:
    headers = {"User-Agent": "microduck-platform/1.0"}
    if HF_TOKEN:
        headers["Authorization"] = f"Bearer {HF_TOKEN}"
    return httpx.Client(headers=headers, timeout=20.0, follow_redirects=True)


def _hub_error(payload: Any) -> str | None:
    if isinstance(payload, dict) and "error" in payload:
        return str(payload["error"])
    return None


def list_repos(client: httpx.Client | None = None) -> tuple[list[Repo], str | None]:
    """Every repo under our account, models and spaces alike.

    Tag-independent on purpose: whether a repo is a policy is decided by its
    files, not by whether somebody remembered to tag it.
    """
    own = client or _client()
    repos: list[Repo] = []
    errors: list[str] = []

    for kind, endpoint in (("model", "models"), ("space", "spaces")):
        url = f"{HF_API}/api/{endpoint}"
        params = {"author": HF_OWNER, "full": "true", "limit": "200"}
        try:
            resp = own.get(url, params=params)
        except Exception as exc:
            errors.append(f"{endpoint}: {exc}")
            continue
        if resp.status_code == 429:
            errors.append(f"{endpoint}: Hub 对本机 IP 限流了。设置 HF_TOKEN 之后重试。")
            continue
        if resp.status_code >= 400:
            errors.append(f"{endpoint}: Hub 返回 {resp.status_code}。")
            continue
        try:
            payload = resp.json()
        except ValueError:
            errors.append(f"{endpoint}: Hub 返回的不是 JSON。")
            continue
        if (err := _hub_error(payload)) is not None:
            errors.append(f"{endpoint}: {err}")
            continue
        if not isinstance(payload, list):
            errors.append(f"{endpoint}: Hub 返回了意料之外的格式。")
            continue

        for item in payload:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            files = []
            for sibling in item.get("siblings") or []:
                name = sibling.get("rfilename") if isinstance(sibling, dict) else sibling
                if name:
                    files.append(name)
            repos.append(
                Repo(
                    repo_id=item["id"],
                    kind=kind,
                    tags=list(item.get("tags") or []),
                    files=files,
                    library_name=item.get("library_name"),
                )
            )

    if not repos and errors:
        return [], "; ".join(errors)
    return repos, None


def list_files(repo_id: str, kind: str, client: httpx.Client | None = None) -> list[str]:
    """The file list of one repo, when the listing did not include it."""
    own = client or _client()
    endpoint = "models" if kind == "model" else "spaces"
    try:
        resp = own.get(f"{HF_API}/api/{endpoint}/{repo_id}/tree/main")
        if resp.status_code >= 400:
            return []
        payload = resp.json()
    except Exception:
        return []
    if not isinstance(payload, list):
        return []
    return [e["path"] for e in payload if isinstance(e, dict) and e.get("type") == "file" and e.get("path")]


def fetch_manifest(repo_id: str, client: httpx.Client | None = None) -> tuple[dict | None, str | None]:
    """A repo's manifest.json. A repo without one is not a policy."""
    own = client or _client()
    url = f"{HF_API}/{repo_id}/raw/main/{MANIFEST_FILE}"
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


def fetch_readme(repo_id: str, client: httpx.Client | None = None) -> tuple[list[str], dict[str, str]]:
    """The model card's front matter: its tags and its scalars."""
    own = client or _client()
    try:
        resp = own.get(f"{HF_API}/{repo_id}/raw/main/README.md")
        if resp.status_code >= 400:
            return [], {}
        return _parse_front_matter(resp.text)
    except Exception:
        return [], {}


def resolve_preview(repo_id: str, files: list[str] | None = None, client: httpx.Client | None = None) -> str | None:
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
        return {
            "refreshed": False,
            "reason": f"缓存还有 {int(CATALOG_TTL_S - age)} 秒新鲜",
            "count": len(db.cache_all()),
        }

    with _client() as client:
        repos, error = list_repos(client)
        if error:
            # Keep the cache. An empty catalogue because the Hub hiccuped would be
            # worse than a slightly stale one.
            cached = db.cache_all()
            return {"refreshed": False, "error": error, "count": len(cached)}

        seen = set()
        for repo in repos:
            seen.add(repo.repo_id)
            if not repo.files:
                repo.files = list_files(repo.repo_id, repo.kind, client)
            if not repo.is_policy:
                continue
            repo.front_matter_tags, scalars = fetch_readme(repo.repo_id, client)
            repo.library_name = repo.library_name or scalars.get("library_name")
            manifest, err = fetch_manifest(repo.repo_id, client)
            if err:
                db.cache_put(repo.repo_id, None, None, error=err)
                continue
            if manifest is None:
                db.cache_put(repo.repo_id, None, None, error="没有 manifest.json")
                continue
            preview = resolve_preview(repo.repo_id, repo.files, client)
            db.cache_put(
                repo.repo_id,
                manifest,
                {
                    "files": repo.files,
                    "tags": repo.tags,
                    "front_matter_tags": repo.front_matter_tags,
                    "slot_hint": repo.slot_hint,
                    "library_name": repo.library_name,
                    "kind": repo.kind,
                    "preview": preview,
                },
            )

    # Drop repos that no longer look like policies -- but only if we actually
    # got a listing. An empty result can mean "nothing published yet" or "the
    # listing came back short", and wiping the cache on that is how the site
    # ends up empty for no reason.
    if seen:
        with db.db() as conn:
            placeholders = ",".join("?" for _ in seen)
            conn.execute(
                f"DELETE FROM catalog_cache WHERE repo_id NOT IN ({placeholders})",
                tuple(seen),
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
        extra = row.get("siblings") or {}
        if not meta.get("preview_url") and extra.get("preview"):
            meta["_preview"] = extra["preview"]
        meta["_tags"] = extra.get("tags") or []
        meta["_front_matter_tags"] = extra.get("front_matter_tags") or []
        meta["_slot_hint"] = extra.get("slot_hint")
        meta["_library_name"] = extra.get("library_name")
        meta["_repo_kind"] = extra.get("kind")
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
