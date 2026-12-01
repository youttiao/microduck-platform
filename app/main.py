"""The MicroDuck policy platform -- catalogue, task board and install guide.

Everything is server-rendered. The catalogue and a policy's install instructions
are the core flows and they work with JavaScript switched off; JS is only used
for niceties (filtering the card grid without a round trip, copying a command).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import markupsafe

from . import agent, catalog, db, sim, tasks
from .config import (
    AGENT_POLL_HOLD_S,
    BASE_DIR,
    HF_OWNER,
    HF_TAG,
    OWNER_TOKEN,
    SITE_ORIGIN,
)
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
    if sim.enabled():
        _start_live_rate_measurement()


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
    fallback.

    The simulator is asked either way, because it is the only one that knows
    whether there is a clip to serve: on a machine that does not render on
    demand, /render answers 503 for a policy with no published clip, and a
    <video> pointing at that is a black box.
    """
    meta = entry.render
    source = "manifest" if meta else None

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
        class_mismatch=entry.class_mismatch,
        command_prose=entry.command_prose,
        ducks=ducks,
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
    return templates.TemplateResponse(
        request,
        "notfound.html",
        _base_context(request, nav="catalogue", code=404, what="没有这一页"),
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
