"""The MicroDuck policy platform -- catalogue, task board and install guide.

Everything is server-rendered. The catalogue and a policy's install instructions
are the core flows and they work with JavaScript switched off; JS is only used
for niceties (filtering the card grid without a round trip, copying a command).

The site is also meant to be used by an agent, not only by a person reading
it. That is why three things are here:

* every page has a JSON twin under `/api/`, with the install plan shaped for
  execution rather than for display (argv arrays, preconditions, success
  checks, what failure looks like);
* the three prompts we hand out are served as plain markdown at stable URLs, so
  an agent can fetch one instead of scraping a page;
* `llms.txt` and `robots.txt` say what the site is and where the interesting
  parts are.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import markupsafe
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import agent, catalog, db, hub, motions, prompts, renders, replays, sim, tasks, training
from .config import (
    AGENT_POLL_HOLD_S,
    BASE_DIR,
    CATALOG_TTL_S,
    HF_OWNER,
    HF_TAG,
    OWNER_TOKEN,
    SITE_ORIGIN,
    TRAINING_WATCH_S,
)
from .policy import (
    CLASS_INFO,
    DEFAULT_SERVOS,
    END_PHASE,
    PERIOD_RESOLUTION,
    SAFETY_NOTE,
    SERVO_INFO,
    SERVOS,
    SLOT_INFO,
    SLOTS,
    as_dict,
    format_number,
    manifest_period,
    phase_fit,
    render_markup,
    trained_period,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("platform")

STATIC_DIR = BASE_DIR / "app" / "static"
TEMPLATE_DIR = BASE_DIR / "app" / "templates"

app = FastAPI(title="MicroDuck 策略库", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


class _HeadIsGet:
    """Answer a HEAD request like the GET it stands for -- minus the body.

    FastAPI registers exactly the methods a route declares: an `@app.get`
    route does not answer HEAD (Starlette's own routes do). So every page
    here used to answer 405 to HEAD -- and HEAD is what a link checker, a
    crawler or an uptime monitor sends when it asks "is this URL alive?".
    The static files under /assets answered 200 all along, so the same site
    said two different things about itself depending on the URL.

    HTTP says HEAD is GET without the body (RFC 9110, 9.3.2). So: run the
    GET, keep the headers -- content-length included, because that is what
    the GET would have sent -- and drop the body on the way out. Starlette's
    file responses already drop it; the plain Response does not.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"].upper() != "HEAD":
            await self.app(scope, receive, send)
            return

        # Route it as a GET, or the router does not find the route at all.
        scope = {**scope, "method": "GET"}

        async def send_without_body(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app(scope, receive, send_without_body)


app.add_middleware(_HeadIsGet)


def _hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:10]
    except OSError:
        return "0"


def asset(name: str) -> str:
    """A static asset URL with a content hash, so nginx can cache it forever."""
    return f"/assets/{name}?v={_hash(STATIC_DIR / name)}"


templates.env.globals["asset"] = asset
templates.env.globals["SITE_ORIGIN"] = SITE_ORIGIN
templates.env.globals["CLASS_INFO"] = CLASS_INFO
templates.env.globals["SLOT_INFO"] = SLOT_INFO
templates.env.globals["SERVO_INFO"] = SERVO_INFO
templates.env.globals["SERVOS"] = SERVOS
templates.env.globals["DEFAULT_SERVOS"] = DEFAULT_SERVOS
templates.env.globals["SLOTS"] = SLOTS
templates.env.globals["SAFETY_NOTE"] = SAFETY_NOTE
templates.env.globals["HF_OWNER"] = HF_OWNER
templates.env.globals["HF_TAG"] = HF_TAG
templates.env.globals["PERIOD_RESOLUTION"] = PERIOD_RESOLUTION
templates.env.globals["END_PHASE"] = END_PHASE
templates.env.globals["sim_task_url"] = sim.task_url
# A link to a render the simulator does not have opens an error page, so the
# board asks it first. See app/sim.py.
templates.env.globals["sim_knows"] = sim.knows

# `**bold**` and `` `code` `` in the prose that comes from app/policy.py. The
# filter escapes everything else, so it is safe on any string.
def _markup_filter(text: str) -> markupsafe.Markup:
    return markupsafe.Markup(render_markup(text))


templates.env.filters["markup"] = _markup_filter

app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")

# The renders live outside the website's repository -- a batch of gigabytes that
# has no business in git -- and nginx serves them as static files. This mount
# is the fallback for a box where nginx does not (a laptop, a test run): the
# same files, served by the application, so the pages work either way.
if renders.RENDERS_ROOT.is_dir():
    app.mount(renders.RENDERS_URL.rstrip("/"), StaticFiles(directory=str(renders.RENDERS_ROOT)),
              name="renders")


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    # Warm the catalogue, but never let a slow Hub hold up the boot. The first
    # cold refresh of a community catalogue is a thousand manifests; doing that
    # inline would keep systemd's readiness check waiting and the site down.
    # The thread fills the cache and the pages pick it up when it lands.
    threading.Thread(target=_warm_catalogue, daemon=True, name="catalogue-warm").start()
    threading.Thread(target=_watch_training, daemon=True, name="training-watch").start()
    if sim.enabled():
        _start_live_rate_measurement()


def _watch_training() -> None:
    """Watch the run the panel is showing, and keep it when it ends.

    The training box holds one run at a time: the next run overwrites the
    status file, and the clips the file names are deleted from the Hub as new
    ones are pushed. So a finished run has to be copied out while it is still
    there -- and "while it is still there" is not a thing anybody schedules by
    hand. The thread sleeps most of its life.

    It sleeps FIRST: a page that is being read sweeps the archive anyway, so
    there is nothing to gain by racing the first request.
    """
    while True:
        time.sleep(TRAINING_WATCH_S)
        try:
            archived = training.sweep()
            for row in archived:
                log.info("training: archived %s", row.get("label") or row.get("run_key"))
        except Exception as exc:
            log.warning("training watch failed: %s", exc)


def _warm_catalogue() -> None:
    """Keep the catalogue warm, now and then.

    The refresh itself is cheap -- the Hub's listing carries a commit sha per
    repo, so a catalogue of a thousand policies costs one listing plus however
    many actually changed. That matters now that the catalogue is the Hub's
    and not ours: a stranger renames a repo or pushes a new manifest, and the
    site has to notice on its own. Nobody is going to restart the service for
    that.

    The loop sleeps between refreshes, and `refresh()` checks the TTL itself,
    so a slow Hub does not turn into a tight loop.
    """
    while True:
        wait = float(CATALOG_TTL_S)
        try:
            result = catalog.refresh()
            log.info("catalogue: %s", result)
            # `refresh()` skips while the listing is still fresh, and the listing
            # can have been written by something else -- a deploy's forced
            # refresh, an operator running `app.cli refresh-catalog --force` --
            # a moment *after* we went to sleep. Waking exactly CATALOG_TTL_S
            # later then lands a hair short of the TTL, this round is skipped,
            # and the catalogue sits stale for another whole TTL. That is how a
            # preview published at 08:58 did not show up until 10:10. So when we
            # are told how much freshness is left, wait that out and ask again.
            left = result.get("fresh_for_s") if isinstance(result, dict) else None
            if left:
                wait = float(left) + 1.0
        except Exception as exc:
            log.warning("catalogue refresh failed: %s", exc)
        time.sleep(wait)


def _start_live_rate_measurement() -> None:
    """Keep an eye on how fast the live stream really is.

    Off the request path on purpose: a page render must not wait five seconds
    to learn how slow the server is. The thread sleeps most of its life.
    """

    def loop() -> None:
        while True:
            try:
                ids = sim.policy_ids()
                if ids:
                    rate = sim.measure_live_rate(ids[0])
                    if rate is not None:
                        log.info("live stream: %.2f frames/s", rate)
                    # Whether the slow clip can be served is a fact about the
                    # simulator, not about one policy: if any policy has a
                    # published clip to slow down, the endpoint is there.
                    for pid in ids[:3]:
                        if sim.probe_slow(pid):
                            break
            except Exception as exc:
                log.info("live rate measurement failed: %s", exc)
            time.sleep(sim.LIVE_RATE_TTL_S)

    threading.Thread(target=loop, daemon=True, name="sim-live-rate").start()


# --------------------------------------------------------------------------- helpers


def _base_context(request: Request, **extra: Any) -> dict:
    context = {
        "request": request,
        # Which nav item is the current page. Empty means none of them is --
        # the default, because a page that forgets to say where it lives is
        # better off pointing at nothing than at the wrong thing.
        "nav": "",
        "counts": tasks.counts(),
        "catalogue_status": catalog.catalogue_status(),
        "sim_enabled": sim.enabled(),
    }
    context.update(extra)
    return context


def _find_policy(name: str) -> catalog.PolicyEntry | None:
    """Find a policy by anything that names it.

    The slug is the one that is guaranteed unique -- a community catalogue has
    several policies called `microduck-walk`, and a URL that resolves to
    whichever was loaded first is a URL that lies. The other forms are kept so
    that a link somebody typed in, or a repo id from the Hub, still works.
    """
    if not name:
        return None
    wanted = name.strip()
    entries = catalog.load_catalogue()
    for entry in entries:
        if entry.slug == wanted:
            return entry
    for entry in entries:
        if (
            entry.name == wanted
            or entry.repo_id == wanted
            or entry.repo_id.rsplit("/", 1)[-1] == wanted
        ):
            return entry
    # A repo id whose two halves were matched separately, e.g. "owner/repo".
    if "/" in wanted:
        owner, _, stem = wanted.partition("/")
        for entry in entries:
            if entry.owner == owner and entry.repo_id.rsplit("/", 1)[-1] == stem:
                return entry
    return None


def _same_name_policies(entry: catalog.PolicyEntry) -> list[dict[str, str]]:
    """The other policies that go by the same name.

    Names are not addresses. Thirty-odd names in this catalogue belong to more
    than one repository, and a plan fetched by name says nothing about that:
    the agent that asked for "backroll" gets one repository's plan, and has no
    way to know that three other people published a "backroll" too.

    So the plan says so, and names the alternatives. That is the difference
    between "here is the plan for the policy called backroll" and "here is the
    plan for the policy called backroll -- and here are the three others, in
    case you meant one of those".
    """
    others = []
    for other in catalog.load_catalogue():
        if other.slug == entry.slug or other.name != entry.name:
            continue
        others.append(
            {
                "name": other.name,
                "slug": other.slug,
                "repo": other.repo_id,
                "owner": other.owner,
                "url": f"{SITE_ORIGIN}/p/{other.slug}",
            }
        )
    return others


# The policy page asks for it by name too: a visitor who searched for a name
# that several people use should be able to see the others from the page they
# landed on, not only from the JSON an agent reads.
templates.env.globals["same_name_policies"] = _same_name_policies


def _no_such_policy(name: str) -> Response:
    """The JSON answer for a policy that is not in the catalogue.

    A 404, not a 200 with an `error` key in the body. The status code is what
    a machine reads first: an agent that fetched `install.json` for a name
    that does not exist has to be able to tell "there is no such policy" from
    "here is the plan" without parsing prose. The other `/api/` routes answer
    a missing resource the same way -- the 404 handler above returns
    `{"error": "not found"}` -- so this is not a new convention, it is the
    one that was already there.

    The body still says which name was not found: a typo and a slug that
    changed are different mistakes, and the message is what tells them apart.
    """
    return JSONResponse(
        {"error": f"没有这个策略：{name}"},
        status_code=404,
    )


def _period_for(entry: catalog.PolicyEntry) -> float | None:
    """The ground_pick_period this policy needs.

    The manifest's own `command.period_s` first: that is the period the policy
    was trained against, and the only value that is safe to set. The daemon
    discards the manifest's copy and reads the robot's config instead, which is
    exactly why this number has to travel from the manifest to the config.

    The task board's figure is the fallback, for a task with no published
    policy yet.
    """
    from_manifest = manifest_period(entry.manifest)
    if from_manifest:
        return from_manifest
    if entry.meta.get("period_s"):
        return float(entry.meta["period_s"])
    return tasks.period_for(entry.task_id)


def _sim_context(entry: catalog.PolicyEntry) -> dict:
    """What the render report says about this policy.

    The report that shipped inside the manifest (`eval.render`) wins: it was
    produced and looked at when the policy was published, and it is still
    there when the simulator service is down. The live simulator is the
    fallback.

    The simulator is asked either way, because it is the only one that knows
    whether there is a clip to serve: on a machine that does not render on
    demand, /render answers 503 for a policy with no published clip, and a
    <video> pointing at that is a black box.
    """
    meta = entry.render
    source = "manifest" if meta else None

    # Our own render of a policy that shipped without a report. It was produced
    # by the same simulator, on a machine that could afford to run it, and it
    # says more than the simulator service can: whether the duck fell over.
    own_report = renders.report(entry.slug)
    if not meta and own_report:
        meta = own_report
        source = "render"

    live_meta = None
    if sim.enabled():
        live_meta = sim.meta_for(entry.name, entry.repo_id)
        if not meta and live_meta:
            meta = live_meta
            source = "live"

    preview = sim.preview_state(meta, live_meta)

    return {
        "sim_meta": meta,
        "sim_meta_source": source,
        "sim_verdict": sim.verdict(meta),
        "sim_notes": sim.notes_of(meta),
        "sim_phase": sim.phase_check(meta),
        "sim_periods": sim.periods(meta),
        # Whether this report came from the renderer that is running now.
        "sim_fresh": sim.freshness(meta),
        # Whether the preview was cut short by the renderer's time limit.
        "sim_truncated": sim.truncated_state(meta),
        "sim_live_rate": sim.live_rate_text(),
        # Only a clip that is actually there gets a player.
        "sim_render_url": (
            sim.render_url(entry.name, entry.repo_id) if preview["available"] else None
        ),
        "sim_preview_note": preview["text"],
        "sim_preview_missing": preview["available"] is False,
        # The live view only when the simulator will actually serve it.
        "sim_live_url": (
            sim.live_url(entry.name, entry.repo_id) if sim.live_available() else None
        ),
        # The slow clip: the published preview at a third of the speed, so
        # the motion is readable. It needs a published clip to slow down and
        # an endpoint that will serve it.
        "sim_slow_url": (
            sim.slow_url(entry.name, entry.repo_id)
            if preview["available"] and sim.slow_available()
            else None
        ),
        # A clip we rendered ourselves, for a policy that was published without
        # one. The simulator cannot render on the website's own box, so this is
        # the batch that ran elsewhere -- the same simulator, the same robot,
        # the same rollout the clip would have come from.
        "render_clip_url": (
            renders.clip_url(entry.slug) if not entry.preview_url else None
        ),
        # What that render found: did the duck fall over, how long did it run.
        "render_report": renders.report(entry.slug),
    }


# --------------------------------------------------------------------------- pages


# How many cards one page holds. A community catalogue runs to a thousand
# policies; rendering them all means a page that takes a minute to load and a
# browser that has to keep a thousand video tags alive.
PAGE_SIZE = 48


def _query_string(filters: dict, page: int | None = None) -> str:
    """The current filters as a query string, so links keep them."""
    parts: list[str] = []
    # The search query goes first so a shared URL reads the way somebody typed
    # it. It has to be here at all: every pill, the pager and the reset link
    # are built from this, and one that forgets `q` throws the search away on
    # the next click.
    query = (filters.get("q") or "").strip()
    if query:
        parts.append(f"q={quote(query)}")
    # The filter dict calls it `klass` (a Python keyword is `class`, and the
    # template reads `filters.klass`); the query parameter is `class`. Reading
    # `filters.get("class")` here silently matched nothing, so no link ever
    # carried the class: every class pill pointed at the unfiltered catalogue,
    # and the only way to filter by install class was to edit the URL by hand.
    for key, param in (("klass", "class"), ("behaviour", "behaviour"), ("walks", "walks"),
                        ("servo", "servo"), ("stood", "stood")):
        value = filters.get(key)
        if value:
            parts.append(f"{param}={quote(str(value))}")
    if filters.get("tagged"):
        parts.append("tagged=1")
    if filters.get("ours"):
        parts.append("ours=1")
    if page and page > 1:
        parts.append(f"page={page}")
    return ("?" + "&".join(parts)) if parts else ""


def _filter_url(filters: dict, **override) -> str:
    """The catalogue URL with some filters replaced, so one link keeps the rest."""
    return "/" + _query_string({**filters, **override})


def _toggle_url(filters: dict, key: str) -> str:
    """The URL that flips one on/off filter and keeps every other one.

    Without this every pill has to spell out the other filters, and the one that
    forgets `ours` silently drops the filter somebody just turned on.
    """
    return _filter_url(filters, **{key: not filters.get(key)})


def _search_text(entry: catalog.PolicyEntry) -> str:
    """Everything a search query is matched against, lowercased once.

    The fields a person actually types: the policy's name, the slug and repo id
    they may have copied out of a URL or an install command, the description,
    and the training task it came from. The owner is already inside the repo
    id, so searching by author works without listing it twice.

    Deliberately not the manifest as a whole: a thousand manifests' worth of
    JSON keys would make almost every query match something, and a search that
    matches everything is the same as no search.
    """
    return " ".join(
        (entry.name, entry.slug, entry.repo_id, entry.description, entry.task_id)
    ).casefold()


def _form_filters(filters: dict) -> list[tuple[str, str]]:
    """The filters the search form carries as hidden inputs.

    The form is a plain GET to `/`, so whatever is already filtered has to
    travel with the query -- otherwise typing a search silently drops the
    class somebody had just picked.
    """
    out: list[tuple[str, str]] = []
    if filters.get("klass"):
        out.append(("class", filters["klass"]))
    if filters.get("behaviour"):
        out.append(("behaviour", filters["behaviour"]))
    if filters.get("walks"):
        out.append(("walks", filters["walks"]))
    if filters.get("servo"):
        out.append(("servo", filters["servo"]))
    if filters.get("tagged"):
        out.append(("tagged", "1"))
    if filters.get("ours"):
        out.append(("ours", "1"))
    return out


def _page_url(filters: dict, page: int) -> str:
    """The URL of one page of the catalogue.

    Page one is spelled without a `page=` parameter -- but it still starts at
    the site root. An empty href means "this very page", and that is exactly
    what the "previous" link on page two used to be: clicking it reloaded page
    two instead of going back to page one. The "1" in the middle of the window
    had the same problem.
    """
    if page <= 1:
        return "/" + _query_string(filters)
    return "/" + _query_string(filters, page)


def _feed_url(filters: dict, page: int) -> str:
    """The URL of the feed fragment for one page.

    The fragment is the same catalogue with the same filters on a different
    path, so the filters have to travel with it exactly as they do on the
    pager -- a feed that quietly dropped the filter somebody had picked would
    show them a different set of policies than the page they came from.
    """
    return "/feed" + _query_string(filters, page)


def _pager(page: int, pages: int, filters: dict) -> list[dict]:
    """The page links: first, previous, a window of numbers, next, last.

    The window is seven numbers wide, so on a catalogue of a thousand policies
    the two ends were out of reach: getting to the last page meant clicking
    "next" twenty-odd times, and there was no way back but doing it again.
    Both ends have a link of their own now.
    """
    if pages <= 1:
        return []
    window = 7
    start = max(1, min(page - window // 2, pages - window + 1))
    end = min(pages, start + window - 1)
    start = max(1, end - window + 1)

    def link(label: str, number: int) -> dict:
        return {"label": label, "url": _page_url(filters, number), "current": False}

    out: list[dict] = []
    # The first page gets a link of its own only when the window does not
    # already show it -- otherwise there would be two "1"s side by side.
    if page > 1 and start > 1:
        out.append(link("首页", 1))
    if page > 1:
        out.append(link("上一页", page - 1))
    for number in range(start, end + 1):
        out.append(
            {
                "label": str(number),
                "url": _page_url(filters, number),
                "current": number == page,
            }
        )
    if page < pages:
        out.append(link("下一页", page + 1))
    if page < pages and end < pages:
        out.append(link("末页", pages))
    return out


def _catalogue_head(
    filters: dict,
    page: int,
    pages: int,
    shown: int,
    matched: int,
    total: int,
    walks_options: list[tuple[str, str]],
) -> tuple[str, str]:
    """The title and the description of one view of the catalogue.

    The catalogue is 28 pages long and every one of them used to carry the
    same title and the same description, so a tab list, a bookmark list or a
    link pasted into a chat could not tell them apart. The first page of the
    whole catalogue keeps the name the site has always had -- that is the
    page people bookmark -- and every other view says which slice of the
    catalogue it is.

    The canonical tag still points every view at `/`, because a filtered or a
    paged view is a view of one page rather than a second page of it. So
    this is for the reader, not for the crawler.
    """
    parts: list[str] = []
    if filters.get("klass"):
        klass = filters["klass"]
        label = CLASS_INFO.get(klass, {}).get("label", klass)
        parts.append(f"{klass} · {label}")
    if filters.get("servo"):
        servo = filters["servo"]
        parts.append("关节电机 " + SERVO_INFO.get(servo, {}).get("label", servo))
    if filters.get("q"):
        parts.append(f"搜「{filters['q']}」")
    if filters.get("behaviour"):
        parts.append(filters["behaviour"])
    if filters.get("walks"):
        for value, label in walks_options:
            if value == filters["walks"]:
                parts.append(label)
                break
    if filters.get("tagged"):
        parts.append("打了标签")
    if filters.get("ours"):
        parts.append("本站发布的")

    # Page one does not say "page one": a book does not put "page 1" on its
    # first page either, and the first page of the catalogue is the one people
    # bookmark.
    page_text = f"第 {page} 页（共 {pages} 页）" if page > 1 else ""
    where = " · ".join(part for part in (" · ".join(parts), page_text) if part)

    if not where:
        # The first page of the whole catalogue: the name the site has always
        # had, and the blurb that goes with it.
        return (
            "MicroDuck 策略库 —— 给小鸭换新动作",
            f"MicroDuck 策略库：{total} 条用强化学习训出来的小鸭策略，"
            "一次性的动作、走路的动作、原地循环的动作都有，按一行命令装到真机上。",
        )

    title = f"MicroDuck 策略库 · {where}"
    if parts:
        description = (
            f"MicroDuck 策略库 · {where}：筛选后 {matched} 条用强化学习训出来的"
            f"小鸭策略，本页 {shown} 条，按一行命令装到真机上。"
        )
    else:
        description = (
            f"MicroDuck 策略库 · {page_text}：本页 {shown} 条用强化学习训出来的"
            f"小鸭策略（目录共 {total} 条），按一行命令装到真机上。"
        )
    return title, description


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    context = _catalogue_context(request)
    return templates.TemplateResponse(
        request,
        "index.html",
        _base_context(
            request,
            nav="catalogue",
            prompts=prompts.prompt_cards(),
            training_items=training.runs(),
            **context,
        ),
    )


@app.get("/feed", response_class=HTMLResponse)
def feed(request: Request) -> HTMLResponse:
    """The next page of the catalogue, as a fragment of HTML.

    The feed on the front page asks for this when the reader scrolls to the
    bottom: the same catalogue, the same filters, the same cards -- only
    without the page around them. The cards come from the same template the
    page itself renders, so a card cannot look one way on the page and
    another way in the feed.

    Without JavaScript nobody ever asks for it: the pager in the page is the
    way through the catalogue, and it works on its own.
    """
    context = _catalogue_context(request)
    return templates.TemplateResponse(request, "_feed.html", _base_context(request, **context))


def _catalogue_context(request: Request) -> dict:
    """Everything the catalogue view needs, whoever is asking for it.

    The page and the feed are the same catalogue with the same filters -- only
    the feed is a fragment of it. Both read from here, so the two cannot drift
    apart: a filter that works on the page works in the feed too, and the
    count of what is on the shelf is the same number in both.
    """
    everything = catalog.load_catalogue()

    # Filters are ordinary query parameters so the catalogue works without JS.
    klass = (request.query_params.get("class") or "").strip().upper()
    behaviour = (request.query_params.get("behaviour") or "").strip()
    walks = (request.query_params.get("walks") or "").strip()
    servo = (request.query_params.get("servo") or "").strip().lower()
    if servo not in SERVOS:
        # A servo this site does not know is not a filter -- it is a typo or a
        # link from the future. Dropping it shows the whole catalogue, which is
        # honest; an empty page would not be.
        servo = ""
    tagged_only = request.query_params.get("tagged") == "1"
    ours_only = request.query_params.get("ours") == "1"
    # Which of our renders stayed upright. A policy that topples in the
    # simulation is not one anybody should spend a training run on, and the
    # catalogue is where that is noticed -- but it is only a fact for the
    # policies we have rendered, so the filter is about our renders and says
    # nothing about the rest.
    stood = (request.query_params.get("stood") or "").strip().lower()
    if stood not in ("yes", "no"):
        stood = ""
    # A catalogue of a thousand strangers' repos without a search box is a
    # catalogue you scroll. `q` is an ordinary query parameter, so the form
    # works with JavaScript switched off like everything else here.
    query = (request.query_params.get("q") or "").strip()
    # Whitespace separates terms, and every term has to match somewhere: "walk
    # youttiao" is a narrower search than either word alone, which is what
    # somebody typing two words expects. A single substring match would treat
    # the whole phrase as one string and quietly return nothing.
    terms = [term for term in query.casefold().split() if term]

    entries = everything
    if klass:
        entries = [e for e in entries if e.klass == klass]
    if servo:
        entries = [e for e in entries if e.servos == servo]
    if tagged_only:
        entries = [e for e in entries if e.tagged]
    if ours_only:
        entries = [e for e in entries if e.ours]
    if stood == "yes":
        entries = [e for e in entries if e.fell_over is False]
    elif stood == "no":
        entries = [e for e in entries if e.fell_over is True]
    if terms:
        entries = [
            e for e in entries if all(term in _search_text(e) for term in terms)
        ]

    # Both dropdowns read site-owned metadata (`app.cli set-meta`), so each one
    # is built from what the *other* filters leave -- before its own filter
    # narrows the list. Read off `entries` afterwards and choosing a value
    # leaves the select holding that value and nothing else, with no way to
    # switch without clearing the filter first. The template leaves a dropdown
    # out when it has nothing to offer, so a catalogue nobody has written
    # metadata for does not show two controls that filter nothing.
    behaviours = sorted({e.meta.get("behaviour") for e in entries if e.meta.get("behaviour")})
    walks_seen = {"yes": 0, "inplace": 0, "no": 0}
    for entry in entries:
        bucket = _walks_class(entry)
        if bucket:
            walks_seen[bucket] += 1
    walks_options = [
        (value, label)
        for value, label in (("yes", "会走动"), ("inplace", "原地不动"), ("no", "不走"))
        if walks_seen[value]
    ]

    if behaviour:
        entries = [e for e in entries if (e.meta.get("behaviour") or "") == behaviour]
    if walks:
        entries = [e for e in entries if _walks_class(e) == walks]

    filters = {
        "q": query,
        "klass": klass,
        "behaviour": behaviour,
        "walks": walks,
        "servo": servo,
        "tagged": tagged_only,
        "ours": ours_only,
        "stood": stood,
    }

    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)
    try:
        page = int(request.query_params.get("page") or 1)
    except ValueError:
        page = 1
    page = max(1, min(page, pages))
    start = (page - 1) * PAGE_SIZE
    visible = entries[start : start + PAGE_SIZE]

    # What this view of the catalogue calls itself. Every view used to carry
    # the same title, so a tab list could not tell two pages of the catalogue
    # apart.
    head_title, head_description = _catalogue_head(
        filters,
        page=page,
        pages=pages,
        shown=len(visible),
        matched=len(entries),
        total=len(everything),
        walks_options=walks_options,
    )

    # The number on a pill answers "how much is on the other side of this
    # click", so it has to be counted with every *other* filter applied. Read
    # off the whole catalogue instead, a search that matched three policies
    # still showed "全部 1305" and "A · 一次性技巧 38" beside them, which is a
    # number about a page the visitor is no longer looking at.
    def narrowed(skip: str) -> list[catalog.PolicyEntry]:
        out = everything
        if klass and skip != "klass":
            out = [e for e in out if e.klass == klass]
        if servo and skip != "servo":
            out = [e for e in out if e.servos == servo]
        if tagged_only:
            out = [e for e in out if e.tagged]
        if ours_only and skip != "ours":
            out = [e for e in out if e.ours]
        if terms:
            out = [e for e in out if all(term in _search_text(e) for term in terms)]
        if behaviour:
            out = [e for e in out if (e.meta.get("behaviour") or "") == behaviour]
        if walks:
            out = [e for e in out if _walks_class(e) == walks]
        if stood and skip != "stood":
            if stood == "yes":
                out = [e for e in out if e.fell_over is False]
            else:
                out = [e for e in out if e.fell_over is True]
        return out

    without_class = narrowed("klass")
    class_counts: dict[str, int] = {}
    for entry in without_class:
        class_counts[entry.klass] = class_counts.get(entry.klass, 0) + 1
    all_count = len(without_class)
    ours_count = sum(1 for entry in narrowed("ours") if entry.ours)

    # How many of our renders stayed upright, and how many toppled -- counted
    # with every other filter applied, like the other pills.
    stood_count = sum(1 for entry in narrowed("stood") if entry.fell_over is False)
    fell_count = sum(1 for entry in narrowed("stood") if entry.fell_over is True)

    # The servo counts, the same way: how many policies are on the other side
    # of that click, with every other filter applied.
    servo_counts: dict[str, int] = {}
    for entry in narrowed("servo"):
        servo_counts[entry.servos] = servo_counts.get(entry.servos, 0) + 1

    return {
        "policies": visible,
        "head_title": head_title,
        "head_description": head_description,
        "replay_slugs": replays.slugs_with_replay(),
        "behaviours": behaviours,
        "walks_options": walks_options,
        "filters": filters,
        "form_filters": _form_filters(filters),
        "clear_q_url": _filter_url(filters, q=""),
        "total_policies": len(everything),
        "matched_policies": len(entries),
        "shown_policies": len(visible),
        "class_counts": class_counts,
        "all_count": all_count,
        "ours_count": ours_count,
        "all_url": _filter_url(filters, klass=""),
        "class_urls": {key: _filter_url(filters, klass=key) for key in ("A", "B", "C", "S")},
        "servo_counts": servo_counts,
        "servo_urls": {key: _filter_url(filters, servo=key) for key in SERVOS},
        "all_servos_url": _filter_url(filters, servo=""),
        "tagged_url": _toggle_url(filters, "tagged"),
        "ours_url": _toggle_url(filters, "ours"),
        "stood_yes_url": _filter_url(filters, stood="" if filters.get("stood") == "yes" else "yes"),
        "stood_no_url": _filter_url(filters, stood="" if filters.get("stood") == "no" else "no"),
        "stood_count": stood_count,
        "fell_count": fell_count,
        "page": page,
        "pages": pages,
        "pager": _pager(page, pages, filters),
        "next_url": _feed_url(filters, page + 1) if page < pages else "",
    }


def _walks_class(entry: catalog.PolicyEntry) -> str:
    """Bucket a policy by whether it moves around.

    The answer is site metadata, written by a human who watched the rollout.
    Anything we do not know stays unknown rather than being guessed.
    """
    value = (entry.meta.get("walks") or "").strip().lower()
    if not value:
        return ""
    if value in ("会", "是", "yes", "true", "会走动"):
        return "yes"
    if value in ("原地", "原地不动", "原地转", "inplace"):
        return "inplace"
    if value in ("不会", "否", "no", "false", "不走"):
        return "no"
    return ""


@app.get("/p/{name}", response_class=HTMLResponse)
def policy_detail(request: Request, name: str) -> HTMLResponse:
    return _policy_page(request, name)


@app.get("/p/{owner}/{repo}", response_class=HTMLResponse)
def policy_detail_by_repo(request: Request, owner: str, repo: str) -> HTMLResponse:
    """The same page, addressed by repo id.

    A repo id is what `robotctl policy add <name> <repo>` takes, so it is the
    thing an agent has in hand -- and it stays correct after a rename, which a
    slug does not.
    """
    return _policy_page(request, f"{owner}/{repo}")


def _policy_page(request: Request, name: str) -> HTMLResponse:
    entry = _find_policy(name)
    if entry is None:
        # No nav item is the current page here: this page is a dead end, and
        # the nav highlighted "catalogue" would tell a reader -- and a screen
        # reader -- that they were on the catalogue. They are not; they are on
        # an address that does not exist.
        return templates.TemplateResponse(
            request,
            "notfound.html",
            _base_context(request, nav="", name=name, code=404, what="没有这个策略"),
            status_code=404,
        )
    period = _period_for(entry)
    plan = entry.plan(period_s=period)
    # The 3D replay recorded from the same rollout as the clip, when one exists.
    # A policy without one keeps its clip and gets no 3D section -- but one of
    # ours without one is a gap in the pipeline rather than a fact about the
    # policy, so the page says so instead of the section silently vanishing.
    replay = replays.for_policy(entry.slug) or renders.replay_for(entry.slug)
    # The owner's ducks, so the policy page can offer to install itself on one.
    ducks = []
    if owner_enabled() and owner_ok(request):
        stamp = time.time()
        ducks = [
            agent.describe_robot(robot, stamp)
            for robot in db.robots()
            if not robot.get("revoked")
        ]
    context = _base_context(
        request,
        nav="catalogue",
        policy=entry,
        plan=plan,
        period=period,
        period_text=plan.period_text,
        period_from_manifest=manifest_period(entry.manifest) is not None,
        problems=entry.problems,
        servo_problem=entry.servo_problem,
        class_mismatch=entry.class_mismatch,
        # The same policy trained against another servo. The reader has to
        # pick the version that matches the duck in front of them, so the
        # alternatives are named here rather than left to be discovered.
        variants=entry.variants,
        command_prose=entry.command_prose,
        phase_fit=phase_fit(entry.manifest),
        ducks=ducks,
        block=plan.block,
        replay=replay,
        replay_missing=entry.ours and replay is None,
        **_sim_context(entry),
    )
    return templates.TemplateResponse(request, "policy.html", context)


# --------------------------------------------------------------------------- the motion library
#
# The human motions the duck is being taught, and the votes on them. The
# library is bigger than the training budget, so the order it gets trained in
# is the visitors' call -- that is the whole point of the page.

VISITOR_COOKIE = "md_visitor"
VISITOR_SESSION_S = 365 * 86400


def _visitor_secret() -> str:
    """What the visitor cookie is signed with.

    The owner token when there is one; otherwise a constant. Signing here is
    not about privacy -- the id is random and is never tied to anything -- it
    is about not letting a bot mint a thousand ids by hand.
    """
    return OWNER_TOKEN or "microduck-motions"


def _visitor_signed(visitor: str, expires: int) -> str:
    payload = f"{visitor}|{expires}"
    signature = hmac.new(
        _visitor_secret().encode(), payload.encode(), hashlib.sha256
    ).hexdigest()
    return f"{payload}.{signature}"


def _visitor_ok(raw: str) -> str | None:
    """The visitor id in a valid cookie, or None."""
    payload, _, signature = raw.rpartition(".")
    if not payload or not signature:
        return None
    visitor, _, expires = payload.partition("|")
    expected = hmac.new(
        _visitor_secret().encode(), payload.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        if time.time() >= int(expires):
            return None
    except ValueError:
        return None
    return visitor or None


def _visitor(request: Request) -> tuple[str, bool]:
    """(visitor id, whether a cookie has to be set).

    A visitor without a cookie gets one: a random id, signed, valid for a
    year. It is not an account and it is not personal data -- it is a way to
    tell "the same person" from "somebody else" so one vote counts once.
    """
    raw = request.cookies.get(VISITOR_COOKIE) or ""
    visitor = _visitor_ok(raw)
    if visitor:
        return visitor, False
    visitor = secrets.token_hex(8)
    return visitor, True


def _motion_rows(request: Request) -> list[dict]:
    """The library, with the votes on it, sorted by the votes."""
    votes = db.motion_votes()
    visitor, _ = _visitor(request)
    rows = []
    for motion in motions.load():
        slug = motion.get("slug") or ""
        row = dict(motion)
        row["votes"] = votes.get(slug, 0)
        row["voted"] = db.motion_voted_by(slug, visitor) if slug else False
        row["poster_url"] = (
            f"/assets/motions/{motion['poster']}?v={motions._version(motion['poster'])}"
            if motion.get("poster")
            else ""
        )
        rows.append(row)
    rows.sort(key=lambda r: (-r["votes"], r.get("name") or "", r.get("slug") or ""))
    return rows


@app.get("/motions", response_class=HTMLResponse)
def motion_library(request: Request) -> HTMLResponse:
    rows = _motion_rows(request)
    context = _base_context(
        request,
        nav="motions",
        motions=rows,
        total_votes=sum(r["votes"] for r in rows),
    )
    return templates.TemplateResponse(request, "motions.html", context)


@app.get("/motions/{slug}", response_class=HTMLResponse)
def motion_detail(request: Request, slug: str) -> HTMLResponse:
    motion = motions.get(slug)
    if motion is None:
        return templates.TemplateResponse(
            request,
            "notfound.html",
            _base_context(request, nav="", name=slug, code=404, what="没有这个动作"),
            status_code=404,
        )
    rows = _motion_rows(request)
    row = next((r for r in rows if r.get("slug") == slug), dict(motion))
    task_id = f"Mjlab-Expressive-{slug}-MicroDuck"
    task = tasks.by_task_id().get(task_id)
    context = _base_context(
        request,
        nav="motions",
        motion=row,
        replay=motions.replay_config(slug),
        # Where this motion's training task is, so the reader can see whether
        # it has been trained yet or is still waiting for a machine.
        task_id=task_id,
        task_status=task.status if task else None,
    )
    return templates.TemplateResponse(request, "motion.html", context)


@app.post("/api/motions/{slug}/vote")
async def motion_vote(request: Request, slug: str) -> Response:
    """Count a vote for one motion."""
    motion = motions.get(slug)
    if motion is None:
        return JSONResponse({"error": "没有这个动作"}, status_code=404)
    visitor, needs_cookie = _visitor(request)
    count, counted = db.vote_motion(slug, visitor)
    response = JSONResponse({"slug": slug, "votes": count, "counted": counted})
    if needs_cookie:
        response.set_cookie(
            VISITOR_COOKIE,
            _visitor_signed(visitor, int(time.time()) + VISITOR_SESSION_S),
            max_age=VISITOR_SESSION_S,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
    return response


@app.get("/api/motions", response_class=JSONResponse)
def motion_library_api(request: Request) -> JSONResponse:
    """The library, with its votes, for an agent."""
    rows = _motion_rows(request)
    return JSONResponse(
        {
            "motions": [
                {
                    "slug": r.get("slug"),
                    "name": r.get("name"),
                    "blurb": r.get("blurb"),
                    "source": r.get("source"),
                    "duration_s": r.get("duration_s"),
                    "votes": r.get("votes"),
                    "url": f"{SITE_ORIGIN}/motions/{r.get('slug')}",
                }
                for r in rows
            ],
            "total_votes": sum(r["votes"] for r in rows),
        }
    )


@app.get("/tasks", response_class=HTMLResponse)
def task_board(request: Request) -> HTMLResponse:
    board = tasks.board()
    # A task WE published links straight to its policy page. Somebody else's policy
    # trained on the same task is worth showing too, but it is not ours to call
    # "已上架": the board is the trail from "queued" to "on our shelf".
    links = {t.task_id: tasks.published_for(t.task_id) for column in board.values() for t in column}
    community = {
        t.task_id: tasks.community_for(t.task_id) for column in board.values() for t in column
    }
    # The phase period is the one number on this site that must not be rounded
    # -- it goes into the robot's config verbatim. The board's own copy comes
    # out of TASKS.json, which rounds it to three decimals, so once the policy
    # is published the manifest's number is the one to show.
    task_ids = {t.task_id for column in board.values() for t in column}
    periods = tasks.exact_periods(task_ids)
    return templates.TemplateResponse(
        request,
        "tasks.html",
        _base_context(
            request,
            nav="tasks",
            board=board,
            links=links,
            community=community,
            periods=periods,
            statuses=list(db.TASK_STATUSES),
        ),
    )


def _training_chart(run: dict, archived: bool = False) -> str:
    """The chart of one run: its own two sides, and the published one for scale.

    The published curve is drawn underneath as the reference, because "is the
    weak side catching up" only means something against the version that is
    already on the shelf.
    """
    def points(rows: list, key: str) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            try:
                iteration = float(row.get("iteration"))
                value = float(row.get(key))
            except (TypeError, ValueError):
                continue
            out.append((iteration, value))
        return sorted(out)

    series: list[dict] = []
    trajectory = run.get("trajectory") or []
    best = points(trajectory, "best_mm")
    weak = points(trajectory, "weak_mm")
    who = "训完" if archived else "训练中"
    if best:
        series.append({"label": f"{who} · 好的一侧", "color": "var(--pink)", "points": best})
    if weak:
        series.append({"label": f"{who} · 弱的一侧", "color": "var(--cyan)", "points": weak})
    published = run.get("published") or {}
    reference = points(published.get("trajectory") or [], "weak_mm")
    if reference:
        series.append({
            "label": f"{published.get('label') or '已上架的同一策略'} · 弱的一侧",
            "color": "var(--muted)", "dash": True, "points": reference,
        })
    if not series:
        return ""
    try:
        total = int(run.get("total_iters") or 0)
    except (TypeError, ValueError):
        total = 0
    aria = ("训完的这一轮，弱侧离地高度随迭代的变化" if archived
            else "训练中策略的弱侧离地高度随迭代的变化")
    return training.chart_svg(series, total, aria=aria)


@app.get("/training", response_class=HTMLResponse)
def training_panel(request: Request) -> HTMLResponse:
    """The runs that are going on right now, with their latest measurement.

    And the runs that have already finished: they are kept, because a training
    run that is only interesting while it runs is a run nobody can look back
    at.
    """
    items = []
    for run in training.runs():
        item = dict(run)
        item["chart"] = _training_chart(run)
        items.append(item)
    history = []
    for run in training.archived_runs():
        item = dict(run)
        item["chart"] = _training_chart(item, archived=True)
        if item.get("clip"):
            item["clip_url"] = f"/training/archive/{item['archived_id']}/clip.mp4"
        history.append(item)
    return templates.TemplateResponse(
        request,
        "training.html",
        _base_context(
            request,
            nav="training",
            items=items,
            history=history,
            status_error=training.status_error(),
            stale=training.status_is_stale(),
            outdated=training.status_outdated(),
            outdated_hours=round(training.status_outdated_for_s() / 3600.0),
            last_write=training.last_write(),
            repo=training.REPO,
        ),
    )


@app.get("/training/preview/{name}.mp4")
def training_preview(name: str) -> Response:
    """One training preview clip, through us rather than straight from the Hub.

    The route takes the name without the suffix, so the suffix is put back
    here: the status file names the file WITH it, and the two have to be the
    same string or the clip is not one the status file knows.
    """
    return training.preview_response(f"{name}.mp4")


@app.get("/training/archive/{row_id}/clip.mp4")
def training_archive_clip(row_id: int) -> Response:
    """One archived clip, from our own copy of it.

    The training box deletes a run's clips from the Hub as the next run
    pushes its own, so this copy is the only one left.
    """
    return training.archive_clip_response(row_id)


@app.get("/install", response_class=HTMLResponse)
def install_guide(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "install.html",
        _base_context(request, nav="install"),
    )

@app.get("/i.sh", response_class=PlainTextResponse)
def installer_script() -> str:
    """The one-line installer.

    Served from the site so the URL in the docs is always the current one, and
    so it can ask the site which class a policy is -- which is the whole reason
    the install steps differ.
    """
    return (BASE_DIR / "app" / "static" / "i.sh").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the prompts
#
# Two prompts, served as plain markdown at stable URLs. An agent fetches one of
# these instead of scraping the homepage, and a person pastes one into their
# own agent. The canonical text lives in app/prompts.py; these routes are the
# addressable form of it.


@app.api_route("/hf/{owner}/{repo}/resolve/main/{path:path}", methods=["GET", "HEAD"])
def hub_preview(owner: str, repo: str, path: str) -> Response:
    """A preview clip, through this site rather than straight from the Hub.

    The visitor's browser asking the Hub for a clip is a request that never
    touches this server -- so nothing here can help a visitor whose route to
    the Hub is slow. Fetching the clip here and serving it back puts the slow
    leg on our side of the world.

    It is not an open proxy: one file per policy (the preview the catalogue
    names) and only for a repo the catalogue lists. See app/hub.py.
    """
    return hub.preview_response(f"{owner}/{repo}", path)


@app.get("/prompts/{key}.md", response_class=PlainTextResponse)
def prompt_markdown(key: str) -> Response:
    """One prompt, as markdown."""
    text = prompts.prompt_text(key)
    if text is None:
        return Response("no such prompt\n", status_code=404, media_type="text/plain")
    return Response(
        text,
        media_type="text/markdown; charset=utf-8",
        headers={
            # The text changes only when the app is redeployed, and the deploy
            # replaces it in place -- so the URL can be cached hard.
            "Cache-Control": "public, max-age=300",
        },
    )


@app.get("/api/prompts")
def api_prompts() -> dict:
    """The prompts, as JSON, for an agent that would rather not fetch markdown."""
    return {
        "site": SITE_ORIGIN,
        "prompts": [
            {
                "key": card["key"],
                "title": card["title"],
                "who": card["who"],
                "blurb": card["blurb"],
                "url": f"{SITE_ORIGIN}{card['path']}",
                "text": card["body"],
            }
            for card in prompts.prompt_cards()
        ],
    }


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt() -> str:
    """A map of the site, for an agent that has landed on it and wants to know
    what is here and where to fetch it.

    The convention is young, but it costs nothing to publish and it is the
    difference between an agent reading the site and an agent guessing at it.
    """
    status = catalog.catalogue_status()
    task_counts = tasks.counts()
    entries = catalog.load_catalogue()
    # How many policies have a name that is not safe to paste into a URL.
    # Counted, not written down: the catalogue grows every day, and a number
    # that says "55" in a map nobody re-reads is a number that lies.
    safe_chars = set(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
    )
    unsafe_names = sum(
        1 for entry in entries if not entry.name or set(entry.name) - safe_chars
    )
    # How many policies share their name with somebody else's. Names are not
    # addresses -- some of them belong to two or more repositories -- so the map
    # has to say so, and has to say how many, counted now rather than written
    # down once.
    seen_names: set[str] = set()
    shared_names: set[str] = set()
    for entry in entries:
        if entry.name in seen_names:
            shared_names.add(entry.name)
        else:
            seen_names.add(entry.name)
    duplicate_names = len(shared_names)
    duplicate_policies = sum(1 for entry in entries if entry.name in shared_names)
    lines = [
        "# MicroDuck 策略库",
        "",
        "> 给 MicroDuck 小鸭（25 cm 双足机器人）装技能、训新策略的目录站。"
        "策略是 ONNX 神经网络，装在真机上，50 Hz 控制。",
        "",
        "## 给 agent 的入口",
        "",
        f"- [装一个策略的 prompt]({SITE_ORIGIN}/prompts/install.md): "
        "给鸭子主人的说明书，写清了四类策略怎么装、三条不能碰的硬规则。",
        f"- [训一条策略的 prompt]({SITE_ORIGIN}/prompts/train.md): "
        "给训练的人的说明书，从挑任务到发布上架。",
        f"- [一起开发这个站的 prompt]({SITE_ORIGIN}/prompts/dev.md): "
        "给一起做这个站的人的说明书：仓库在哪、代码怎么跑、哪些线不能碰、怎么提 PR。",
        f"- [策略目录（JSON）]({SITE_ORIGIN}/api/catalogue): "
        f"现在目录里有 {status['count']} 条策略。"
        "分页用 `limit` 和 `offset`；`limit=0`（或不传）表示不限，整份都给你"
        "—— 那是整个目录的 JSON，一次全拉够把你自己的上下文吃光。"
        "知道自己要哪几条就给 `limit=`，或者先用 `q=` 筛一下，别默认全量拉。"
        "筛选和目录页一样：`q=` 搜名字、slug、说明和训练任务，`class=A|B|C|S` 按安装类别，"
        "`ours=1` 只看本站已发布，`tagged=1` 只看打了标签的，"
        "`servo=xl330|hd1910` 按策略是按哪种关节电机训的筛。",
        # The map has to say how to address one policy, not just where the
        # catalogue is. A name is not an address: several names in this
        # catalogue belong to more than one repository, and following a name
        # lands on whichever one claimed it first -- somebody else's duck.
        f"- [策略页]({SITE_ORIGIN}/p/<slug>): 一条策略的页面（给人看的）。"
        f"slug 全站唯一：目录里有 {duplicate_names} 组策略重名（{duplicate_policies} 条），"
        "用名字找会落到别人家的仓库，用 slug 不会。",
        # Every line that names the origin needs the f prefix. A plain string
        # here ships the literal {SITE_ORIGIN} to the agent, and the agent
        # then goes looking for a URL that does not exist.
        f"- [安装计划（JSON）]({SITE_ORIGIN}/api/policy/install.json?policy=<策略名>): "
        "一条策略怎么装：argv 数组、前置条件、成功标志、失败长什么样。"
        f"策略名用查询参数传（`policy=`），别把名字拼进路径：目录里有 {unsafe_names} 条策略的名字带空格或括号，"
        "直接拼进 URL 会被 curl 拒绝（URL rejected: Malformed input to a URL function）。"
        "答案里的 `manifest_problems` 非空 = 这份策略清单真机读不出来，**先别装**（见下面「契约」）。",
        # The map says a name is not an address -- and then hands out two URLs
        # that take a name. An agent that follows the map lands on whichever
        # repository claimed that name first. The slug form is the same plan
        # under an address that cannot be ambiguous, and a slug has no space
        # in it, so it goes in the path perfectly well. The install prompt
        # already says so; the map did not.
        f"- [安装计划（按 slug）]({SITE_ORIGIN}/api/policy/<slug>/install.json): "
        "同一条计划的另一种寻址方式，`<slug>` 取目录 JSON 里的 `slug` 字段；"
        f"命令块也有 slug 形式（{SITE_ORIGIN}/api/policy/<slug>）。"
        f"**名字不唯一时用它** —— 上面两个按名字查的会落到别人家的仓库，"
        f"slug 全站唯一（目录里有 {duplicate_names} 组重名、{duplicate_policies} 条）。",
        f"- [安装计划（命令块）]({SITE_ORIGIN}/api/policy?policy=<策略名>): "
        "同一条策略的另一种形状：一段能直接粘到终端的命令，加上这条策略自己的 slug。"
        "命令块里也带 `manifest_problems`：非空就是真机读不出来，别直接粘到终端跑。",
        f"- [训练任务板（JSON）]({SITE_ORIGIN}/api/tasks): "
        f"{task_counts['total']} 个训练任务，每个带一条能直接跑的命令。",
        # The servo is the one thing an agent cannot infer from a policy name.
        # The duck's body is the same for both, but the plant is not, and the
        # weights of one are not the weights of the other -- so an agent that
        # picks a policy for a robot has to check which servo it is.
        "- 关节电机：同一只鸭子可以装两套关节电机（出厂的 XL330，或者飞特 HD-1910 M6）。"
        "策略是按其中一种训的，目录 JSON 里每条都有 `servos` 字段，"
        f"同一动作的另一个版本在 `variants` 里。目录页和目录 JSON 都可以按 "
        "`servo=xl330` 或 `servo=hd1910` 筛。",
        "",
        "## 给人的页面",
        "",
        f"- [策略目录]({SITE_ORIGIN}/): 全部策略，可按类别筛。",
        f"- [训练任务板]({SITE_ORIGIN}/tasks): 训什么、训到哪一步了。",
        f"- [怎么装]({SITE_ORIGIN}/install): 给人读的安装步骤。",
        "",
        "## 契约（写给机器的）",
        "",
        "- 观测固定 61 维（48 本体感知 + 13 指令），动作固定 14 维，控制 50 Hz。",
        "- 策略仓库里必须有 `policy.onnx` 和 `manifest.json`；这份策略清单（manifest）是契约。",
        # A manifest the robot reads as blank is not a broken policy -- it is a
        # policy that runs with every field of it silently gone. The map is
        # where an agent looks before it installs, so the map has to say this.
        # The install prompt says it; the map did not.
        "- 装之前先看安装计划里的 `manifest_problems`（目录 JSON 里同一个列表叫 `problems`）："
        "非空说明这份清单真机读不出来 —— 真机会把**整个**清单读成空的，"
        "策略照跑，但每个字段都悄悄没了。**这时候先别装**，把那几个问题跟用户说清楚。",
        "- `class_mismatch` 是 true，说明清单自己前后不一致 —— 这时候听 `class`，"
        "并且跟用户说一声。",
        "- 四类装法：A 一次性的动作（`policy add`）、B 走路的动作（`policy load <slot>`）、"
        "C 原地循环的动作（先 `policy load ground_pick` 再设动作周期）、"
        "S 坐下和站起（`policy load sitstand`）。",
        "- `policy add` 拒收 phase 和 posture_flag 驱动的策略。",
        "- 动作周期只能取清单里 `command.period_s` 那个数，"
        "真机对它没有任何校验，写错就会踉跄或者摔倒。",
        "",
        f"生成于 {SITE_ORIGIN}",
        "",
    ]
    return "\n".join(lines)


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt() -> str:
    """Crawl rules.

    The whole site is public and meant to be read -- by people and by agents.
    Only the owner's pages are closed, and they are closed by token anyway.
    """
    return "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "Disallow: /owner/",
            "",
            f"# {SITE_ORIGIN}/llms.txt says what is here",
            "",
            # The catalogue has well over a thousand pages and no links between
            # them that a crawler could walk, so without this the only way in
            # is the one the search engine already found.
            f"Sitemap: {SITE_ORIGIN}/sitemap.xml",
            "",
        ]
    )


@app.get("/sitemap.xml")
def sitemap() -> Response:
    """Every page on the site, for a crawler to walk.

    The catalogue is a thousand pages with no links between them: each policy
    page is reachable only by guessing its slug. A crawler that starts at the
    homepage finds the first page of the list and stops -- so without this
    file most of the catalogue is invisible to it.

    Every policy appears once, under its slug. `/p/<owner>/<repo>` addresses
    the same page, and the policy page's canonical points at the slug form, so
    the two are not competing for the same address.
    """
    urls = [
        ("/", "daily", "1.0"),
        ("/motions", "daily", "0.9"),
        ("/tasks", "daily", "0.5"),
        ("/install", "monthly", "0.5"),
    ]
    for entry in catalog.load_catalogue():
        urls.append((f"/p/{entry.slug}", "weekly", "0.8"))
    for motion in motions.load():
        slug = motion.get("slug")
        if slug:
            urls.append((f"/motions/{slug}", "weekly", "0.6"))

    body = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for path, changefreq, priority in urls:
        body.append("  <url>")
        body.append(f"    <loc>{SITE_ORIGIN}{path}</loc>")
        body.append(f"    <changefreq>{changefreq}</changefreq>")
        body.append(f"    <priority>{priority}</priority>")
        body.append("  </url>")
    body.append("</urlset>")
    return Response(
        "\n".join(body) + "\n",
        media_type="application/xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


# --------------------------------------------------------------------------- api


@app.get("/api/policy/install.json")
def api_policy_install_by_query(policy: str = "") -> Response:
    """The install plan, addressed by a query parameter.

    The path form of this endpoint (`/api/policy/<name>/install.json`) does
    work -- as long as the client percent-encodes the name. Half the tools
    that read this site do not: a name with a space ("Amour Impossible") or a
    bracket ("Kick (right foot)") is not a path segment, and curl refuses the
    URL outright:

        curl: (3) URL rejected: Malformed input to a URL function

    A query parameter is the form that survives that, because whoever sends it
    does the encoding -- `curl --get --data-urlencode`, `requests(params=...)`
    -- and the name never has to be pasted raw into a URL. This is the shape
    the map for agents points at, because the map is read by things that will
    paste the name in.

    Declared before `/api/policy/{name}`, because both are two segments long:
    otherwise `install.json` is read as a policy's name and the agent gets
    "没有这个策略：install.json" instead of an answer.
    """
    if not policy:
        return JSONResponse(
            {
                "error": "这个接口要一个 policy 查询参数："
                "/api/policy/install.json?policy=<策略名>",
            },
            status_code=404,
        )
    return api_policy_install(policy)


@app.get("/api/policy/{name}")
def api_policy(name: str) -> Response:
    """The install plan for one policy. This is what i.sh calls."""
    entry = _find_policy(name)
    if entry is None:
        return _no_such_policy(name)
    period = _period_for(entry)
    plan = entry.plan(period_s=period)
    payload = as_dict(plan)
    payload["site"] = SITE_ORIGIN
    payload["block"] = plan.block
    # The slug is the policy's address. The name is not: the catalogue has
    # names with spaces in them, and a link built from the name is not a link.
    payload["slug"] = entry.slug
    # What the daemon would make of this manifest. Empty means it survives.
    # Non-empty means the robot reads the whole file as blank -- the policy
    # runs, but every field of it is silently gone. The install plan says so
    # (install.json carries the same list); this shape has to say it too,
    # because this is what i.sh reads, and what an agent gets when it only
    # wants the commands.
    payload["manifest_problems"] = entry.problems
    # The manifest disagrees with itself about the install class. The class is
    # still the site's call -- but the reader has to be told about it.
    payload["class_mismatch"] = entry.class_mismatch
    # And the name is not unique either. Say who else goes by it.
    # This stays the last key: the installer reads the answer by taking the
    # tail from `same_name` on, and the shape of that tail is a promise.
    payload["same_name"] = _same_name_policies(entry)
    return payload




@app.get("/api/policy")
def api_policy_by_query(policy: str = "") -> Response:
    """The same plan, addressed by a query parameter.

    A policy's *name* is not always a safe path segment. The catalogue has
    names with spaces ("Amour Impossible"), with parentheses ("Kick (right
    foot)") and in Chinese -- and curl refuses a URL that contains any of
    those outright:

        curl: (3) URL rejected: Malformed input to a URL function

    So `i.sh -- "Amour Impossible"` could never reach the catalogue: the
    request died before it left the machine. A query parameter can be
    encoded by whoever sends it -- `curl --get --data-urlencode` does it for
    free -- so this is the form a script should use when it has a name
    rather than a slug.

    The answer is the same as the path form's: the slug wins, the name is the
    fallback, and a name nobody claims is a 404.
    """
    if not policy:
        return _no_such_policy(policy)
    return api_policy(policy)


@app.get("/api/policy/{name}/install.json")
def api_policy_install(name: str) -> Response:
    """The install plan as JSON, for an agent that will execute it.

    Deliberately shaped for a machine rather than for a page: the commands are
    argv arrays, every step carries its preconditions, its success check and
    what failure looks like, and the safety line is inside the plan rather than
    in the prose around it.

    Declared before the repo-id route below, because both are two segments
    long: `/api/policy/<slug>/install.json` has to be tried before
    `/api/policy/<owner>/<repo>`, or the slug gets read as an owner and
    `install.json` as a repo name.
    """
    entry = _find_policy(name)
    if entry is None:
        return _no_such_policy(name)
    period = _period_for(entry)
    plan = entry.plan(period_s=period)
    data = as_dict(plan)
    return {
        "policy": {
            "name": plan.name,
            "repo": plan.repo,
            # The install class: A / B / C / S. The catalogue and the command
            # block both call this `class`, and so does the prompt an agent
            # reads -- so it has to be here under that name. `install_class` is
            # the older name for the same answer; it stays so that nothing
            # breaks, but `class` is the one to read.
            "class": plan.klass,
            "install_class": plan.klass,
            "install_class_label": plan.label,
            "slot": plan.slot,
            "duration_s": plan.duration_s,
            "period_s": plan.period_s,
            # The exact string to write into the robot's config. Do not
            # reconstruct it from `period_s` -- that is how a period gets
            # rounded and the policy ends up running at the wrong phase rate.
            "period_text": plan.period_text,
            # The period the policy was TRAINED at, when the manifest says
            # it. The installer compares it against `period_text`: a policy
            # driven at a rate nobody trained it for still looks like
            # walking, and the daemon checks nothing.
            "trained_period_s": plan.trained_period_s,
            "end_phase": plan.end_phase,
            "trigger": plan.trigger,
            "bind": plan.bind,
            "slug": entry.slug,
            # The servo this policy was trained against, and the same policy
            # trained against the others. An agent installing this on a robot
            # has to check which servo that robot has -- the install succeeds
            # either way, and the robot simply behaves differently.
            "servos": entry.servos,
            "variants": [
                {"repo": v.repo_id, "slug": v.slug, "servos": v.servos}
                for v in entry.variants
            ],
        },
        "steps": data["steps"],
        "verify": [
            {
                "cmd": ["sudo", "robotctl", "configure", "--list", "--json"],
                "expect": "policy.ground_pick_period",
                # The exact digits. An agent that re-derives this from a float
                # will round it, and a rounded period is a policy running at
                # the wrong phase rate.
                "expect_value": plan.period_text if plan.klass == "C" else None,
            },
            {"cmd": ["robotctl", "health"], "expect": "not degraded"},
        ],
        "warnings": data["warnings"],
        # What the daemon would make of this manifest. Non-empty means the
        # robot would read the whole thing as empty, so an agent should say so
        # rather than install it silently.
        "manifest_problems": entry.problems,
        "class_mismatch": entry.class_mismatch,
        # Who else goes by this name. The agent that fetched this plan by name
        # cannot tell that the name was ambiguous -- unless the plan says so.
        "same_name": _same_name_policies(entry),
        "safety": SAFETY_NOTE,
        "notes": data["notes"],
        "block": plan.block,
        "site": SITE_ORIGIN,
    }


@app.get("/api/policy/{owner}/{repo}/install.json")
def api_policy_install_by_repo(owner: str, repo: str) -> Response:
    """The same plan, addressed by repo id."""
    return api_policy_install(f"{owner}/{repo}")


@app.get("/api/policy/{owner}/{repo}")
def api_policy_by_repo(owner: str, repo: str) -> Response:
    """The same plan, addressed by repo id.

    A repo id is what `robotctl policy add <name> <repo>` takes, so it is the
    thing an agent has in hand -- and it keeps working after a rename, which a
    slug does not.

    Declared last of the four, because it is the loosest: two segments where
    either can be anything.
    """
    return api_policy(f"{owner}/{repo}")


@app.get("/api/catalogue")
def api_catalogue(request: Request) -> dict:
    """Every policy, as JSON.

    `limit` and `offset` page it; without them the whole catalogue comes back,
    which is what a small agent wants. Each entry carries the two URLs an
    agent needs next: the page, and the install plan.

    The filters the catalogue page has work here too: `q` searches names,
    slugs, descriptions and training tasks, `class` picks an install class,
    `ours=1` keeps only what this site published, `tagged=1` keeps only what
    somebody tagged. Without them an agent that wants one policy has to pull
    the whole catalogue -- every policy in one JSON -- and sift it there.
    """
    entries = catalog.load_catalogue()
    catalogue_total = len(entries)

    # The same filters the page applies, in the same order. `_search_text` is
    # the page's own matcher, so "backroll" finds the same policies here as
    # it does there -- the two must not drift apart.
    query = (request.query_params.get("q") or "").strip()
    terms = [term for term in query.casefold().split() if term]
    klass = (request.query_params.get("class") or "").strip().upper()
    ours_only = request.query_params.get("ours") == "1"
    tagged_only = request.query_params.get("tagged") == "1"
    servo = (request.query_params.get("servo") or "").strip().lower()
    if servo not in SERVOS:
        servo = ""
    stood = (request.query_params.get("stood") or "").strip().lower()
    if stood not in ("yes", "no"):
        stood = ""

    if terms:
        entries = [
            e for e in entries if all(term in _search_text(e) for term in terms)
        ]
    if klass:
        entries = [e for e in entries if e.klass == klass]
    if servo:
        entries = [e for e in entries if e.servos == servo]
    if ours_only:
        entries = [e for e in entries if e.ours]
    if tagged_only:
        entries = [e for e in entries if e.tagged]
    if stood == "yes":
        entries = [e for e in entries if e.fell_over is False]
    elif stood == "no":
        entries = [e for e in entries if e.fell_over is True]

    # After a filter, `total` is how many entries the filter selected -- that
    # is the number paging has to be compared against. If it stayed the size
    # of the whole catalogue, `has_more` would say "there is more" long after
    # the matches ran out, and an agent paging by `q` would loop forever
    # asking for the next slice. The unfiltered size is still there, under its
    # own name.
    total = len(entries)

    limit = _int_param(request.query_params.get("limit"), default=0, minimum=0)
    offset = _int_param(request.query_params.get("offset"), default=0, minimum=0)
    if limit:
        entries = entries[offset : offset + limit]
    elif offset:
        entries = entries[offset:]

    count = len(entries)
    return {
        "count": count,
        "total": total,
        "catalogue_total": catalogue_total,
        "offset": offset,
        "limit": limit,
        # Which filters were applied, so a caller can tell "the catalogue is
        # empty" from "my filter matched nothing".
        "filters": {
            "q": query,
            "class": klass,
            "ours": ours_only,
            "tagged": tagged_only,
            "servo": servo,
        },
        # What those two numbers mean, written down. `limit=0` is not "zero
        # policies" -- it is "no limit": the whole catalogue comes back. An
        # agent that reads `limit: 0` as an empty page stops right there and
        # has seen nothing, and there is no way to tell that from a catalogue
        # that really is empty.
        "has_more": offset + count < total,
        "pagination_note": (
            "limit=0 或不传 limit 表示不限（剩下的全给）；"
            "limit 不是数字或小于 0 时同样按不限处理；没有硬上限，目录一共 total 条。"
        ),
        "filter_note": (
            "q 搜名字、slug、说明和训练任务（空格分词，每个词都要命中）；"
            "class=A|B|C|S 按安装类别筛；ours=1 只看本站已发布；tagged=1 只看打了标签的；"
            "servo=xl330|hd1910 按策略是按哪种关节电机训的筛；"
            "stood=yes|no 只看我们自己渲染过、站稳的或者摔倒的。"
            "total 是筛选后剩下的条数，catalogue_total 是目录一共多少条。"
        ),
        "site": SITE_ORIGIN,
        "policies": [
            {
                "repo": e.repo_id,
                "name": e.name,
                "slug": e.slug,
                "url": f"{SITE_ORIGIN}/p/{e.slug}",
                "install_json": f"{SITE_ORIGIN}/api/policy/{e.slug}/install.json",
                "class": e.klass,
                "description": e.description,
                "duration_s": e.manifest.get("duration_s"),
                "slot": e.plan().slot,
                "tagged": e.tagged,
                "owner": e.owner,
                # `ours` is the site's own answer to "did we publish this", not
                # something a caller should have to infer from the owner name.
                "ours": e.ours,
                "preview_url": e.preview_url,
                # What we rendered ourselves, when we have it: a poster frame
                # and whether the duck stayed upright. An agent picking a
                # policy has the same question a person has.
                "thumb_url": e.thumb_url,
                "fell_over": e.fell_over,
                "task_id": e.task_id,
                # Which servo the weights were trained against. The duck's body
                # is the same for all of them, but the plant is not, and an
                # agent picking a policy for a robot has to know which one it
                # is picking.
                "servos": e.servos,
                # The same policy trained against another servo, if there is one.
                "variants": [
                    {"repo": v.repo_id, "slug": v.slug, "servos": v.servos}
                    for v in e.variants
                ],
                "licence": e.licence,
                "problems": e.problems,
            }
            for e in entries
        ],
    }


def _int_param(raw: str | None, default: int, minimum: int = 0) -> int:
    try:
        value = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


@app.get("/api/tasks")
def api_tasks() -> dict:
    return {
        "counts": tasks.counts(),
        "tasks": [
            {
                "task_id": t.task_id,
                "class": t.klass,
                "behaviour": t.behaviour,
                "status": t.status,
                "command": t.train_command,
                "est_hours": t.est_hours,
            }
            for t in tasks.all_tasks()
        ],
    }


@app.get("/healthz")
def healthz() -> dict:
    ducks = db.robots()
    return {
        "ok": True,
        "catalogue": catalog.catalogue_status(),
        "simulator": {"enabled": sim.enabled()},
        "agent": {
            "enabled": bool(OWNER_TOKEN),
            # Every duck that was ever minted, and how many of them can
            # still be used. A revoked token is dead -- counting it as a
            # duck would be a lie, and this is the number someone reads
            # when they wonder whether anything is connected.
            "robots": len(ducks),
            "robots_active": sum(1 for d in ducks if not d.get("revoked")),
        },
    }


# --------------------------------------------------------------------------- the robot agent
#
# The agent runs on the robot and dials out to us. Four endpoints, all POST,
# all JSON, all under /api/agent/v1. The wire format is specified in
# microduck-agent/docs/protocol.md; app/agent.py holds the rules.

API = "/api/agent/v1"


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        raise agent.ProtocolError("bad_token", "缺 Authorization: Bearer <token>。", 401)
    return header[7:].strip()


def _robot_for(request: Request, body_agent_id: str | None = None) -> dict:
    """The robot behind this request, or a refusal.

    The token is what authorises; the agent_id in the body is only a
    convenience, and it has to match the robot the token belongs to.
    """
    token = _bearer(request)
    robot = db.robot_by_token_hash(agent.token_hash(token))
    if robot is None or not agent.token_matches(token, robot["token_hash"]):
        raise agent.ProtocolError("bad_token", "这个 token 不管用。", 401)
    if robot.get("revoked"):
        raise agent.ProtocolError("bad_token", "这个 token 已经被吊销了。", 410)
    if body_agent_id and robot.get("agent_id") and body_agent_id != robot["agent_id"]:
        raise agent.ProtocolError("bad_token", "agent_id 跟这个 token 对不上。", 401)
    return robot


@app.post(f"{API}/register")
async def agent_register(request: Request) -> dict:
    """The agent's first call: proves the token works, tells us what it is."""
    try:
        body = await request.json()
    except Exception:
        raise agent.ProtocolError("bad_request", "body 不是 JSON。")
    if not isinstance(body, dict):
        raise agent.ProtocolError("bad_request", "body 必须是一个对象。")

    token = body.get("token")
    if not isinstance(token, str) or not token.strip():
        raise agent.ProtocolError("bad_token", "缺 token。", 401)

    robot = db.robot_by_token_hash(agent.token_hash(token))
    if robot is None or not agent.token_matches(token, robot["token_hash"]):
        raise agent.ProtocolError("bad_token", "这个 token 不管用。", 401)
    if robot.get("revoked"):
        raise agent.ProtocolError("bad_token", "这个 token 已经被吊销了。", 410)

    info = body.get("agent") or {}
    if not isinstance(info, dict):
        raise agent.ProtocolError("bad_request", "agent 必须是一个对象。")

    robot_id = info.get("robot_id")
    if not isinstance(robot_id, str) or not robot_id.strip():
        raise agent.ProtocolError("bad_request", "agent.robot_id 不能空。")
    robot_id = robot_id.strip()

    agent_id = robot.get("agent_id") or agent.new_agent_id()
    name = info.get("robot_name")
    if not isinstance(name, str):
        name = robot.get("name")

    db.robot_put(
        robot_id,
        robot["token_hash"],
        name=name,
        agent_id=agent_id,
        note=info.get("board") if isinstance(info.get("board"), str) else robot.get("note"),
    )
    db.robot_touch(robot_id, last_seen=time.time(), agent_id=agent_id)
    return agent.register_response(agent_id)


@app.post(f"{API}/poll")
async def agent_poll(request: Request) -> dict:
    """The long-poll: the agent asks for work, we answer with zero or more."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    robot = _robot_for(request, body.get("agent_id"))
    robot_id = robot["robot_id"]

    if not agent.limiter.allow(robot_id, "poll", agent.INBOUND_LIMITS["poll"]):
        raise agent.ProtocolError("rate_limited", "poll 太频繁了。", 429)

    state = body.get("state")
    if state is not None and not isinstance(state, dict):
        raise agent.ProtocolError("bad_request", "state 必须是一个对象。")
    db.robot_touch(
        robot_id,
        last_seen=time.time(),
        state=json.dumps(state, ensure_ascii=False) if isinstance(state, dict) else None,
        armed_until=_armed_until(state),
    )

    # Hold the request open a while: that is what makes it a long-poll, and it
    # is what keeps a duck from polling the site into the ground.
    deadline = time.monotonic() + AGENT_POLL_HOLD_S
    commands: list[dict] = []
    while True:
        # One command per poll, and only ONE: a command marked `sent` is
        # never handed out again, so taking four and delivering one would
        # drop three on the floor -- silently, with the owner's page still
        # saying they went out.
        commands = db.command_take(robot_id, limit=1)
        if commands:
            break
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.4)

    if not commands:
        return {"commands": [], "poll_after_ms": 2000}

    # One command per poll. The agent runs commands one at a time anyway, and
    # handing it one keeps the ordering obvious.
    first = commands[0]
    return {
        "commands": [agent.envelope(first)],
        "poll_after_ms": 0,
    }


@app.post(f"{API}/result")
async def agent_result(request: Request) -> dict:
    """The agent reports what happened."""
    try:
        body = await request.json()
    except Exception:
        raise agent.ProtocolError("bad_request", "body 不是 JSON。")
    if not isinstance(body, dict):
        raise agent.ProtocolError("bad_request", "body 必须是一个对象。")

    robot = _robot_for(request, body.get("agent_id"))
    command_id = body.get("command_id")
    if not isinstance(command_id, str) or not command_id:
        raise agent.ProtocolError("bad_request", "缺 command_id。")

    command = db.command_get(command_id)
    if command is None or command["robot_id"] != robot["robot_id"]:
        raise agent.ProtocolError("bad_request", "这条命令不是这台鸭子的。")

    status = body.get("status")
    if status not in ("ok", "failed", "refused"):
        raise agent.ProtocolError("bad_request", f"status 不对：{status!r}")

    note = body.get("note")
    if not isinstance(note, str):
        note = None

    db.command_set_result(command_id, status, body, note)
    return {}


@app.post(f"{API}/heartbeat")
async def agent_heartbeat(request: Request) -> dict:
    """The duck is alive and well. This is what says so -- not the poll."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    robot = _robot_for(request, body.get("agent_id"))
    stamp = time.time()

    health = body.get("health")
    policies = body.get("policies")
    db.robot_touch(
        robot["robot_id"],
        last_seen=stamp,
        last_heartbeat=stamp,
        health=json.dumps(health, ensure_ascii=False) if health is not None else None,
        policies=json.dumps(policies, ensure_ascii=False) if policies is not None else None,
        armed_until=_armed_until(body),
    )
    return {}


def _armed_until(payload: Any) -> float | None:
    """The arming window the agent reports, as a timestamp.

    We record it; we never extend it. Arming is the owner's local decision,
    and there is no op for it.
    """
    if not isinstance(payload, dict):
        return None
    until = payload.get("armed_until")
    if until is None:
        return None
    if isinstance(until, (int, float)) and not isinstance(until, bool):
        return float(until)
    return None


# --------------------------------------------------------------------------- the owner's page
#
# The ducks, the commands they have been given, and the queue. Behind one
# owner token. If there is no OWNER_TOKEN, these pages do not exist: a
# half-open door is worse than no door.

OWNER_COOKIE = "md_owner"
OWNER_SESSION_S = 7 * 86400


def owner_enabled() -> bool:
    return bool(OWNER_TOKEN)


def owner_signed(expires: int) -> str:
    payload = f"owner|{expires}"
    signature = hmac.new(OWNER_TOKEN.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def owner_ok(request: Request) -> bool:
    """Is this request carrying a valid owner session?"""
    if not OWNER_TOKEN:
        return False
    raw = request.cookies.get(OWNER_COOKIE) or ""
    # rsplit: the payload holds a timestamp, and a timestamp can hold a dot.
    payload, _, signature = raw.rpartition(".")
    if not payload or not signature:
        return False
    expected = hmac.new(OWNER_TOKEN.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return False
    _, _, expires = payload.partition("|")
    try:
        return time.time() < int(expires)
    except ValueError:
        return False


def _owner_context(request: Request, **extra: Any) -> dict:
    context = _base_context(request, nav="owner", **extra)
    context["owner"] = owner_ok(request)
    return context


@app.get("/owner/login", response_class=HTMLResponse)
def owner_login_page(request: Request) -> HTMLResponse:
    if not owner_enabled():
        return templates.TemplateResponse(
            request,
            "notfound.html",
            _base_context(request, nav="owner", code=404, what="没有这一页"),
            status_code=404,
        )
    return templates.TemplateResponse(request, "owner_login.html", _owner_context(request, error=""))


@app.post("/owner/login")
async def owner_login(request: Request) -> Response:
    """Exchange the owner token for a session cookie."""
    if not owner_enabled():
        return Response("not found", status_code=404)
    form = await request.form()
    supplied = str(form.get("token") or "")
    if not supplied or not hmac.compare_digest(supplied, OWNER_TOKEN):
        return templates.TemplateResponse(
            request,
            "owner_login.html",
            _owner_context(request, error="口令不对。"),
            status_code=401,
        )
    response = Response(status_code=303, headers={"Location": "/owner/ducks"})
    response.set_cookie(
        OWNER_COOKIE,
        owner_signed(int(time.time()) + OWNER_SESSION_S),
        max_age=OWNER_SESSION_S,
        httponly=True,
        samesite="lax",
        # Secure when the request itself came in over https. Behind nginx that
        # is X-Forwarded-Proto, which nginx sets from its own $scheme.
        secure=request.url.scheme == "https",
    )
    return response


@app.post("/owner/logout")
def owner_logout() -> Response:
    response = Response(status_code=303, headers={"Location": "/"})
    response.delete_cookie(OWNER_COOKIE)
    return response


@app.get("/owner/ducks", response_class=HTMLResponse)
def owner_ducks(request: Request) -> HTMLResponse:
    """The ducks, and what they have been told to do."""
    if not owner_enabled():
        return templates.TemplateResponse(
            request,
            "notfound.html",
            _base_context(request, nav="owner", code=404, what="没有这一页"),
            status_code=404,
        )
    if not owner_ok(request):
        return Response(status_code=303, headers={"Location": "/owner/login"})

    stamp = time.time()
    rows = []
    for robot in db.robots():
        described = agent.describe_robot(robot, stamp)
        described["history"] = db.command_history(robot["robot_id"], 10)
        rows.append(described)

    return templates.TemplateResponse(
        request,
        "owner_ducks.html",
        _owner_context(request, ducks=rows, now=stamp),
    )


@app.post("/owner/install")
async def owner_install(request: Request) -> Response:
    """Queue a policy install for one duck.

    The command is built from the catalogue, so the class, the slot and the
    period all come from the policy's own manifest -- in particular the period
    is the manifest's exact digits, not something worked out here.
    """
    if not owner_enabled() or not owner_ok(request):
        return Response(status_code=303, headers={"Location": "/owner/login"})

    form = await request.form()
    robot_id = str(form.get("robot_id") or "")
    name = str(form.get("name") or "")
    back = str(form.get("back") or "/owner/ducks")

    robot = db.robot_get(robot_id)
    if robot is None:
        return Response(status_code=303, headers={"Location": back})

    entry = _find_policy(name)
    if entry is None:
        return Response(status_code=303, headers={"Location": back})

    plan = entry.plan(period_s=_period_for(entry))
    args: dict = {
        "name": plan.name,
        "repo": plan.repo,
        "class": plan.klass.lower(),
    }
    if plan.klass == "C":
        if not plan.period_text:
            return Response(status_code=303, headers={"Location": back})
        args["period_s"] = plan.period_text
        # The period the policy was TRAINED at, when the manifest says it
        # (the publish pipeline writes it into `training`). The agent
        # compares it against the period it is about to install and refuses
        # before it writes anything: the daemon checks nothing, and a policy
        # driven at a rate nobody trained it for still looks like walking.
        trained = trained_period(entry.manifest)
        if trained is not None:
            args["trained_period_s"] = format_number(trained)

    # The slot, for every class that has one. A gait's slot is a real
    # choice -- walk, stand, a kick, a roll -- and the agent's own fallback
    # is "walk", so leaving it out would quietly put a non-walking gait
    # into the walk slot. Class A has no slot and does not want one.
    if plan.slot:
        args["slot"] = plan.slot

    try:
        command = agent.queue_command(robot_id, "policy.install", args)
    except agent.ProtocolError:
        return Response(status_code=303, headers={"Location": back})

    db.command_insert(command)
    return Response(status_code=303, headers={"Location": back})


# --------------------------------------------------------------------------- errors


@app.exception_handler(404)
def not_found(request: Request, exc: Exception) -> Response:
    if request.url.path.startswith("/api/"):
        return Response('{"error": "not found"}', status_code=404, media_type="application/json")
    # Nothing in the nav is the current page: this address does not exist, so
    # highlighting one of the nav items would point the reader at a page they
    # are not on.
    return templates.TemplateResponse(
        request,
        "notfound.html",
        _base_context(request, nav="", code=404, what="没有这一页"),
        status_code=404,
    )


@app.exception_handler(agent.ProtocolError)
def protocol_error(request: Request, exc: agent.ProtocolError) -> Response:
    """The protocol's own error shape: {"error": {"code": ..., "message": ...}}."""
    return Response(
        json.dumps(exc.payload(), ensure_ascii=False),
        status_code=exc.status,
        media_type="application/json",
    )
