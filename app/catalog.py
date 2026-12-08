"""Discovering policies on the Hugging Face Hub.

The catalogue is not hand-maintained. It is whatever repos on the Hub look
like policies, and each repo's `manifest.json` is the contract -- the site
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

**Who we scan.** The catalogue used to be "whatever is under our own account",
which is the one thing a site that wants to be useful to strangers cannot be:
nobody had published under our account, so the page was empty while over a
thousand community policies sat on the Hub already tagged for exactly this.
So the scope is now *tags across the whole Hub* (`HF_DISCOVER_TAGS`), plus our
own account. Admission is still the file rule -- a tag only makes a repo
visible to us, it does not make it a policy.

**How we keep that affordable.** The Hub hands out each repo's commit `sha` in
the listing, and that is the whole trick: a repo whose `sha` has not moved
since the last refresh keeps its cached manifest, and a refresh of a thousand
repos costs one listing plus a handful of manifest fetches. The first cold
refresh is the expensive one; after that it is nearly free.

Everything is cached in SQLite. A listing is one API call every CATALOG_TTL_S
seconds; if it fails we serve the cache and say so, rather than showing an empty
site.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

import httpx

from . import db, renders
from .config import (
    CATALOG_TTL_S,
    HF_API,
    HF_DISCOVER_LIMIT,
    HF_DISCOVER_TAGS,
    HF_FETCH_WORKERS,
    HF_OWNER,
    HF_TAG,
    HF_TOKEN,
)
from .policy import (
    DEFAULT_SERVOS,
    SERVO_INFO,
    InstallPlan,
    build_plan,
    derive_class,
    normalise_servos,
    servo_of,
    servo_problem,
    strip_servo_suffix,
    validate_manifest,
    version_of,
)

log = logging.getLogger("catalog")

# How long the parsed catalogue is reused before it is rebuilt. A refresh runs
# every fifteen minutes; a few seconds of staleness costs nothing and saves
# every request the cost of re-parsing a thousand manifests.
_ROWS_TTL_S = 5.0
_ROWS_CACHE: tuple[float, list[dict]] | None = None
_CATALOGUE_CACHE: tuple[float, list["PolicyEntry"]] | None = None
# Reentrant: `load_catalogue` holds it while asking `_cached_rows` for the
# rows, and `_cached_rows` takes it too. A plain Lock there is a deadlock.
_CACHE_LOCK = threading.RLock()

# The two files that together make a repo a policy.
POLICY_FILE = "policy.onnx"
MANIFEST_FILE = "manifest.json"

# The daemon's preview resolution order, in full. The first two are exact
# names; after that it is "any video whose name starts with preview", then
# "any video", then "any gif". The listing already gave us the file list, so
# we can follow the real convention instead of probing names one by one.
PREVIEW_EXACT = ("media/preview.mp4", "preview.mp4")
VIDEO_SUFFIXES = (".mp4", ".webm", ".mov", ".mkv", ".avi")
GIF_SUFFIXES = (".gif", ".webp")

# The tag our publisher puts on a policy repo, and the one it puts on a
# slot policy to say which slot it belongs to.
SLOT_TAG_PREFIX = "microduck-slot:"

# The Hub's listing paginates with a cursor and hands the next one back in the
# `Link` header. 500 a page is the practical ceiling.
PAGE_SIZE = 500
MAX_PAGES = 20


@dataclass
class Repo:
    """One repository on the Hub."""

    repo_id: str
    kind: str = "model"  # "model" | "space"
    tags: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    library_name: str | None = None
    front_matter_tags: list[str] = field(default_factory=list)
    # The commit the listing was taken at. The cache key for everything else.
    sha: str | None = None

    @property
    def owner(self) -> str:
        return self.repo_id.split("/", 1)[0] if "/" in self.repo_id else ""

    @property
    def stem(self) -> str:
        return self.repo_id.rsplit("/", 1)[-1]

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

    @property
    def fingerprint(self) -> str:
        """What has to change before we re-fetch this repo's manifest.

        The commit sha covers the files. The tags are in there too, because
        adding a tag on the Hub does not move the commit -- and the slot hint
        the tag carries is worth knowing about.
        """
        return f"{self.sha or ''}|{','.join(sorted(self.tags))}"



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
    # The URL-safe name, made unique across the catalogue by `load_catalogue`.
    slug: str = ""
    # The same policy trained against another servo. Filled in by
    # `load_catalogue`, which is the only place that sees the whole catalogue.
    variants: list["PolicyEntry"] = field(default_factory=list)

    @property
    def servos(self) -> str:
        """The servo this policy was trained against.

        The duck's body is the same for both, so everything else about the
        policy is unchanged -- but the plant is not, and a policy trained
        against one servo is not the same policy on a duck with the other one.
        A manifest that says nothing is read as the servo the duck ships with.
        """
        return servo_of(self.manifest)

    @property
    def servo_label(self) -> str:
        """The servo, as a reader would name it.

        A policy that carries a version tag says so here: two versions of the
        same action against the same servo are two different weights, and a
        reader has to be able to tell them apart before picking one.
        """
        label = SERVO_INFO.get(self.servos, {}).get("label", self.servos)
        version = version_of(self.name)
        return f"{label} {version}" if version else label

    @property
    def servo_note(self) -> str:
        return SERVO_INFO.get(self.servos, {}).get("note", "")

    @property
    def family_keys(self) -> set[str]:
        """The keys that say "this is the same policy, a different servo".

        Two of them, because either one can carry the answer: the training
        task id (`...-MicroDuck` vs `...-MicroDuck-HD1910`) and the policy name
        (`flamingo-cycle` vs `flamingo-cycle-hd1910`). A policy that has
        neither is its own family.
        """
        keys: set[str] = set()
        task = self.task_id.strip()
        if task:
            keys.add(f"task:{strip_servo_suffix(task)}")
        name = self.name.strip()
        if name:
            keys.add(f"name:{strip_servo_suffix(name)}")
        return keys

    @property
    def name(self) -> str:
        raw = (
            self.meta.get("name")
            or self.manifest.get("name")
            or self.repo_id.rsplit("/", 1)[-1].removeprefix("microduck-")
        )
        return raw if isinstance(raw, str) else str(raw)

    @property
    def owner(self) -> str:
        """Who published it. With a community catalogue this is the interesting bit."""
        return self.repo_id.split("/", 1)[0] if "/" in self.repo_id else ""

    @property
    def ours(self) -> bool:
        """Published by this site's own account -- one we trained and shipped.

        The catalogue is mostly other people's policies, so this is what the list
        page marks and what the "只看本站已发布" filter keeps. It is a fact about
        who owns the repo, not a claim about quality: ours is no more tested than
        a stranger's.
        """
        return self.owner == HF_OWNER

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
    def servo_problem(self) -> str | None:
        """The servo named in the manifest, when it names one nobody has.

        Separate from `problems` on purpose: the daemon does not read
        `robot.servos`, so a manifest with a servo this site does not know is
        perfectly loadable. It just does not say which duck the weights are
        for, and that is worth saying.
        """
        return servo_problem(self.manifest)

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
        command = self.manifest.get("command")
        if not isinstance(command, dict):
            return []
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
        """The licence, from wherever it happens to be written down.

        Ours are published with it in the manifest. A community policy usually
        has no licence field at all, and then the Hub tag is the only place it
        was recorded -- `license:apache-2.0` is the Hub's own convention.
        """
        eval_block = self.manifest.get("eval")
        eval_block = eval_block if isinstance(eval_block, dict) else {}
        return (
            self.meta.get("licence")
            or eval_block.get("license")
            or eval_block.get("licence")
            or self.hub_licence
            or ""
        )

    @property
    def hub_licence(self) -> str:
        """The `license:<name>` Hub tag, if the repo carries one."""
        for source in (self.meta.get("_tags") or [], self.meta.get("_front_matter_tags") or []):
            for tag in source:
                if isinstance(tag, str) and tag.startswith("license:"):
                    return tag.split(":", 1)[1].strip()
        return ""

    @property
    def training(self) -> dict:
        block = self.manifest.get("training")
        return block if isinstance(block, dict) else {}

    @property
    def eval(self) -> dict:
        block = self.manifest.get("eval")
        return block if isinstance(block, dict) else {}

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
    def preview_is_image(self) -> bool:
        """Whether this policy's preview is a picture rather than a movie.

        A gif is a preview the daemon accepts, so the site has to be able to
        show it: put it in a `<video>` and the browser gives up and the page
        says the preview is broken, about a file that was never broken.
        """
        return is_image_preview(self.preview_url)

    @property
    def thumb_url(self) -> str:
        """A poster frame for the catalogue grid, when we rendered one.

        Most of the catalogue shipped without a preview, so the card had
        nothing to show. We render those ourselves on a machine that can
        afford it; this is where the card's picture comes from.
        """
        if self.preview_url:
            # It has a preview of its own. Its card shows that.
            return ""
        return renders.thumb_url(self.slug) or ""

    @property
    def clip_url(self) -> str:
        """The preview clip for this policy, when we rendered one."""
        if self.preview_url:
            return ""
        return renders.clip_url(self.slug) or ""

    @property
    def fell_over(self) -> bool | None:
        """Whether the duck toppled in our render of this policy.

        None when we have not rendered it, or when the policy brought its own
        preview -- then the verdict is the publisher's, not ours.
        """
        if self.preview_url:
            return None
        return renders.fell_over(self.slug)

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


def _list_pages(
    client: httpx.Client,
    url: str,
    params: dict[str, str],
) -> tuple[list[dict], str | None]:
    """Every model/space the listing returns, following the Hub's cursor pages.

    The Hub paginates with a cursor and hands the next page back in the `Link`
    header. Ignoring it means silently dropping everything past the first page
    -- which is how a catalogue of a thousand policies turns into a catalogue
    of five hundred, with nothing in the logs to say so.
    """
    items: list[dict] = []
    next_url: str | None = url
    next_params: dict[str, str] | None = dict(params)
    pages = 0

    while next_url and pages < MAX_PAGES:
        try:
            # A shorter timeout than the client's default: a listing that hangs
            # should give up in seconds, not minutes -- there are six of them
            # and a refresh is on the critical path of the site's first paint.
            resp = client.get(next_url, params=next_params, timeout=12.0)
        except Exception as exc:
            return items, f"{url}: {exc}"
        if resp.status_code == 429:
            return items, "Hub 对本机 IP 限流了。设置 HF_TOKEN 之后重试。"
        if resp.status_code >= 400:
            return items, f"{url}: Hub 返回 {resp.status_code}。"
        try:
            payload = resp.json()
        except ValueError:
            return items, f"{url}: Hub 返回的不是 JSON。"
        if (err := _hub_error(payload)) is not None:
            return items, f"{url}: {err}"
        if not isinstance(payload, list):
            return items, f"{url}: Hub 返回了意料之外的格式。"
        items.extend(item for item in payload if isinstance(item, dict))

        next_url, next_params = _next_link(resp.headers.get("link") or resp.headers.get("Link"))
        pages += 1

    return items, None


# The Hub's `Link` header: `<https://...&cursor=...>; rel="next"`. Matched with
# a regex rather than split on "," -- the cursor is long and splitting on a
# comma inside a URL is how a page silently disappears.
_LINK_NEXT = re.compile(r"<([^>]+)>\s*;\s*rel\s*=\s*\"?next\"?", re.IGNORECASE)


def _next_link(header: str | None) -> tuple[str | None, dict[str, str] | None]:
    """The `rel="next"` URL out of a Link header, if there is one.

    The Hub's next link is absolute and already carries the cursor, so the
    query is dropped when we follow it.
    """
    if not header:
        return None, None
    match = _LINK_NEXT.search(header)
    if match:
        url = match.group(1).strip()
        if url:
            return url, None
    return None, None


def _repo_from_item(item: dict, kind: str) -> Repo | None:
    repo_id = item.get("id")
    if not repo_id or not isinstance(repo_id, str):
        return None
    files = []
    for sibling in item.get("siblings") or []:
        name = sibling.get("rfilename") if isinstance(sibling, dict) else sibling
        if name:
            files.append(name)
    return Repo(
        repo_id=repo_id,
        kind=kind,
        tags=[t for t in (item.get("tags") or []) if isinstance(t, str)],
        files=files,
        library_name=item.get("library_name"),
        sha=item.get("sha") if isinstance(item.get("sha"), str) else None,
    )


def list_repos(client: httpx.Client | None = None) -> tuple[list[Repo], list[str]]:
    """Every repo worth looking at: our own account, plus the whole Hub by tag.

    Tag-independent on purpose: whether a repo is a policy is decided by its
    files, not by whether somebody remembered to tag it. The tags here are the
    *discovery* scope -- how we find a stranger's repo at all -- and the file
    rule is the admission criterion.

    The errors come back with the list, and they matter: a listing that
    half-worked is not a smaller catalogue, it is an incomplete one, and the
    caller has to be able to tell the difference. Otherwise a Hub hiccup on
    one tag listing makes the site forget everything the other listings found.
    """
    own = client or _client()
    repos: dict[str, Repo] = {}
    errors: list[str] = []

    def absorb(items: list[dict], kind: str) -> None:
        for item in items:
            repo = _repo_from_item(item, kind)
            if repo is None:
                continue
            # First one wins, but a richer one replaces a poorer one: the
            # owner listing and the tag listing both carry the same fields, so
            # this only matters if one of them came back without siblings.
            existing = repos.get(repo.repo_id)
            if existing is None or (not existing.files and repo.files):
                repos[repo.repo_id] = repo

    for kind, endpoint in (("model", "models"), ("space", "spaces")):
        url = f"{HF_API}/api/{endpoint}"
        items, err = _list_pages(
            own, url, {"author": HF_OWNER, "full": "true", "limit": str(PAGE_SIZE)}
        )
        if err:
            errors.append(err)
        absorb(items, kind)

    for tag in HF_DISCOVER_TAGS:
        for kind, endpoint in (("model", "models"), ("space", "spaces")):
            url = f"{HF_API}/api/{endpoint}"
            items, err = _list_pages(
                own, url, {"filter": tag, "full": "true", "limit": str(PAGE_SIZE)}
            )
            if err:
                errors.append(f"{tag} {endpoint}: {err}")
            absorb(items, kind)

    return list(repos.values()), errors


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


def resolve_preview(files: list[str] | None = None) -> str | None:
    """The preview video path, by the daemon's own convention.

    The daemon's order is: `media/preview.mp4`, `preview.mp4`, any video whose
    name starts with `preview`, any video at all, then any gif. The listing
    already gave us the file list, so following the real convention costs
    nothing -- where the old version probed seven hardcoded names over HTTP
    and still missed most of the cases the daemon would have found.
    """
    names = [f for f in (files or []) if isinstance(f, str) and f]
    lowered = {f.lower(): f for f in names}

    for exact in PREVIEW_EXACT:
        if exact in lowered:
            return lowered[exact]

    videos = [f for f in names if f.lower().endswith(VIDEO_SUFFIXES)]
    previews = [f for f in videos if PurePosixPath(f).name.lower().startswith("preview")]
    if previews:
        return sorted(previews)[0]
    if videos:
        return sorted(videos)[0]

    gifs = [f for f in names if f.lower().endswith(GIF_SUFFIXES)]
    if gifs:
        return sorted(gifs)[0]
    return None


def is_image_preview(url: str) -> bool:
    """Whether a preview path is a picture rather than a movie.

    The daemon's own convention lets a repo ship a gif as its preview -- "any
    gif" is the last step of its resolution order -- so a gif IS a preview.
    A `<video>` element cannot play one, so the templates have to know which
    kind of thing they are holding. Without this the site said "this preview
    will not open" about a file the browser could have shown.
    """
    return bool(url) and url.lower().endswith(GIF_SUFFIXES)


def _fetch_policy(repo: Repo, client: httpx.Client) -> tuple[Repo, dict | None, str | None]:
    """One repo's manifest and model card, in one go."""
    manifest, err = fetch_manifest(repo.repo_id, client)
    if err:
        return repo, None, err
    if manifest is None:
        return repo, None, "没有 manifest.json"
    repo.front_matter_tags, scalars = fetch_readme(repo.repo_id, client)
    repo.library_name = repo.library_name or scalars.get("library_name")
    return repo, manifest, None


def refresh(force: bool = False) -> dict:
    """Re-discover the catalogue and cache it. Returns a summary.

    Incremental: a repo whose commit sha and tags have not moved keeps the
    manifest we already cached, so a catalogue of a thousand policies costs one
    listing plus however many policies actually changed.
    """
    age = _listing_age_seconds()
    if age is None:
        # An install that predates the setting: fall back to the newest
        # manifest we fetched. It is a worse clock -- it says when the
        # catalogue last *changed* -- but it is better than refreshing on
        # every call.
        age = db.cache_age_seconds()
    if not force and age is not None and age < CATALOG_TTL_S:
        return {
            "refreshed": False,
            "reason": f"缓存还有 {int(CATALOG_TTL_S - age)} 秒新鲜",
            # How long until the listing actually goes stale, so a caller that
            # means to refresh when it does can wait that out instead of
            # guessing. The warm-up loop needs it: see `_warm_catalogue`.
            "fresh_for_s": max(0.0, CATALOG_TTL_S - age),
            "count": len(db.cache_all()),
        }

    with _client() as client:
        repos, errors = list_repos(client)
        if errors:
            # A listing that half-worked is an incomplete catalogue, not a
            # smaller one. Keep everything we have and say what went wrong.
            log.warning("catalogue: listing incomplete: %s", "; ".join(errors))
        if not repos:
            cached = db.cache_all()
            return {
                "refreshed": False,
                "error": "; ".join(errors) or "listing came back empty",
                "count": len(cached),
            }

        cached_rows = {row["repo_id"]: row for row in db.cache_all()}
        seen: set[str] = set()
        todo: list[Repo] = []
        unchanged = 0

        for repo in repos:
            seen.add(repo.repo_id)
            if not repo.files:
                repo.files = list_files(repo.repo_id, repo.kind, client)
            if not repo.is_policy:
                continue

            row = cached_rows.get(repo.repo_id)
            extra = (row or {}).get("siblings") or {}
            if (
                row
                and row.get("manifest")
                and extra.get("fp")
                and extra.get("fp") == repo.fingerprint
            ):
                # Nothing moved. Keep the cached manifest and the cached tags,
                # and do not touch the database -- a thousand pointless writes
                # is a thousand fsyncs.
                unchanged += 1
                continue
            todo.append(repo)

        # The cap keeps a cold refresh inside the 1 GB box. Sorted by repo id so
        # the cut is deterministic rather than whatever order the Hub listed --
        # otherwise a repo could fall off the end one refresh and back on the
        # next, and the catalogue would flicker.
        #
        # It caps growth, so a repo that is already cached does not count
        # against it: re-fetching one makes the catalogue no bigger, and its row
        # is already paid for. Counting those too meant that once the catalogue
        # reached the limit every refresh had no room left at all -- a policy
        # could publish a preview, or fix its manifest, and the site would keep
        # serving the old row for good.
        already = [repo for repo in todo if repo.repo_id in cached_rows]
        brand_new = [repo for repo in todo if repo.repo_id not in cached_rows]
        room = max(0, HF_DISCOVER_LIMIT - unchanged - len(already))
        if len(brand_new) > room:
            brand_new = sorted(brand_new, key=lambda r: r.repo_id)[:room]
        todo = already + brand_new

        fetched = 0
        if todo:
            with ThreadPoolExecutor(max_workers=max(1, HF_FETCH_WORKERS)) as pool:
                for repo, manifest, err in pool.map(lambda r: _fetch_policy(r, client), todo):
                    if err:
                        # A transient failure must not delete a policy we
                        # already have. Keep the manifest, record the error --
                        # the next refresh tries again.
                        previous = cached_rows.get(repo.repo_id)
                        if previous and previous.get("manifest"):
                            extra = previous.get("siblings") or {}
                            db.cache_put(repo.repo_id, previous["manifest"], extra, error=err)
                        else:
                            db.cache_put(repo.repo_id, None, None, error=err)
                        continue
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
                            "preview": resolve_preview(repo.files),
                            "sha": repo.sha,
                            "fp": repo.fingerprint,
                        },
                    )
                    fetched += 1

    # Drop the repos that no longer look like policies -- but ONLY when we are
    # sure we saw everything. This is the destructive half of a refresh, and
    # getting it wrong empties the site:
    #
    #   · a listing with errors is incomplete, so "not seen" means "we did not
    #     get to it", not "it is gone";
    #   · a listing that came back with far fewer repos than last time is
    #     either a truncated page or a filter that changed under us, and in
    #     neither case is it a reason to forget a thousand policies.
    #
    # Keeping a policy that was deleted on the Hub costs one stale card. Forgetting
    # a thousand that are still there costs the site.
    #
    # The remembered size only goes down when a listing was allowed to prune,
    # so a listing that came back short cannot talk itself into being believed.
    try:
        last_seen = int(db.get_setting("catalog_last_seen") or 0)
    except (TypeError, ValueError):
        last_seen = 0
    if not last_seen:
        # Nothing remembered yet -- on a fresh install the cache itself is the
        # best estimate of how big the catalogue should be.
        last_seen = len(cached_rows)
    threshold = max(1, last_seen // 2)
    drop_ok = not errors and len(seen) >= threshold

    if seen and drop_ok:
        with db.db() as conn:
            placeholders = ",".join("?" for _ in seen)
            conn.execute(
                f"DELETE FROM catalog_cache WHERE repo_id NOT IN ({placeholders})",
                tuple(seen),
            )
        db.set_setting("catalog_last_seen", str(len(seen)))
    elif seen:
        log.warning(
            "catalogue: keeping cached rows we did not see (listing had %d errors, "
            "saw %d of %d, last time %d)",
            len(errors),
            len(seen),
            len(cached_rows),
            last_seen,
        )

    invalidate_cache()
    # When we last *asked* the Hub -- not when we last fetched a manifest.
    # An unchanged catalogue keeps every row's old timestamp, so the newest
    # row says nothing about how fresh the listing is.
    db.set_setting("catalog_refreshed_at", str(time.time()))

    return {
        "refreshed": True,
        "count": len(db.cache_all()),
        "fetched": fetched,
        "unchanged": unchanged,
        "errors": errors or None,
    }


def _slugify(text: str) -> str:
    """A URL-safe name out of a policy name.

    The names come from a stranger's manifest, so they can hold anything: a
    slash, a space, a Chinese character. The slug is what goes in the URL.
    """
    slug = re.sub(r"[^a-z0-9._-]+", "-", text.strip().lower())
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug or "policy"


def _cached_rows() -> list[dict]:
    """The cache rows, parsed -- and parsed only once in a while.

    A community catalogue is a thousand-plus manifests. Parsing them on every
    request costs about a tenth of a second each time, on a one-core box that
    also has to serve the pages. The catalogue changes when a refresh runs,
    which is every fifteen minutes, so a few seconds of staleness costs
    nothing and saves every request the parse.
    """
    global _ROWS_CACHE
    hit = _ROWS_CACHE
    if hit is not None and time.monotonic() - hit[0] < _ROWS_TTL_S:
        return hit[1]
    with _CACHE_LOCK:
        hit = _ROWS_CACHE
        if hit is not None and time.monotonic() - hit[0] < _ROWS_TTL_S:
            return hit[1]
        rows = db.cache_all()
        _ROWS_CACHE = (time.monotonic(), rows)
        return rows


def invalidate_cache() -> None:
    """Throw the parsed catalogue away -- after a refresh, or a manual edit."""
    global _ROWS_CACHE, _CATALOGUE_CACHE
    with _CACHE_LOCK:
        _ROWS_CACHE = None
        _CATALOGUE_CACHE = None


def load_catalogue() -> list[PolicyEntry]:
    """Every cached policy, with the site's own metadata merged in.

    The slug is made unique here, once, for the whole catalogue. A community
    catalogue has names that collide -- several people published their own
    `microduck-walk` -- and a URL that resolves to whichever one was loaded
    first is a URL that lies.
    """
    global _CATALOGUE_CACHE
    hit = _CATALOGUE_CACHE
    if hit is not None and time.monotonic() - hit[0] < _ROWS_TTL_S:
        return hit[1]

    with _CACHE_LOCK:
        hit = _CATALOGUE_CACHE
        if hit is not None and time.monotonic() - hit[0] < _ROWS_TTL_S:
            return hit[1]

        metas = db.all_policy_meta()
        entries: list[PolicyEntry] = []
        for row in _cached_rows():
            manifest = row.get("manifest")
            if not isinstance(manifest, dict) or not manifest:
                continue
            repo_id = row["repo_id"]
            meta = dict(metas.get(repo_id) or {})
            extra = row.get("siblings") or {}
            if not isinstance(extra, dict):
                extra = {}
            if not meta.get("preview_url") and extra.get("preview"):
                meta["_preview"] = extra["preview"]
            meta["_tags"] = extra.get("tags") or []
            meta["_front_matter_tags"] = extra.get("front_matter_tags") or []
            meta["_slot_hint"] = extra.get("slot_hint")
            meta["_library_name"] = extra.get("library_name")
            meta["_repo_kind"] = extra.get("kind")
            entries.append(PolicyEntry(repo_id=repo_id, manifest=manifest, meta=meta))

        # Unique slugs. The first policy to claim a name keeps it; a later one
        # gets the owner's name in front, and if that collides too, a number.
        taken: set[str] = set()
        for entry in entries:
            base = _slugify(entry.name)
            slug = base
            owner = entry.owner
            if slug in taken and owner:
                slug = f"{_slugify(owner)}-{base}"
            suffix = 2
            while slug in taken:
                slug = f"{base}-{suffix}"
                suffix += 1
            entry.slug = slug
            taken.add(slug)

        entries.sort(key=lambda e: (e.klass, e.name.lower(), e.repo_id))
        _link_variants(entries)
        _CATALOGUE_CACHE = (time.monotonic(), entries)
        return entries


def _link_variants(entries: list[PolicyEntry]) -> None:
    """Give every policy the siblings it shares a family with.

    A family is one policy trained against more than one servo: the same
    task, the same reward, two sets of motors. The two are separate weights
    and separate pages -- the reader has to pick the one that matches the
    duck in front of them -- but they belong together, and a page that knows
    about the other one can say so instead of leaving the reader to guess.

    Only the same owner counts. Two strangers who happened to train the same
    task are not two versions of one policy, and merging them would be a
    claim the catalogue cannot support.
    """
    buckets: dict[str, list[PolicyEntry]] = {}
    for entry in entries:
        for key in entry.family_keys:
            buckets.setdefault(f"{entry.owner}|{key}", []).append(entry)

    for entry in entries:
        found: dict[str, PolicyEntry] = {}
        for key in entry.family_keys:
            for other in buckets.get(f"{entry.owner}|{key}", []):
                if other is entry or other.servos == entry.servos:
                    continue
                found[other.repo_id] = other
        entry.variants = sorted(found.values(), key=lambda e: (e.servos, e.name.lower()))


def catalogue_status() -> dict[str, Any]:
    """What the site knows about its own catalogue.

    The age is the age of the *listing*, not of the manifests: a repo whose
    commit has not moved keeps the manifest it had, so the newest row says
    nothing about when we last heard from the Hub.
    """
    age = _listing_age_seconds()
    rows = _cached_rows()
    owners = {row["repo_id"].split("/", 1)[0] for row in rows if "/" in row["repo_id"]}
    return {
        "owner": HF_OWNER,
        "tag": HF_TAG,
        "discover_tags": list(HF_DISCOVER_TAGS),
        "authenticated": bool(HF_TOKEN),
        "age_s": age,
        "stale": age is None or age > CATALOG_TTL_S,
        "count": len(rows),
        "owners": len(owners),
    }


def _listing_age_seconds() -> float | None:
    """How long ago we last asked the Hub for the listing."""
    raw = db.get_setting("catalog_refreshed_at")
    if not raw:
        return None
    try:
        return max(0.0, time.time() - float(raw))
    except (TypeError, ValueError):
        return None
