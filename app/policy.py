"""The install-class model and the plan for getting a policy onto a robot.

This is the part of the site that has to be exactly right, because it is what
tells a stranger -- or a stranger's agent -- how to put a policy on a real robot.

The robot runtime (`robotctl`) has one rule that decides everything: a policy
whose manifest says `command.encoding` is `phase` or `posture_flag` is driven
by the daemon itself, so it can never be a one-shot skill. `policy add` refuses
those outright, with the slot that does load them named in the refusal. A
perpetual policy that carries a slot is a gait: `policy load <slot>` puts it in
that slot and it then receives the caller's live twist.

So there are four classes, and each one installs differently:

    A  constant-command one-shot   policy add <name> <repo>
    B  perpetual gait              policy load <slot> <repo>
    C  phase-driven trick          policy load ground_pick <repo>, then set the period
    S  posture-flag policy         policy load sitstand <repo>

Class C carries the constraint that is easiest to get wrong. The daemon drives
the phase itself, and it only ever does that for the `ground_pick` slot. The
window is hardcoded to [0, 0.7) -- `robotd-params` has
`DEFAULT_GROUND_PICK_END_PHASE = 0.7`, and upstream's own rehearsal script stops
at `new_phase >= 0.7`. The period the daemon uses comes from the robot's own
config (`[policy] ground_pick_period`), *not* from the policy's manifest,
because the community manifest decoder parses `period_s` and then discards it.

That is why the number this site prints is the manifest's `command.period_s`:
it is the period the policy was trained against, and it is the only value that
is safe to put in the config. The daemon will not read it out of the manifest,
so a human (or an agent) has to copy it across -- and it must never be
adjusted, because `ground_pick_period` has no validation at all. Zero aborts
the phase after one tick. Negative never reaches the hand-back, so the move
never ends and the robot stays locked in the pose. Too large feeds the network
phase samples it never saw.

Source of truth for all of this: PLAN.md sections 1.2 and 1.3, and the upstream
sources named above.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import escape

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

#: What a visitor calls each slot. The robot knows them as `walk` / `sitstand`
#: / `ground_pick`; a reader who has never opened a config file does not, and
#: "槽位 ground_pick" says nothing about what the duck is about to do.
SLOT_INFO: dict[str, dict[str, str]] = {
    "walk": {"label": "走路", "note": "装着它，鸭子的走法就换了。"},
    "stand": {"label": "站立", "note": "站着的时候由它接管。"},
    "sitstand": {"label": "坐下和站起", "note": "坐下、站起都由它接管。"},
    "ground_pick": {"label": "刨东西", "note": "低头在地上刨的一个动作。"},
    "kick_left": {"label": "抬左脚", "note": "抬左脚的一个动作。"},
    "kick_right": {"label": "抬右脚", "note": "抬右脚的一个动作。"},
    "roulade": {"label": "翻个身", "note": "翻个身再站起来。"},
}

# The only slot the daemon drives a phase through.
PHASE_SLOT = "ground_pick"

# The slot the daemon owns for posture policies: `robot do sitstand` plays it.
POSTURE_SLOT = "sitstand"

#: The same two slots, named the way a visitor names them. The command still
#: takes the raw slot name; the prose does not have to.
PHASE_SLOT_LABEL = SLOT_INFO[PHASE_SLOT]["label"]
POSTURE_SLOT_LABEL = SLOT_INFO[POSTURE_SLOT]["label"]

#: What a manifest says about its twist channels when they carry nothing.
DEFAULT_TWIST_PROSE = "unused (zeros)"

# The phase window. Hardcoded in the daemon; there is no config key for it.
END_PHASE = 0.7

# Where the robot's config layers live. The user layer is what `configure`
# writes and what we may safely edit; the base layer is fatal if it is wrong.
USER_CONFIG = "/var/lib/robot/robotd.toml"
BASE_CONFIG = "/etc/robot/robotd.toml"

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`]+)`")
_MARKUP_NOISE = re.compile(r"\*\*|`")


def plain(text: str) -> str:
    """The same text without the inline markers, for a copy-paste block.

    The block is a script. A person or an agent runs it, and `**bold**` in a
    shell comment is just noise -- worse, it reads as if the asterisks mean
    something.
    """
    return _MARKUP_NOISE.sub("", str(text))


def render_markup(text: str) -> str:
    """Render the two inline markers these strings use: `**bold**` and `` `code` ``.

    Everything else is escaped. The strings in this module carry those markers
    because they were written to be read as prose -- they land in a Jinja
    template, and a template renders text, not asterisks and backticks.
    """
    rendered = escape(str(text))
    rendered = _CODE.sub(r"<code>\1</code>", rendered)
    rendered = _BOLD.sub(r"<strong>\1</strong>", rendered)
    return rendered


CLASS_INFO: dict[str, dict[str, str]] = {
    # The label is what a visitor reads; the letter and the `form` are what
    # the robot understands. The labels say what the move IS, not what kind
    # of policy it is: somebody who has never heard of "phase tricks" can
    # still tell that a "原地循环的动作" is one that repeats on the spot.
    "A": {
        "label": "一次性的动作",
        "tab": "一次性的",
        "short": "按一下做一次",
        "colour": "yellow",
        "form": "policy add",
    },
    "B": {
        "label": "走路的动作",
        "tab": "走路的",
        "short": "换上就走路",
        "colour": "cyan",
        "form": "policy load",
    },
    "C": {
        "label": "原地循环的动作",
        "tab": "原地循环",
        "short": "要设一个周期",
        "colour": "pink",
        "form": "policy load ground_pick",
    },
    "S": {
        "label": "坐下和站起",
        "tab": "坐下和站起",
        "short": "占官方的坐站槽",
        "colour": "lavender",
        "form": "policy load sitstand",
    },
}

#: The servos a MicroDuck policy can be trained against.
#:
#: The duck's BODY is the same for all of them -- same geometry, same masses,
#: same inertias, same 61-D observation, same 14-D action, same 50 Hz. But the
#: PLANT is not: the firmware stiffness, the voltage floor and the whole motor
#: parameter set differ, so a policy trained against one servo is not the same
#: policy on a duck with another one. It has to be stated, because the reader
#: cannot tell it from the weights.
SERVOS: tuple[str, ...] = ("xl330", "hd1910")

#: The servo a duck ships with, and therefore the one a manifest that says
#: nothing is read as.
DEFAULT_SERVOS = "xl330"

SERVO_INFO: dict[str, dict[str, str]] = {
    "xl330": {
        "label": "XL330",
        "full": "Dynamixel XL330",
        "note": "鸭子出厂自带的关节电机。",
    },
    "hd1910": {
        "label": "HD-1910",
        "full": "飞特 Feetech HD-1910 M6",
        "note": "换成飞特 HD-1910 之后要重新训一套 —— 电机参数不一样，同一份权重跑不动。",
    },
}

#: How the servo is spelled in a task id or a policy name, so a family can be
#: recognised across the servos: `...-HD1910` and `...-hd1910` are the same
#: policy as `...`.
SERVO_SUFFIXES: tuple[str, ...] = tuple(f"-{s}" for s in SERVOS)

#: A version tag on a policy name: `flamingo-cycle-hard-hd1910-v2` is the second
#: version of the HD-1910 flamingo, trained again with a different reward.
#:
#: It only counts as a version when the servo is in the name as well.
#: `expressive-tremendous-v3` is a family of its own -- the "-v3" is part of
#: the name, not a version of `expressive-tremendous`, and treating it as one
#: would merge two different families into one.
VERSION_RE = re.compile(r"^(?P<base>.+)-v(?P<number>\d+)$")
SERVO_SUFFIX_RE = re.compile("|".join(re.escape(s) for s in SERVO_SUFFIXES))


def version_of(text: str) -> str | None:
    """The version tag in a policy name, or None when there is not one.

    `flamingo-cycle-hard-hd1910-v2` -> `v2`;
    `expressive-tremendous-v3` -> None (that "-v3" is part of the name).
    """
    if not isinstance(text, str):
        return None
    match = VERSION_RE.match(text.strip().lower())
    if match is None:
        return None
    if SERVO_SUFFIX_RE.search(match.group("base")) is None:
        return None
    return f"v{match.group('number')}"


def normalise_servos(value) -> str | None:
    """The servo a manifest names, or None when it names one we do not have.

    `None` is not the same as "xl330": it means the manifest says something
    this site does not recognise, which is a fact worth reporting rather than
    quietly rounding to the default.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if text in SERVOS:
        return text
    # The spellings that show up in the wild: "xl-330", "xl_330", "HD 1910".
    squashed = text.replace("-", "").replace("_", "").replace(" ", "")
    for servo in SERVOS:
        if squashed == servo.replace("-", ""):
            return servo
    return None


def servo_of(manifest: dict) -> str:
    """The servo a manifest says its policy was trained against.

    A manifest that says nothing is read as the servo the duck ships with --
    the same rule the simulator uses, so the preview on this site and the
    preview in the simulator are about the same machine.
    """
    robot = manifest.get("robot")
    value = robot.get("servos") if isinstance(robot, dict) else None
    return normalise_servos(value) or DEFAULT_SERVOS


def strip_servo_suffix(text: str) -> str:
    """A name or a task id with the servo suffix taken off.

    `Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910` and
    `Mjlab-FlamingoCycleHard-Flat-MicroDuck` are the same policy trained
    against two servos -- which is what makes them one family with two
    versions rather than two unrelated policies.
    """
    out = text.strip().lower()
    for suffix in SERVO_SUFFIXES:
        if out.endswith(suffix):
            return out[: -len(suffix)]
    return out

SAFETY_NOTE = (
    "第一次请把鸭子放支架上。"
    "陌生人发布的东西没有任何人验证过；真正让它敢试的是关节限位、摔倒反射和形状检查，不是这段说明。"
)

# The three ways the config can bite, in the daemon's own terms. Class C only,
# because class C is the only class that touches the config at all.
CONFIG_WARNINGS = (
    f"`{USER_CONFIG}` 是一个**层**。里面任何一项写错（类型不对、值越界），"
    f"**整个层都会被丢掉**，机器人悄悄退回 `{BASE_CONFIG}`，健康状态变成 degraded"
    f"（配置有问题时它就报这个）。"
    f"一个写错的键会把你设过的其它键一起扔掉。写不认识的键只是被忽略并给个警告 —— 那是安全的错法。",
    f"`{BASE_CONFIG}` 是底层。那里写错值是**致命的**：robotd 起不来，systemd 会反复拉它。"
    f"**永远不要往那里写。**",
    "`ground_pick_period` **完全没有校验**。0 会让进度一格就停，动作等于没发生；"
    "负数让进度永远到不了交还控制权的那一刻，**动作不会结束，鸭子会一直卡在那个姿势里**；"
    "比训练时大很多，策略会收到训练时没出现过的节奏，表现为踉跄、跛行或者摔倒。",
)

# How the daemon resolves the period, in order. Worth saying out loud: on a
# robot where nobody has set it, the official set's period applies to our trick
# too, and our trick will be fed the wrong phase rate.
PERIOD_RESOLUTION = (
    "真机按这个顺序找动作周期：机器人自己的配置 → **已安装的官方策略**里的清单 → "
    "4.0 秒（走路模式）或 3.0 秒（轮滑模式）。"
    "所以在一台谁都没设过周期的机器上，官方的周期会套到我们的动作上 —— "
    "策略会收到跟训练时不一样的节奏。"
)

# The manual procedure for the one thing `i.sh` cannot always do for you.
MANUAL_CONFIGURE = [
    "sudo robotctl configure",
    "  ctrl+f → 输入 ground_pick_period → Enter → 输入秒数 → Enter",
    "  ctrl+f → 输入 allow_community → 空格 → y / Enter 存盘",
    "  改周期时编辑器会提示需要一次 robotd reload（电机不断电），它会替你做；",
    "  改 allow_community 时它说 updaterd 一秒内就生效，不用重启任何东西。",
    "  改完用 robotctl configure --list 确认。",
]


@dataclass
class Step:
    """One step of an install, with what it needs, how to check it, and how it fails."""

    n: int
    title: str
    cmd: list[str] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)
    check: str = ""
    on_fail: str = ""
    manual: list[str] = field(default_factory=list)
    kind: str = "run"

    @property
    def shell(self) -> str:
        """The copy-pasteable line."""
        if not self.cmd:
            return ""
        return " ".join(self.cmd)


@dataclass
class InstallPlan:
    """How one policy gets onto a robot, derived from its manifest."""

    klass: str
    name: str
    repo: str
    slot: str | None = None
    duration_s: float | None = None
    period_s: float | None = None
    # The period as it must be *written*: the manifest's own digits, never
    # re-formatted. `period_s` is the float for the API; this is the string a
    # human or an agent puts into the robot's config.
    period_text: str | None = None
    # The period the policy was TRAINED at, when the manifest says it. Not a
    # config key -- it is a property of the policy, and it is the number the
    # installer compares against the period it is about to install.
    trained_period_s: float | None = None
    end_phase: float = END_PHASE
    servos: str = DEFAULT_SERVOS
    """The servo this policy was trained against.

    The installer's first question is "which duck is this for". A policy
    trained against the HD-1910 on a duck with XL330s is a different machine
    with different motors, and the install does not fail -- it just behaves
    differently. So the plan carries it.
    """
    trigger: str = ""
    bind: str = ""
    bind_note: str = ""
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def info(self) -> dict[str, str]:
        return CLASS_INFO[self.klass]

    @property
    def colour(self) -> str:
        return self.info["colour"]

    @property
    def label(self) -> str:
        return self.info["label"]

    @property
    def block(self) -> str:
        """The whole thing as one block, in order, for the agent to execute.

        This is what an agent copies. It is complete: every path and every
        number is already substituted, and the safety line is inside it, because
        an agent may only carry this block.
        """
        lines: list[str] = []
        for step in self.steps:
            lines.append(f"# {step.n}. {step.title}")
            for need in step.needs:
                lines.append(f"#   需要：{need}")
            if step.cmd:
                lines.append(step.shell)
            if step.manual:
                lines.append("#   （做不到的时候走这个：）")
                for manual_line in step.manual:
                    lines.append(f"#     {manual_line}")
            lines.append(f"#   成功标志：{plain(step.check)}")
            lines.append(f"#   失败长这样：{plain(step.on_fail)}")
            lines.append("")
        lines.append(f"# 触发：{self.trigger}")
        if self.bind:
            lines.append(f"# 绑键：{self.bind}")
        lines.append("#")
        lines.append("# 安全：第一次请把鸭子放支架上。")
        lines.append(f"# 不要改 {BASE_CONFIG} —— 那里写错值是致命的。")
        return "\n".join(lines)


def _command_of(manifest: dict) -> tuple[dict, bool]:
    """The `command` block, and whether the daemon would have thrown it away.

    The daemon's manifest decoder is `serde_json::from_slice(...).unwrap_or_default()`:
    one field of the wrong type and the WHOLE manifest reads as empty. That
    includes `command` itself -- a manifest whose `command` is a list instead of
    an object reads as blank on the robot, exactly like a missing manifest.

    A community manifest in the wild does this (there is one on the Hub right
    now with `command` as an array), and a crash here would take the policy's
    page down with it. So: a broken `command` is reported, not raised.
    """
    raw = manifest.get("command")
    if raw is None:
        return {}, False
    if isinstance(raw, dict):
        return raw, False
    return {}, True


def _text(value, default: str = "") -> str:
    """A string out of a manifest field that might not be one.

    A community manifest is a stranger's file. `kind: 3` or `encoding: []` is
    not a syntax error in JSON -- it just means the robot will not read it.
    """
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)


def _encoding_of(manifest: dict) -> str:
    command, _ = _command_of(manifest)
    return _text(command.get("encoding"), "constant").strip().lower() or "constant"


def _kind_of(manifest: dict) -> str:
    return _text(manifest.get("kind")).strip().lower()


def derive_class(manifest: dict, slot_hint: str | None = None) -> str:
    """The install class of a manifest: A, B, C or S.

    Mirrors the daemon's own reading of the manifest. `command.encoding` decides
    first, because it is what `policy add` refuses on; the kind decides the
    rest. The `microduck-slot:` tag is only a hint -- it tells us which slot a
    gait belongs to, but the class comes from the manifest, which is the part
    the daemon actually reads.

    One exception to the kind rule: a perpetual policy that carries an
    `unwind_s` is a held pose. It runs, holds, and comes back, so it installs
    as a one-shot rather than as a gait.
    """
    encoding = _encoding_of(manifest)
    kind = _kind_of(manifest)

    if encoding == "phase":
        return "C"
    if encoding == "posture_flag":
        return "S"
    if manifest.get("unwind_s"):
        return "A"
    if kind == "perpetual" or slot_hint:
        return "B"
    return "A"


# The daemon's parser is `serde_json::from_slice(...).unwrap_or_default()`:
# one field of the wrong type and the WHOLE manifest reads as empty -- the
# policy still downloads and runs, every field is silently lost, and nothing is
# logged. These are the rules the daemon enforces, checked here so a reader is
# never told to install something the robot will read as blank.
ENTRY_POSES = ("standing", "seated", "sitting")
ENCODINGS = ("constant", "phase", "posture_flag")


def validate_manifest(manifest: dict) -> list[str]:
    """What the daemon would make of this manifest. Empty list = it survives.

    Each problem is a sentence the reader can act on, not a code.
    """
    problems: list[str] = []

    command, command_broken = _command_of(manifest)
    if command_broken:
        # The whole manifest reads as blank on the robot, so this one problem
        # subsumes every other field check below -- there is nothing left to
        # check once the file is empty.
        problems.append(
            "`command` 不是一个对象（是数组或者别的）—— 真机会把**整个**清单读成空的，"
            "策略照跑，但每个字段都悄悄没了。"
        )
        return problems

    idle = command.get("idle")
    if not (
        isinstance(idle, list)
        and len(idle) == 3
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in idle)
    ):
        problems.append(
            "`command.idle` 必须正好是三个数 —— 不是的话真机会把**整个**清单读成空的，"
            "策略照跑，但每个字段都悄悄没了。"
        )

    pose = manifest.get("entry_pose")
    if pose is not None and _text(pose).strip().lower() not in ENTRY_POSES:
        problems.append(
            f"`entry_pose` 写的是 `{_text(pose)}` —— 真机只认 standing / seated。"
        )

    encoding = _encoding_of(manifest)
    if encoding not in ENCODINGS:
        problems.append(
            f"`command.encoding` 写的是 `{encoding}` —— 真机只认 constant / phase / posture_flag。"
        )

    slot = manifest.get("slot")
    if slot is not None and _text(slot).strip() not in SLOTS:
        problems.append(f"`slot` 写的是 `{_text(slot)}` —— 真机没有这个槽。")

    for key, want in (("obs_len", 61), ("action_len", 14), ("model_api", 1)):
        value = manifest.get(key)
        if value is not None and value != want:
            problems.append(f"`{key}` 是 {value} —— 这只鸭子要的是 {want}。")

    robot = manifest.get("robot")
    model = robot.get("model") if isinstance(robot, dict) else None
    if model is not None and _text(model) != "microduck":
        problems.append(f"`robot.model` 是 `{_text(model)}` —— 不是这只鸭子。")

    return problems


def servo_problem(manifest: dict) -> str | None:
    """The servo the manifest names, when it names one this site does not have.

    NOT part of `validate_manifest`, and that is not an oversight. The list
    there answers "what would the daemon make of this manifest", and the
    daemon does not read `robot.servos` at all -- it is a field for the
    reader. A manifest that names a servo nobody has is perfectly loadable;
    it just does not say which duck the weights are for. So it gets its own
    sentence, and it does not get to claim the robot will drop the manifest.
    """
    robot = manifest.get("robot")
    if not isinstance(robot, dict) or robot.get("servos") is None:
        return None
    stated = robot.get("servos")
    if normalise_servos(stated) is not None:
        return None
    return (
        f"`robot.servos` 写的是 `{_text(stated)}` —— "
        f"这只鸭子现在认的关节电机只有 {' / '.join(SERVOS)}。"
    )


def _slot_of(manifest: dict, slot_hint: str | None = None) -> str | None:
    """The slot a gait belongs to.

    `slot` in the manifest is display-only -- the daemon never reads it, the
    `policy load <slot>` argument picks the slot. But we write the manifests, so
    it is usually there; the `microduck-slot:<slot>` tag is the Hub's own
    convention for the same thing and is used as the fallback.
    """
    for candidate in (slot_hint, manifest.get("slot")):
        if isinstance(candidate, str) and candidate.strip() in SLOTS:
            return candidate.strip()
    return None


def manifest_period(manifest: dict) -> float | None:
    """The period the policy was trained against, from the manifest.

    This is the number that goes into the robot's config. Not an estimate, not
    something we worked out -- the value the publisher wrote.
    """
    command, _ = _command_of(manifest)
    value = command.get("period_s")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def format_number(value) -> str:
    """A number written out exactly as it was, without rounding.

    The phase period is the one number on this site that must not be
    re-formatted: it goes into the robot's config verbatim, and `ground_pick_period`
    has no validation at all, so a rounded value is a policy that runs at the
    wrong phase rate. `f"{x:g}"` would turn 13.457143 into 13.4571; Python's own
    repr is the shortest string that reads back as the same float.
    """
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    return repr(float(value))


def manifest_period_text(manifest: dict) -> str | None:
    """The period as the exact string it should be written as."""
    command, _ = _command_of(manifest)
    value = command.get("period_s")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return format_number(value)
    return None


@dataclass
class PhaseFit:
    """Whether a phase policy's move will finish before the robot takes the
    controls back.

    The daemon drives the phase at the robot's `ground_pick_period` and hands
    the policy back at `end_phase` (0.7). The phase advances by
    `dt / period` per tick, so the robot drives it for `end_phase * period`
    seconds and no longer -- and the move it was driving gets cut off there.

    The manifest records the period the robot will be *configured* with. It
    did not record the period the run was *trained* with, and those are the
    two numbers that have to agree: a run trained with a shorter period
    finishes its move later on the robot, so the move is still going when the
    controls come back, and it is cut off. It looks like walking. Nothing
    complains -- the robot has no way to know the move was meant to be longer.

    So when the manifest says how it was trained, we can say whether the move
    finishes. When it does not say, we say nothing: most of the catalogue does
    not say, and a guess would be worse than quiet.
    """

    trained_period_s: float
    install_period_s: float | None
    duration_s: float | None
    end_phase: float
    fraction: float | None
    periods_differ: bool

    @property
    def window_s(self) -> float | None:
        """How long the robot drives the phase before taking the controls back."""
        if self.install_period_s is None:
            return None
        return self.end_phase * self.install_period_s

    @property
    def full_time_s(self) -> float | None:
        """How long the move would take on the robot, if it were allowed to finish.

        The move's own length is measured at the rate the phase ran in
        training; on the robot the phase runs at the configured period, so the
        same motion takes proportionally longer.
        """
        if self.duration_s is None or self.install_period_s is None:
            return None
        if self.trained_period_s <= 0:
            return None
        return self.duration_s * self.install_period_s / self.trained_period_s

    @property
    def speed_ratio(self) -> float | None:
        """The phase rate the robot will run at, over the one it was trained at.

        The daemon advances the phase by `dt / period` per tick, so the rate
        is `1 / period`: the robot's rate over the trained one is
        `trained / install`. One means the same rate.
        """
        if self.install_period_s is None or self.install_period_s <= 0:
            return None
        return self.trained_period_s / self.install_period_s

    @property
    def speed_percent(self) -> int:
        """The phase rate as a percentage of the trained one."""
        ratio = self.speed_ratio
        return round(ratio * 100) if ratio is not None else 0

    @property
    def faster_percent(self) -> int:
        """How much faster than trained, in percent."""
        ratio = self.speed_ratio
        return round((ratio - 1) * 100) if ratio is not None else 0

    @property
    def phase_end(self) -> float | None:
        """The phase at which the move is over."""
        if self.duration_s is None or self.trained_period_s <= 0:
            return None
        return self.duration_s / self.trained_period_s

    @property
    def overshoot(self) -> float | None:
        """How much phase the policy is fed past the end of its own move.

        Zero when the move ends exactly at the hand-back. Positive when the
        robot keeps pushing the phase after the move is over -- and then the
        policy is being fed phase samples it never saw in training.
        """
        if self.phase_end is None:
            return None
        return max(0.0, self.end_phase - self.phase_end)

    @property
    def direction(self) -> str:
        """Which way the two periods differ: "slower", "faster" or "same".

        The two directions are different faults, not degrees of one:

        * **slower** -- the robot drives the phase more slowly than the
          policy was trained at, so the move is still going when the
          daemon takes the controls back. It is cut off.
        * **faster** -- the robot drives the phase more quickly, so the
          move is over before the hand-back, and the daemon keeps pushing
          the phase afterwards. The move plays all the way, and then the
          policy is fed phase samples it never saw.
        """
        if self.install_period_s is None or not self.periods_differ:
            return "same"
        return "slower" if self.trained_period_s < self.install_period_s else "faster"

    @property
    def truncated(self) -> bool:
        """Does the move get cut off?"""
        return self.fraction is not None and self.fraction < 0.999

    @property
    def percent(self) -> int:
        return round((self.fraction or 0.0) * 100)


def trained_period(manifest: dict) -> float | None:
    """The phase period this run was trained with, if the manifest says.

    The publish pipeline writes it as `training.trained_period_s` -- the phase
    period the run's `params/env.yaml` recorded, read out of the `twist:`
    command block. A policy published from a bare ONNX has no run directory
    and no such key: not zero, absent. Absent means we have nothing to judge
    with, and we say nothing.
    """
    training = manifest.get("training")
    if not isinstance(training, dict):
        return None
    value = training.get("trained_period_s")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def _manifest_duration(manifest: dict) -> float | None:
    """How long the move itself lasts, as the manifest records it."""
    for block in (manifest, _command_of(manifest)[0]):
        value = block.get("duration_s")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    return None


def phase_fit(manifest: dict) -> PhaseFit | None:
    """How much of this move will actually play on a robot.

    None when the manifest does not say how it was trained -- which is most
    of the catalogue, and the right answer for all of it is to stay quiet.
    """
    trained = trained_period(manifest)
    if trained is None:
        return None

    command, _ = _command_of(manifest)
    end_phase = command.get("end_phase")
    if not (
        isinstance(end_phase, (int, float))
        and not isinstance(end_phase, bool)
        and 0 < end_phase <= 1
    ):
        end_phase = END_PHASE

    install = manifest_period(manifest)
    duration = _manifest_duration(manifest)

    # The move finishes when the phase has advanced by duration/trained; the
    # robot takes the controls back at end_phase. So the fraction of the move
    # that plays is end_phase * trained / duration.
    fraction = None
    if duration:
        fraction = min(1.0, float(end_phase) * trained / duration)

    differ = install is None or abs(trained - install) > 0.001 * install

    return PhaseFit(
        trained_period_s=trained,
        install_period_s=install,
        duration_s=duration,
        end_phase=float(end_phase),
        fraction=fraction,
        periods_differ=differ,
    )


def build_plan(
    manifest: dict,
    repo: str,
    *,
    name: str | None = None,
    period_s: float | None = None,
    slot_hint: str | None = None,
    klass: str | None = None,
) -> InstallPlan:
    """Turn a manifest into the exact sequence of commands that installs it.

    `period_s` is the ground_pick period in seconds. It comes from the
    manifest's own `command.period_s` -- the value the policy was trained
    against, and the only value that is safe to set. The daemon discards the
    manifest's copy and reads the robot's config instead, which is exactly why
    this step has to exist.

    `klass` overrides the derived class, for the case where the publisher
    recorded a different one in `eval.install_class` (or a human corrected it
    on the site).
    """
    policy_name = name or _text(manifest.get("name")) or repo.rsplit("/", 1)[-1]
    policy_name = _text(policy_name).removeprefix("microduck-")
    derived = derive_class(manifest, slot_hint)
    klass = klass if klass in ("A", "B", "C", "S") else derived

    duration = manifest.get("duration_s")
    duration = float(duration) if isinstance(duration, (int, float)) else None

    period = manifest_period(manifest) or period_s
    # The manifest's digits win. `format_number` gives the shortest string that
    # reads back as the same float, which is what an estimate needs too.
    period_text = manifest_period_text(manifest) or (format_number(period) if period else None)

    plan = InstallPlan(
        klass=klass,
        name=policy_name,
        repo=repo,
        duration_s=duration,
        period_s=period,
        period_text=period_text,
        trained_period_s=trained_period(manifest),
        servos=servo_of(manifest),
    )

    if klass == "A":
        plan.steps = [
            Step(
                n=1,
                title="装成一个独立动作",
                cmd=["sudo", "robotctl", "policy", "add", policy_name, repo],
                needs=["policy.allow_community = true"],
                check="robotctl policy list 的动作表里出现这个名字",
                on_fail="如果它说 encoding 不是 constant，那说明这个策略不是一次性的 —— "
                "真机会拒收靠标志位或进度驱动的策略。",
            )
        ]
        plan.notes.append("装成一个独立动作，和官方动作并存，不会覆盖走路策略。")
        plan.notes.append("X 键出厂是空的，可以直接绑上去。")
        if duration:
            plan.notes.append(f"动作时长约 {format_number(duration)} 秒，跑完自己回站姿。")

    elif klass == "B":
        found_slot = _slot_of(manifest, slot_hint)
        slot = found_slot or "walk"
        slot_label = SLOT_INFO.get(slot, {}).get("label", slot)
        plan.slot = slot
        plan.steps = [
            Step(
                n=1,
                title=f"装进{slot_label}槽（{slot}）",
                cmd=["sudo", "robotctl", "policy", "load", slot, repo],
                needs=["policy.allow_community = true"],
                check=f"robotctl policy list 的{slot_label}槽（{slot}）指向这个仓库",
                on_fail="装失败的话原来在跑的那个不会被顶掉 —— 加载失败时旧策略还在。",
            )
        ]
        if not found_slot:
            # Most community gaits never say which slot they belong to. The
            # daemon reads the slot off the command line, so something has to
            # be chosen -- but saying so beats pretending the manifest said
            # "walk".
            plan.notes.append(
                "**这个策略没写自己属于哪个槽** —— 清单里没有 `slot`，"
                f"仓库上也没有 `microduck-slot:` 标签。默认装进{slot_label}槽（最常见的选择）。"
                "如果它本来是别的槽，告诉我，改一下就行。"
            )
        plan.notes.append(f"装进{slot_label}槽之后，鸭子走路这件事就换成了这个策略。")
        plan.notes.append("槽里的策略拿的是手柄的实时转向指令 —— 这是它和一次性动作最大的区别。")
        # A slot policy is fed [vx, vy, yaw], but not every policy reads those
        # three numbers as a velocity: the flamingo's slots carry a posture flag
        # and a stance side instead. The manifest says so; without it the reader
        # has to work out that "推杆推上去" is what makes the duck lift a foot.
        twist_prose = _text((manifest.get("command") or {}).get("twist"))
        if twist_prose and twist_prose != DEFAULT_TWIST_PROSE:
            plan.notes.append(
                "**这三个槽对这条策略不是速度** —— 清单里对它们的说明是："
                f"「{twist_prose}」。"
            )
        plan.notes.append("这个选择写在 robotd.toml 里，重启和升级都还在。")
        if slot == "walk":
            plan.notes.append("换掉的是官方走路策略。想换回来：sudo robotctl policy reset walk")

    elif klass == "C":
        plan.slot = PHASE_SLOT
        needs_period = (
            f"policy.ground_pick_period = {period_text}"
            if period_text
            else "policy.ground_pick_period"
        )
        period_label = f"{period_text} 秒" if period_text else "<动作的周期，秒>"
        # The order is load first, period second, and it is not cosmetic.
        #
        # `robotctl policy load` writes the slot into the robot's own config
        # and swaps the running policy, but it does NOT re-read the config:
        # the period the daemon runs with stays whatever it was until
        # something reloads. So the two orders are not the same thing:
        #
        #   period first -> the download happens with the robot's own ground
        #     pick running at the community period, and if the load fails
        #     that wrong period is what is left behind
        #   load first -> the download happens with the robot's own ground
        #     pick running at its own period (nothing wrong), and a failed
        #     load leaves the robot exactly as it was
        #
        # The reload that applies the period comes last, and it re-reads the
        # file the load just wrote the slot into -- so the slot and the
        # period land in the same breath.
        plan.steps = [
            Step(
                n=1,
                title=f"装进{PHASE_SLOT_LABEL}槽（{PHASE_SLOT}）",
                cmd=["sudo", "robotctl", "policy", "load", PHASE_SLOT, repo],
                needs=["policy.allow_community = true"],
                check=f"robotctl policy list 的{PHASE_SLOT_LABEL}槽（{PHASE_SLOT}）指向这个仓库",
                on_fail="装失败的话原来在跑的那个不会被顶掉，周期也还没动 —— "
                "机器人跟装之前一模一样。先别按触发键。",
            ),
            Step(
                n=2,
                title="设动作周期",
                cmd=["sudo", "robotctl", "configure"],
                needs=[needs_period],
                check=f"sudo robotctl configure --list --json 里 policy.ground_pick_period 是 {period_label}",
                on_fail="周期没设对的话，动作会跑在跟训练时不一样的节奏上："
                "踉跄、跛行，或者摔倒。**一个看着能动但动得不对的鸭子，是失败，不是成功。**",
                manual=MANUAL_CONFIGURE,
            ),
            Step(
                n=3,
                title="确认机器人状态正常（不是 degraded）",
                cmd=["robotctl", "health"],
                needs=[],
                check="health 不报 degraded",
                on_fail="报 degraded 说明配置层被整层丢掉了 —— 看第 2 步的警告。",
            ),
        ]
        plan.notes.append(
            "进度（0 到 1）由真机自己生成，动作周期得在机器人的配置里设 —— "
            "策略的清单里写了也不算数，真机的解码器把那个字段丢掉了。"
        )
        plan.notes.append(
            "**周期在装完之后才设，这个顺序不是讲究，是有后果的。** "
            "`policy load` 写完槽就换策略，它**不重读配置** —— "
            "下载那几分钟里机器人还是按旧周期跑。反过来先设周期："
            "下载的时候机器人自己的地面动作就按新周期跑了，"
            "装失败的话那个周期还留在配置里，下一个动作接着按错的周期跑。"
            "装完再设周期，存盘的时候 robotd 会重读一次配置（电机不断电），"
            "槽和周期在这一次重读里一起生效。"
        )
        plan.notes.append(
            "**周期只能填策略清单里 command.period_s 那一个数，不要自己编也不要改。**"
        )
        plan.notes.append(
            f"同一时间只能装一个原地循环的动作：{PHASE_SLOT_LABEL}槽只有一个，装新的会盖掉旧的。"
        )
        plan.notes.append("真机只把进度推到 0.7 就交还控制权，所以动作必须在进度的 70% 处收尾站好。")
        plan.warnings = list(CONFIG_WARNINGS)

    else:  # class S
        plan.slot = POSTURE_SLOT
        plan.steps = [
            Step(
                n=1,
                title=f"装进{POSTURE_SLOT_LABEL}槽（{POSTURE_SLOT}）",
                cmd=["sudo", "robotctl", "policy", "load", "sitstand", repo],
                needs=["policy.allow_community = true"],
                check=f"robotctl policy list 的{POSTURE_SLOT_LABEL}槽（{POSTURE_SLOT}）指向这个仓库",
                on_fail="装失败的话原来在跑的那个不会被顶掉。",
            )
        ]
        plan.notes.append(
            f"坐下和站起由真机自己翻标志位驱动，只能占官方的{POSTURE_SLOT_LABEL}槽（{POSTURE_SLOT}）。"
        )
        plan.notes.append("它不能当一次性动作装 —— policy add 会拒收靠标志位驱动的策略。")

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
        plan.bind_note = f"B 键出厂就绑着{PHASE_SLOT_LABEL}。"
    else:
        plan.trigger = "robotctl robot do sit_toggle"
        plan.bind = "sudo robotctl pad bind a sit_toggle"
        plan.bind_note = "A 键出厂就绑着 sit_toggle。"

    plan.notes.append(f"触发：{plan.trigger}")
    if plan.bind:
        plan.notes.append(f"绑键：{plan.bind}")
    servo_note = SERVO_INFO.get(plan.servos, {}).get("full", plan.servos)
    plan.notes.append(
        f"这条策略是按 **{servo_note}** 训的 —— 鸭子上的关节电机跟它不一样的话，"
        f"装得上但跑出来的不是这个动作。"
    )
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
        "period_text": plan.period_text,
        "trained_period_s": plan.trained_period_s,
        "end_phase": plan.end_phase,
        "servos": plan.servos,
        "trigger": plan.trigger,
        "bind": plan.bind,
        "steps": [
            {
                "n": s.n,
                "title": s.title,
                "cmd": s.cmd,
                "shell": s.shell,
                "needs": s.needs,
                "check": s.check,
                "on_fail": s.on_fail,
                "manual": s.manual,
                "kind": s.kind,
            }
            for s in plan.steps
        ],
        "notes": plan.notes,
        "warnings": plan.warnings,
        "safety": SAFETY_NOTE,
    }
