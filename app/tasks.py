"""The training task board.

TASKS.json is produced by `tools/introspect_tasks.py` in the parent workspace:
it reads every registered MicroDuck task's env config and works out how a real
robot would install the policy that comes out of it -- which install class, and
(for phase-driven tasks) what `ground_pick_period` the robot will need.

That file is the board's data. The board's own state -- 待训 / 训练中 / 已发布 /
已上架 -- lives in our database, so it can be edited without touching a file
that is shared with other tools.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import db
from .config import TASKS_FILE
from .policy import CLASS_INFO

log = logging.getLogger("tasks")

# How the robot installs each class. Mirrors app/policy.py.
CLASS_FORM = {
    "A": "policy add",
    "B": "policy load <slot>",
    "C": "policy load ground_pick",
    "S": "policy load sitstand",
}

# The class names the site shows. One source of truth: the policy pages, the
# catalogue and the task board all say the same thing about a class, because
# they all read CLASS_INFO.
CLASS_LABEL = {key: info["label"] for key, info in CLASS_INFO.items()}


def behaviour_of(task_id: str) -> str:
    """A plain-language behaviour bucket, read off the task name.

    This is the site's own vocabulary for filtering, not upstream's.
    """
    name = task_id.lower()
    order = (
        (("standup", "stand-up"), "起身"),
        (("sitstand",), "坐下"),
        (("roulade",), "翻滚"),
        (("ballkick", "kick"), "踢"),
        (("groundgrasp", "groundpick"), "拾取"),
        (("spin",), "旋转"),
        (("rollerslope",), "斜坡"),
        (("rollercrouch", "crouch"), "蹲下"),
        (("run",), "跑"),
        (("walk", "velocity", "velstand"), "走路"),
        (("dance", "sway", "arms", "ronddejambe", "hightick"), "舞蹈"),
        (("jump",), "跳跃"),
        (("hobble", "angrywalk", "heavywalk"), "走路"),
        (("tremendous", "sassy", "shy", "proud", "excited", "giggle", "hmph", "demo"), "表达"),
    )
    for needles, label in order:
        if any(n in name for n in needles):
            return label
    return "其它"


@dataclass
class Task:
    task_id: str
    klass: str
    behaviour: str
    episode_length_s: float | None
    motion_period_s: float | None
    train_iters: int
    train_envs: int
    ground_pick_period_s: float | None
    manifest_duration_s: float | None
    required_settle_from: float | None
    why: str
    status: str = "待训"
    note: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return CLASS_LABEL.get(self.klass, self.klass)

    @property
    def form(self) -> str:
        return CLASS_FORM.get(self.klass, "")

    @property
    def train_command(self) -> str:
        """The exact one-liner to run on the training box."""
        return f".\\train.ps1 train {self.task_id} {self.train_envs} {self.train_iters}"

    @property
    def smoke_command(self) -> str:
        return f".\\train.ps1 smoke {self.task_id}"

    @property
    def est_hours(self) -> str:
        """A rough wall-clock estimate on the training box. An estimate, not a promise."""
        if self.klass == "B":
            return "4–8 小时"
        if self.klass == "C":
            return "2–4 小时"
        return "1–3 小时"


@lru_cache(maxsize=1)
def _load_raw() -> tuple[tuple[dict, ...], float]:
    """The parsed TASKS.json and the end_phase it was built with."""
    path = Path(TASKS_FILE)
    if not path.exists():
        log.warning("task board file is missing: %s", path)
        return (), 0.7
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        log.warning("task board file is not valid JSON: %s", exc)
        return (), 0.7
    return tuple(data.get("tasks", [])), float(data.get("end_phase", 0.7))


def all_tasks() -> list[Task]:
    """Every task on the board, with its current status."""
    raw, _ = _load_raw()
    statuses = db.task_statuses()
    out = []
    for item in raw:
        task_id = item["task_id"]
        state = statuses.get(task_id) or {}
        out.append(
            Task(
                task_id=task_id,
                klass=item.get("class", "A"),
                behaviour=behaviour_of(task_id),
                episode_length_s=item.get("episode_length_s"),
                motion_period_s=item.get("motion_period_s"),
                train_iters=int(item.get("train_iters", 1000)),
                train_envs=int(item.get("train_envs", 4096)),
                ground_pick_period_s=item.get("ground_pick_period_s"),
                manifest_duration_s=item.get("manifest_duration_s"),
                required_settle_from=item.get("required_settle_from"),
                why=item.get("why", ""),
                status=state.get("status", "待训"),
                note=state.get("note") or "",
            )
        )
    return out


def board() -> dict[str, list[Task]]:
    """The board, grouped by status, in the order the columns are shown."""
    grouped: dict[str, list[Task]] = {s: [] for s in db.TASK_STATUSES}
    for task in all_tasks():
        grouped.setdefault(task.status, []).append(task)
    return grouped


def published_for(task_id: str) -> str | None:
    """The site URL of a policy WE published from this task, if there is one.

    Lets the board link a finished task straight to its policy page -- the
    board becomes the trail from "queued" to "on the shelf".

    Only our own account counts. A stranger's policy trained on the same task id
    is a different thing and `community_for` is where it goes: a board that
    called somebody else's repo "已上架" would be claiming work we did not do.
    """
    from . import catalog  # imported here to avoid a cycle at module load

    for entry in catalog.load_catalogue():
        if entry.task_id == task_id and entry.ours:
            return f"/p/{entry.slug}"
    return None


def community_for(task_id: str) -> list[dict]:
    """Policies other people published that name this task, as {name, owner, url}."""
    from . import catalog

    return [
        {"name": entry.name, "owner": entry.owner, "url": f"/p/{entry.slug}"}
        for entry in catalog.load_catalogue()
        if entry.task_id == task_id and not entry.ours
    ]


def exact_periods(task_ids: set[str]) -> dict[str, str]:
    """The manifest's own period, for the tasks whose policy is already published.

    The board's number comes out of TASKS.json, and that file carries the
    period rounded to three decimals -- 38.457 where the manifest says
    38.457143. This site is loud about that number being the one number that
    must not be rounded: `ground_pick_period` has no validation on the robot,
    so a value that is not the manifest's own is a policy running at a phase
    rate nobody trained it at.

    So once the policy is on the shelf, its manifest is the number to show,
    and the board and the policy page stop giving two different answers for
    the same thing. Tasks that are not published yet have no manifest to
    read, and their number stays an estimate -- labelled as one.
    """
    from . import catalog  # imported here to avoid a cycle at module load
    from .policy import manifest_period_text

    out: dict[str, str] = {}
    for entry in catalog.load_catalogue():
        if entry.task_id in task_ids and entry.ours:
            text = manifest_period_text(entry.manifest)
            if text:
                out.setdefault(entry.task_id, text)
    return out


def counts() -> dict[str, int]:
    """How many tasks per class -- the number the homepage hero shows."""
    tally = {k: 0 for k in ("A", "B", "C", "S")}
    for task in all_tasks():
        tally[task.klass] = tally.get(task.klass, 0) + 1
    tally["total"] = sum(tally.values())
    return tally


def by_task_id() -> dict[str, Task]:
    return {t.task_id: t for t in all_tasks()}


def period_for(task_id: str) -> float | None:
    """The ground_pick_period a phase policy needs, if we know its task."""
    task = by_task_id().get(task_id)
    return task.ground_pick_period_s if task else None
