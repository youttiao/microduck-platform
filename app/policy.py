"""The install-class model.

This is the part of the site that has to be exactly right, because it is what
tells a stranger how to put a policy on a real robot.

The robot runtime (`robotctl`) has one rule that decides everything: a policy
whose manifest says `command.encoding` is `phase` or `posture_flag` is driven
by the daemon itself, so it can never be a one-shot skill. `policy add` refuses
those outright, with the slot that does load them named in the refusal. A
perpetual policy that carries a slot is a gait: `policy load <slot>` puts it in
that slot and it then receives the caller's live twist.

So there are four classes, and each one installs differently:

    A  constant-command one-shot   policy add <name> <repo>
    B  perpetual gait               policy load <slot> <repo>
    C  phase-driven trick           configure (period) + policy load ground_pick <repo>
    S  posture-flag policy          policy load sitstand <repo>

Class C carries one extra, non-obvious constraint. The daemon drives the phase
itself, and it only ever does that for the `ground_pick` slot. The window is
hardcoded to [0, 0.7) -- `robotd-params` has `DEFAULT_GROUND_PICK_END_PHASE = 0.7`,
and upstream's own rehearsal script stops at `new_phase >= 0.7`. The period the
daemon uses comes from the robot's own config (`[policy] ground_pick_period`),
*not* from the policy's manifest, because the community manifest decoder
parses `period_s` and then discards it. So a class C policy needs a config step
before it can be loaded, and the site has to know that number per policy.

Source of truth for all of this: PLAN.md sections 1.2 and 1.3.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# The robot's policy slots, exactly as `Slot::as_str()` spells them.
SLOTS = (
    "walk",
    "stand",
    "sitstand",
    "ground_pick",
    "kick_left",
    "kick_right",
    "roulade",
)

# The only slot the daemon drives a phase through.
PHASE_SLOT = "ground_pick"

# The phase window. Hardcoded in the daemon; there is no config key for it.
END_PHASE = 0.7

CLASS_INFO: dict[str, dict[str, str]] = {
    "A": {
        "label": "一次性技巧",
        "short": "按一下跑一次",
        "colour": "yellow",
        "form": "policy add",
    },
    "B": {
        "label": "步态",
        "short": "换一副新腿",
        "colour": "cyan",
        "form": "policy load",
    },
    "C": {
        "label": "相位把戏",
        "short": "要多配一步",
        "colour": "pink",
        "form": "policy load ground_pick",
    },
    "S": {
        "label": "官方槽位",
        "short": "占官方 sitstand 槽",
        "colour": "lavender",
        "form": "policy load sitstand",
    },
}

# Commands that need root on the robot.
SUDO_COMMANDS = frozenset(
    {
        "policy load",
        "policy add",
        "policy remove",
        "policy update",
        "pad bind",
        "pad reset",
        "pad pair",
        "account login",
        "account logout",
        "configure",
    }
)

SAFETY_NOTE = (
    "第一次请把鸭子放支架上。"
    "陌生人发布的东西没有任何人验证过；真正让它敢试的是关节限位、摔倒反射和形状检查，不是这段说明。"
)


@dataclass
class InstallPlan:
    """How one policy gets onto a robot, derived from its manifest."""

    klass: str
    name: str
    repo: str
    slot: str | None = None
    duration_s: float | None = None
    period_s: float | None = None
    end_phase: float = END_PHASE
    hold_s: float | None = None
    trigger: str = ""
    bind: str = ""
    bind_note: str = ""
    steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def info(self) -> dict[str, str]:
        return CLASS_INFO[self.klass]

    @property
    def colour(self) -> str:
        return self.info["colour"]

    @property
    def label(self) -> str:
        return self.info["label"]


def derive_class(manifest: dict) -> str:
    """The install class of a manifest: A, B, C or S.

    Mirrors the daemon's own reading of the manifest. `command.encoding` decides
    first, because it is what `policy add` refuses on; the kind decides the rest.
    """
    command = manifest.get("command") or {}
    encoding = (command.get("encoding") or "constant").strip().lower()
    kind = (manifest.get("kind") or "").strip().lower()

    if encoding == "phase":
        return "C"
    if encoding == "posture_flag":
        return "S"
    if kind == "perpetual":
        return "B"
    return "A"


def _slot_of(manifest: dict) -> str | None:
    """The slot a gait belongs to.

    `slot` is display-only -- the daemon never reads it, `policy load <slot>`
    picks the slot. But we write the manifests, so we can rely on it being there.
    """
    slot = manifest.get("slot")
    if isinstance(slot, str) and slot.strip() in SLOTS:
        return slot.strip()
    return None


def build_plan(manifest: dict, repo: str, *, name: str | None = None, period_s: float | None = None) -> InstallPlan:
    """Turn a manifest into the exact sequence of commands that installs it.

    `period_s` is the ground_pick period in seconds. It is NOT read from the
    manifest (the daemon discards that field) -- it comes from the site's own
    metadata, which the training task board already carries per task.
    """
    command = manifest.get("command") or {}
    encoding = (command.get("encoding") or "constant").strip().lower()
    kind = (manifest.get("kind") or "").strip().lower()

    policy_name = name or manifest.get("name") or repo.rsplit("/", 1)[-1]
    policy_name = policy_name.removeprefix("microduck-")
    klass = derive_class(manifest)

    duration = manifest.get("duration_s")
    duration = float(duration) if isinstance(duration, (int, float)) else None

    plan = InstallPlan(
        klass=klass,
        name=policy_name,
        repo=repo,
        duration_s=duration,
        period_s=period_s,
    )

    if klass == "A":
        plan.steps = [
            f"sudo robotctl policy add {policy_name} {repo}",
            f"robotctl robot do {policy_name}",
        ]
        plan.notes.append("装成一个 skill，和官方动作并存，不会覆盖走路策略。")
        plan.notes.append("X 键出厂是空的，可以直接绑上去。")
        if duration:
            plan.notes.append(f"动作时长约 {duration:g} 秒，跑完自己回站姿。")

    elif klass == "B":
        slot = _slot_of(manifest) or "walk"
        plan.slot = slot
        plan.steps = [f"sudo robotctl policy load {slot} {repo}"]
        plan.notes.append(f"装进 {slot} 槽之后，鸭子走路这件事就换成了这个策略。")
        plan.notes.append("槽位里的策略拿的是手柄的实时转向指令 —— 这是它和一次性技巧最大的区别。")
        plan.notes.append("这个选择写在 robotd.toml 里，重启和升级都还在。")
        if slot == "walk":
            plan.notes.append("换掉的是官方走路策略。想换回来：sudo robotctl policy reset walk")

    elif klass == "C":
        plan.slot = PHASE_SLOT
        if period_s:
            plan.steps = [
                "sudo robotctl configure",
                f"#   [policy] ground_pick_period = {period_s:g}",
                f"sudo robotctl policy load {PHASE_SLOT} {repo}",
            ]
        else:
            plan.steps = [
                "sudo robotctl configure",
                "#   [policy] ground_pick_period = <这个动作的周期，秒>",
                f"sudo robotctl policy load {PHASE_SLOT} {repo}",
            ]
        plan.notes.append(
            "相位由真机自己生成，周期得在 robotd.toml 里设 —— 策略的 manifest 里写了也不算数，"
            "真机的解码器把那个字段丢掉了。"
        )
        plan.notes.append(
            "同一时间只能装一个相位把戏：ground_pick 槽只有一个，装新的会盖掉旧的。"
        )
        plan.notes.append(
            "真机只把相位推到 0.7 就交还控制权，所以动作必须在相位的 70% 处收尾站好。"
        )

    else:  # class S
        plan.slot = "sitstand"
        plan.steps = [f"sudo robotctl policy load sitstand {repo}"]
        plan.notes.append("坐下/站起由真机翻标志位驱动，只能占官方的 sitstand 槽。")

    # How the thing gets triggered once it is installed. A skill runs when you
    # ask for it by name; a slot policy runs when the robot plays that slot,
    # which is a button on the pad or `robot do <slot>`.
    if klass == "A":
        plan.trigger = f"robotctl robot do {policy_name}"
        plan.bind = f"sudo robotctl pad bind x {policy_name}"
        plan.bind_note = "X 键出厂是空的。"
    elif klass == "B":
        plan.trigger = "（不用按钮 —— 用手柄推杆走）"
        plan.bind = ""
        plan.bind_note = ""
    elif klass == "C":
        plan.trigger = "robotctl robot do ground_pick"
        plan.bind = "sudo robotctl pad bind b ground_pick"
        plan.bind_note = "B 键出厂就绑着 ground_pick。"
    else:
        plan.trigger = "robotctl robot do sit_toggle"
        plan.bind = "sudo robotctl pad bind a sit_toggle"
        plan.bind_note = "A 键出厂就绑着 sit_toggle。"

    plan.notes.append(f"触发：{plan.trigger}")
    if plan.bind:
        plan.notes.append(f"绑键：{plan.bind}")
    return plan


def as_dict(plan: InstallPlan) -> dict:
    """A JSON-safe view, used by the API that i.sh calls."""
    return {
        "class": plan.klass,
        "label": plan.label,
        "colour": plan.colour,
        "name": plan.name,
        "repo": plan.repo,
        "slot": plan.slot,
        "duration_s": plan.duration_s,
        "period_s": plan.period_s,
        "end_phase": plan.end_phase,
        "trigger": plan.trigger,
        "bind": plan.bind,
        "steps": plan.steps,
        "notes": plan.notes,
    }
