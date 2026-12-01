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

from . import catalog, db, tasks
from .config import BASE_DIR, SITE_ORIGIN
from .policy import CLASS_INFO, SLOTS, SAFETY_NOTE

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
    }
    context.update(extra)
    return context


def _find_policy(name: str) -> catalog.PolicyEntry | None:
    for entry in catalog.load_catalogue():
        if entry.name == name or entry.repo_id == name or entry.repo_id.rsplit("/", 1)[-1] == name:
            return entry
    return None


def _period_for(entry: catalog.PolicyEntry) -> float | None:
    """The ground_pick_period a phase policy needs.

    The robot reads it from its own config, not from the manifest -- the robot's
    manifest decoder parses `period_s` and then throws it away. We know the
    number because the training task board carries it per task.
    """
    if entry.meta.get("period_s"):
        return float(entry.meta["period_s"])
    return tasks.period_for(entry.task_id)


# --------------------------------------------------------------------------- pages


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    entries = catalog.load_catalogue()

    # Filters are ordinary query parameters so the catalogue works without JS.
    klass = (request.query_params.get("class") or "").strip().upper()
    behaviour = (request.query_params.get("behaviour") or "").strip()
    walks = (request.query_params.get("walks") or "").strip()

    if klass:
        entries = [e for e in entries if e.klass == klass]
    if behaviour:
        entries = [e for e in entries if (e.meta.get("behaviour") or "") == behaviour]
    if walks:
        entries = [e for e in entries if _walks_class(e) == walks]

    behaviours = sorted({e.meta.get("behaviour") for e in entries if e.meta.get("behaviour")})
    return templates.TemplateResponse(
        request,
        "index.html",
        _base_context(
            request,
            nav="catalogue",
            policies=entries,
            behaviours=behaviours,
            filters={"klass": klass, "behaviour": behaviour, "walks": walks},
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
    return templates.TemplateResponse(
        request,
        "policy.html",
        _base_context(
            request,
            nav="catalogue",
            policy=entry,
            plan=plan,
            period=period,
            install_block=_install_block(plan, period),
        ),
    )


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
    payload = {
        "repo": plan.repo,
        "name": plan.name,
        "class": plan.klass,
        "label": plan.label,
        "slot": plan.slot,
        "period_s": plan.period_s,
        "steps": plan.steps,
        "trigger": plan.trigger,
        "bind": plan.bind,
        "notes": plan.notes,
        "safety": SAFETY_NOTE,
        "site": SITE_ORIGIN,
    }
    return payload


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
    return {"ok": True, "catalogue": catalog.catalogue_status()}


# --------------------------------------------------------------------------- install blocks


def _install_block(plan, period: float | None) -> list[dict]:
    """The steps a visitor copies, split into the parts they actually paste.

    The configure step is separate because it is a TUI, not a command you can
    paste -- telling someone to run `sudo robotctl configure` and then showing
    the exact line to set is the difference between them doing it and not.
    """
    steps: list[dict] = []
    if plan.klass == "C":
        steps.append(
            {
                "kind": "configure",
                "title": "第一步 · 设相位周期",
                "body": f"周期是 {period:g} 秒。这个数字不在策略里 —— 真机的解码器会把它丢掉，"
                f"只认机器人自己的配置。",
                "command": f"sudo robotctl configure",
                "toml": f"[policy]\nground_pick_period = {period:g}",
            }
        )
        steps.append(
            {
                "kind": "install",
                "title": "第二步 · 装进 ground_pick 槽",
                "body": "装上就替换掉官方的 ground_pick。同一个槽只能装一个相位把戏。",
                "command": f"sudo robotctl policy load ground_pick {plan.repo}",
            }
        )
    elif plan.klass == "B":
        steps.append(
            {
                "kind": "install",
                "title": "装进槽位",
                "body": f"装进 {plan.slot} 槽。这个选择写在 robotd.toml 里，重启和升级都还在。",
                "command": f"sudo robotctl policy load {plan.slot} {plan.repo}",
            }
        )
    elif plan.klass == "S":
        steps.append(
            {
                "kind": "install",
                "title": "装进 sitstand 槽",
                "body": "坐下/站起由真机翻标志位驱动，只能占官方的 sitstand 槽。"
                "它不能当一次性技巧装 —— policy add 会拒收标志位驱动的策略。",
                "command": f"sudo robotctl policy load sitstand {plan.repo}",
            }
        )
    else:
        steps.append(
            {
                "kind": "install",
                "title": "装成一个 skill",
                "body": "skill 和官方动作并存，不会覆盖走路策略。",
                "command": f"sudo robotctl policy add {plan.name} {plan.repo}",
            }
        )
    return steps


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
