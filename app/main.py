"""The MicroDuck policy platform -- catalogue, task board and install guide.

Everything is server-rendered. The catalogue and a policy's install instructions
are the core flows and they work with JavaScript switched off; JS is only used
for niceties (filtering the card grid without a round trip, copying a command).
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import markupsafe

from . import catalog, db, sim, tasks
from .config import BASE_DIR, HF_OWNER, HF_TAG, SITE_ORIGIN
from .policy import (
    CLASS_INFO,
    END_PHASE,
    PERIOD_RESOLUTION,
    SAFETY_NOTE,
    SLOTS,
    as_dict,
    manifest_period,
    render_markup,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("platform")

STATIC_DIR = BASE_DIR / "app" / "static"
TEMPLATE_DIR = BASE_DIR / "app" / "templates"

app = FastAPI(title="MicroDuck 策略库", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))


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
templates.env.globals["SLOTS"] = SLOTS
templates.env.globals["SAFETY_NOTE"] = SAFETY_NOTE
templates.env.globals["HF_OWNER"] = HF_OWNER
templates.env.globals["HF_TAG"] = HF_TAG
templates.env.globals["PERIOD_RESOLUTION"] = PERIOD_RESOLUTION
templates.env.globals["END_PHASE"] = END_PHASE
templates.env.globals["sim_task_url"] = sim.task_url

# `**bold**` and `` `code` `` in the prose that comes from app/policy.py. The
# filter escapes everything else, so it is safe on any string.
def _markup_filter(text: str) -> markupsafe.Markup:
    return markupsafe.Markup(render_markup(text))


templates.env.filters["markup"] = _markup_filter

app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    # Warm the catalogue once, but never let a slow Hub hold up the boot.
    try:
        result = catalog.refresh()
        log.info("catalogue: %s", result)
    except Exception as exc:
        log.warning("catalogue refresh failed at startup: %s", exc)


# --------------------------------------------------------------------------- helpers


def _base_context(request: Request, **extra: Any) -> dict:
    context = {
        "request": request,
        "nav": "catalogue",
        "counts": tasks.counts(),
        "catalogue_status": catalog.catalogue_status(),
        "sim_enabled": sim.enabled(),
    }
    context.update(extra)
    return context


def _find_policy(name: str) -> catalog.PolicyEntry | None:
    for entry in catalog.load_catalogue():
        if entry.name == name or entry.repo_id == name or entry.repo_id.rsplit("/", 1)[-1] == name:
            return entry
    return None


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
    fallback -- and it is also what produces the video when the repo has no
    preview clip of its own.
    """
    meta = entry.render
    source = "manifest" if meta else None

    if not meta and sim.enabled():
        live = sim.meta_for(entry.name, entry.repo_id)
        if live:
            meta = live
            source = "live"

    if not meta and not source:
        return {}

    return {
        "sim_meta": meta,
        "sim_meta_source": source,
        "sim_verdict": sim.verdict(meta),
        "sim_notes": sim.notes_of(meta),
        "sim_phase": sim.phase_check(meta),
        "sim_periods": sim.periods(meta),
        "sim_render_url": sim.render_url(entry.name, entry.repo_id),
        "sim_live_url": sim.live_url(entry.name, entry.repo_id),
    }


# --------------------------------------------------------------------------- pages


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    entries = catalog.load_catalogue()

    # Filters are ordinary query parameters so the catalogue works without JS.
    klass = (request.query_params.get("class") or "").strip().upper()
    behaviour = (request.query_params.get("behaviour") or "").strip()
    walks = (request.query_params.get("walks") or "").strip()
    tagged_only = request.query_params.get("tagged") == "1"

    if klass:
        entries = [e for e in entries if e.klass == klass]
    if behaviour:
        entries = [e for e in entries if (e.meta.get("behaviour") or "") == behaviour]
    if walks:
        entries = [e for e in entries if _walks_class(e) == walks]
    if tagged_only:
        entries = [e for e in entries if e.tagged]

    behaviours = sorted({e.meta.get("behaviour") for e in entries if e.meta.get("behaviour")})
    return templates.TemplateResponse(
        request,
        "index.html",
        _base_context(
            request,
            nav="catalogue",
            policies=entries,
            behaviours=behaviours,
            filters={
                "klass": klass,
                "behaviour": behaviour,
                "walks": walks,
                "tagged": tagged_only,
            },
            total_policies=len(catalog.load_catalogue()),
        ),
    )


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
    entry = _find_policy(name)
    if entry is None:
        return templates.TemplateResponse(
            request,
            "notfound.html",
            _base_context(request, nav="catalogue", name=name, code=404, what="没有这个策略"),
            status_code=404,
        )
    period = _period_for(entry)
    plan = entry.plan(period_s=period)
    context = _base_context(
        request,
        nav="catalogue",
        policy=entry,
        plan=plan,
        period=period,
        period_text=plan.period_text,
        period_from_manifest=manifest_period(entry.manifest) is not None,
        problems=entry.problems,
        class_mismatch=entry.class_mismatch,
        command_prose=entry.command_prose,
        block=plan.block,
        **_sim_context(entry),
    )
    return templates.TemplateResponse(request, "policy.html", context)


@app.get("/tasks", response_class=HTMLResponse)
def task_board(request: Request) -> HTMLResponse:
    board = tasks.board()
    # A task that has been published links straight to its policy page.
    links = {t.task_id: tasks.published_for(t.task_id) for column in board.values() for t in column}
    return templates.TemplateResponse(
        request,
        "tasks.html",
        _base_context(
            request,
            nav="tasks",
            board=board,
            links=links,
            statuses=list(db.TASK_STATUSES),
        ),
    )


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


# --------------------------------------------------------------------------- api


@app.get("/api/policy/{name}")
def api_policy(name: str) -> dict:
    """The install plan for one policy. This is what i.sh calls."""
    entry = _find_policy(name)
    if entry is None:
        return {"error": f"没有这个策略：{name}"}
    period = _period_for(entry)
    plan = entry.plan(period_s=period)
    payload = as_dict(plan)
    payload["site"] = SITE_ORIGIN
    payload["block"] = plan.block
    return payload


@app.get("/api/policy/{name}/install.json")
def api_policy_install(name: str) -> dict:
    """The install plan as JSON, for an agent that will execute it.

    Deliberately shaped for a machine rather than for a page: the commands are
    argv arrays, every step carries its preconditions, its success check and
    what failure looks like, and the safety line is inside the plan rather than
    in the prose around it.
    """
    entry = _find_policy(name)
    if entry is None:
        return {"error": f"没有这个策略：{name}"}
    period = _period_for(entry)
    plan = entry.plan(period_s=period)
    data = as_dict(plan)
    return {
        "policy": {
            "name": plan.name,
            "repo": plan.repo,
            "install_class": plan.klass,
            "install_class_label": plan.label,
            "slot": plan.slot,
            "duration_s": plan.duration_s,
            "period_s": plan.period_s,
            # The exact string to write into the robot's config. Do not
            # reconstruct it from `period_s` -- that is how a period gets
            # rounded and the policy ends up running at the wrong phase rate.
            "period_text": plan.period_text,
            "end_phase": plan.end_phase,
            "trigger": plan.trigger,
            "bind": plan.bind,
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
        "safety": SAFETY_NOTE,
        "notes": data["notes"],
        "block": plan.block,
        "site": SITE_ORIGIN,
    }


@app.get("/api/catalogue")
def api_catalogue() -> dict:
    entries = catalog.load_catalogue()
    return {
        "count": len(entries),
        "policies": [
            {
                "repo": e.repo_id,
                "name": e.name,
                "class": e.klass,
                "description": e.description,
                "duration_s": e.manifest.get("duration_s"),
                "slot": e.plan().slot,
                "tagged": e.tagged,
            }
            for e in entries
        ],
    }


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
    return {
        "ok": True,
        "catalogue": catalog.catalogue_status(),
        "simulator": {"enabled": sim.enabled()},
    }


# --------------------------------------------------------------------------- errors


@app.exception_handler(404)
def not_found(request: Request, exc: Exception) -> Response:
    if request.url.path.startswith("/api/"):
        return Response('{"error": "not found"}', status_code=404, media_type="application/json")
    return templates.TemplateResponse(
        request,
        "notfound.html",
        _base_context(request, nav="catalogue", code=404, what="没有这一页"),
        status_code=404,
    )
