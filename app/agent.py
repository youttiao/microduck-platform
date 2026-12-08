"""The website half of the robot-agent protocol.

The agent runs **on the robot**. It dials out to this site over HTTPS and
long-polls for work; it never opens a listening port, and this site never holds
a machine credential -- only a bearer token that reaches one robot.

The protocol is specified in `microduck-agent/docs/protocol.md`. This module is
the server side of it: token verification, the command queue, nonces, rate
limits, and the audit trail.

Three rules shape everything here:

* **A command is a physical event.** It carries a nonce that is never reused
  and an expiry, and the agent keeps its own memory of the last 256 nonces it
  ran. The site's memory is the front, the agent's is the backstop.
* **The site never arms the robot.** Arming is a local window on the robot,
  written by the owner's own shell. The site can *see* whether a duck is
  armed; it cannot extend or create that window, and there is no op for it.
* **No continuous motion.** There is no op for `robot.move`. The upstream
  permission tables refuse it on every route a browser could take, and
  `robotctl` has no continuous-move command at all -- so an agent that only
  shells out to `robotctl` cannot drive the duck even in principle.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any

from .config import (
    AGENT_COMMAND_MAX_SKEW_S,
    AGENT_COMMAND_TTL_S,
    AGENT_HEARTBEAT_INTERVAL_S,
    AGENT_HEARTBEAT_TIMEOUT_S,
    AGENT_POLL_HOLD_S,
    HF_OWNER,
)
from .policy import PHASE_SLOT, POSTURE_SLOT, SLOTS

# The ops the agent knows, and the tier each one is in.
#
#   read     -- answerable at any time
#   prepare  -- changes what the robot will do later, but does not move it
#   actuate  -- makes it move NOW, and is refused unless the robot is armed
#
# The tier decides the rate limit and whether the site may send it at all.
OPS: dict[str, str] = {
    "health": "read",
    "version": "read",
    "policy.list": "read",
    "policy.search": "read",
    "policy.check": "read",
    "config.list": "read",
    "logs.tail": "read",
    "policy.install": "prepare",
    "policy.remove": "prepare",
    "pad.bind": "prepare",
    "skill.do": "actuate",
}

# Per robot, per minute.
RATE_LIMITS: dict[str, int] = {
    "read": 60,
    "prepare": 10,
    "actuate": 6,
}

# What the agent may be asked to do per minute (the inbound side).
INBOUND_LIMITS: dict[str, int] = {
    "poll": 120,
    "heartbeat": 20,
}

# The gamepad buttons upstream binds.
PAD_BUTTONS = ("a", "b", "x", "y", "lb", "rb")

# Names we are willing to hand to `robotctl` as an argv element. It ends up on
# the robot's command line, so it is restricted to characters that cannot be
# anything but a name.
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")

# The range the agent range-checks the phase period against before writing it.
PERIOD_MIN_S = 0.5
PERIOD_MAX_S = 60.0


class ProtocolError(Exception):
    """A refusal, with the code the protocol says to answer with."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


# --------------------------------------------------------------------------- tokens


def new_token() -> str:
    """A fresh bearer token. It reaches exactly one robot."""
    return "mdk_" + secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    """The hash we store. The token itself is shown once and never again."""
    return hashlib.sha256(token.encode()).hexdigest()


def token_matches(token: str, stored_hash: str) -> bool:
    """Constant-time comparison -- the token is a credential."""
    return hmac.compare_digest(token_hash(token), stored_hash)


def new_agent_id() -> str:
    return "agt_" + secrets.token_hex(8)


def new_command_id() -> str:
    return "cmd_" + time.strftime("%y%m%d%H%M%S") + secrets.token_hex(4)


def new_nonce() -> str:
    """A nonce. Never reused, not even after the command it belonged to."""
    return secrets.token_hex(16)


# --------------------------------------------------------------------------- argument checking


def period_text(raw: Any) -> Any:
    """The period, as the text it should travel as.

    The number the robot is configured with is the number the policy was
    trained at, and NOTHING on the robot checks it: a value that lost a
    digit on the way runs the policy at the wrong phase speed -- and it
    still looks like walking, so nothing says otherwise.

    So the text is kept. When the caller sent text, that text travels,
    digit for digit; when the caller sent a number, it stays a number.
    """
    if isinstance(raw, str):
        return raw.strip()
    return raw


def check_args(op: str, args: dict) -> dict:
    """Validate one command's arguments.

    The agent validates them too. Validating here as well is not redundancy
    for its own sake: the site is the thing that hands the agent work, and a
    command that names a repository or a skill is a command that ends up on
    somebody's robot's command line.
    """
    tier = OPS.get(op)
    if tier is None:
        raise ProtocolError("unknown_op", f"不认识的 op：{op}")

    if not isinstance(args, dict):
        raise ProtocolError("bad_args", "args 必须是一个对象。")

    def need_str(key: str, pattern: re.Pattern, what: str) -> str:
        value = args.get(key)
        if not isinstance(value, str) or not pattern.match(value):
            raise ProtocolError("bad_args", f"{what} 不对：{key}={value!r}")
        return value

    clean: dict[str, Any] = {}

    def as_float(value: Any) -> float | None:
        """A number, whether it arrived as one or as the text of one."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return None
        return None

    if op == "policy.search":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 64:
            raise ProtocolError("bad_args", "policy.search 需要一个不太长的 query。")
        clean["query"] = query.strip()
        return clean

    if op == "logs.tail":
        lines = as_float(args.get("lines", 200))
        if lines is None or not lines.is_integer() or not 1 <= lines <= 1000:
            raise ProtocolError("bad_args", "logs.tail 的 lines 要是 1–1000。")
        clean["lines"] = int(lines)
        return clean

    if op == "policy.install":
        name = need_str("name", NAME_RE, "策略名")
        repo = need_str("repo", REPO_RE, "仓库")
        klass = args.get("class")
        if not isinstance(klass, str) or klass.strip().lower() not in ("a", "b", "c", "s"):
            raise ProtocolError("bad_args", f"安装类别不对：{klass!r}")
        klass = klass.strip().lower()
        clean["name"] = name
        clean["repo"] = repo
        clean["class"] = klass

        # `trained_period_s` is a phase-policy thing -- the period the policy
        # was trained at, which only a phase policy has. A command that
        # carries it for another class is a command whose arguments do not
        # mean what they say.
        if args.get("trained_period_s") is not None and klass != "c":
            raise ProtocolError(
                "bad_args",
                "trained_period_s 只有原地循环那类策略才有 —— 别的类别带这个会被拒。",
            )

        # The slot, when there is one. The agent decides the same thing on
        # its own side, but the site is what fills this in, and a command
        # that names a slot the robot does not have is a command that ends
        # up on somebody's robot's command line.
        slot = args.get("slot")
        if slot is not None:
            if not isinstance(slot, str) or not slot.strip():
                raise ProtocolError("bad_args", "slot 不对。")
            slot = slot.strip()
            if slot not in SLOTS:
                raise ProtocolError("bad_args", f"真机没有这个槽：{slot!r}")

        if klass == "c":
            raw_period = args.get("period_s")
            period = as_float(raw_period)
            if period is None:
                raise ProtocolError(
                    "bad_args",
                    "class c 的安装必须带 period_s —— 真机自己不会从 manifest 里读那个数。",
                )
            if not PERIOD_MIN_S <= period <= PERIOD_MAX_S:
                raise ProtocolError(
                    "bad_args",
                    f"period_s 超出范围（{PERIOD_MIN_S}–{PERIOD_MAX_S} 秒）：{period}",
                )
            clean["period_s"] = period_text(raw_period)

            # The period the policy was TRAINED at, when the manifest says.
            # The site has it (the publish pipeline writes it into the
            # manifest) and the agent compares it against the period it is
            # about to install: a mismatch is a policy the robot would drive
            # at a rate nobody trained it for, and the daemon checks
            # nothing. Sending it gives the agent one more gate, at the
            # robot itself, before anything is written.
            trained = args.get("trained_period_s")
            if trained is not None:
                value = as_float(trained)
                if value is None or not PERIOD_MIN_S <= value <= PERIOD_MAX_S:
                    raise ProtocolError(
                        "bad_args",
                        f"trained_period_s 不对：{trained!r}",
                    )
                clean["trained_period_s"] = period_text(trained)

            if slot is not None and slot != PHASE_SLOT:
                raise ProtocolError(
                    "bad_args",
                    f"原地循环的策略只能装进 {PHASE_SLOT} 槽，不能装进 {slot} 槽 —— "
                    "真机只给那一个槽发进度。",
                )
            clean["slot"] = slot or PHASE_SLOT
        elif klass == "s":
            # The posture policy lives in the one slot the daemon owns.
            if slot is not None and slot != POSTURE_SLOT:
                raise ProtocolError(
                    "bad_args",
                    f"姿势策略只能装进 {POSTURE_SLOT} 槽，不能装进 {slot} 槽。",
                )
            clean["slot"] = slot or POSTURE_SLOT
        elif klass == "b":
            # A gait's slot is a real choice -- walk, stand, a kick, a roll.
            # The agent's own fallback is "walk", so saying nothing here
            # would quietly put a non-walking gait into the walk slot.
            if slot:
                clean["slot"] = slot
        return clean

    if op == "policy.remove":
        clean["name"] = need_str("name", NAME_RE, "策略名")
        return clean

    if op == "pad.bind":
        button = args.get("button")
        if not isinstance(button, str) or button.strip().lower() not in PAD_BUTTONS:
            raise ProtocolError("bad_args", f"按键不对：{button!r}")
        clean["button"] = button.strip().lower()
        clean["skill"] = need_str("skill", NAME_RE, "技能名")
        return clean

    if op == "skill.do":
        clean["name"] = need_str("name", NAME_RE, "技能名")
        return clean

    return clean


def check_repo_owner(repo: str) -> None:
    """Only our own repositories may be installed by this site.

    The catalogue is what this site publishes and what it vouches for. An
    open proxy that will install any repository on a stranger's duck is not
    what this site is for.
    """
    owner = repo.split("/", 1)[0]
    if owner != HF_OWNER:
        raise ProtocolError(
            "bad_args",
            f"这个站只装自己目录里的策略（{HF_OWNER}/…），不是 {owner} 的。",
        )


# --------------------------------------------------------------------------- rate limits


class RateLimiter:
    """A sliding window per (subject, bucket), in memory.

    One uvicorn worker, so one process is the whole story. A restart clears
    the windows, which makes the limit weaker for a moment after a restart --
    never stronger, and never wrong in the direction of letting more through
    than the agent's own copy of the same limit allows.
    """

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], list[float]] = {}

    def allow(self, subject: str, bucket: str, limit: int, now: float | None = None) -> bool:
        stamp = now if now is not None else time.time()
        key = (subject, bucket)
        window = [t for t in self._hits.get(key, []) if stamp - t < 60.0]
        if len(window) >= limit:
            self._hits[key] = window
            return False
        window.append(stamp)
        self._hits[key] = window
        return True

    def reset(self) -> None:
        self._hits.clear()


limiter = RateLimiter()


# --------------------------------------------------------------------------- commands


def queue_command(robot_id: str, op: str, args: dict) -> dict:
    """Put a command on a robot's queue.

    The nonce is minted here and never again: `command.nonce` is UNIQUE, so a
    nonce that has been spent cannot come back, even if the result never
    arrives.
    """
    tier = OPS.get(op)
    if tier is None:
        raise ProtocolError("unknown_op", f"不认识的 op：{op}")

    clean = check_args(op, args)
    if op == "policy.install":
        check_repo_owner(clean["repo"])

    stamp = time.time()
    command = {
        "command_id": new_command_id(),
        "robot_id": robot_id,
        "op": op,
        "args": clean,
        "nonce": new_nonce(),
        "tier": tier,
        "issued_at": stamp,
        "expires_at": stamp + AGENT_COMMAND_TTL_S,
        "created_at": stamp,
    }
    return command


def envelope(command: dict) -> dict:
    """The wire shape of a command."""
    return {
        "id": command["command_id"],
        "op": command["op"],
        "args": command["args"],
        "issued_at": int(command["issued_at"]),
        "expires_at": int(command["expires_at"]),
        "nonce": command["nonce"],
    }


def register_response(agent_id: str) -> dict:
    return {
        "agent_id": agent_id,
        "poll_url": "/api/agent/v1/poll",
        "heartbeat_interval_s": AGENT_HEARTBEAT_INTERVAL_S,
        "command_max_skew_s": AGENT_COMMAND_MAX_SKEW_S,
    }


def online(robot: dict, now: float | None = None) -> bool:
    """A duck is offline when no heartbeat has landed -- not when a poll fails.

    The agent polls constantly; heartbeats are what say the robot is alive.
    """
    stamp = now if now is not None else time.time()
    last = robot.get("last_heartbeat")
    if not last:
        return False
    return stamp - float(last) <= AGENT_HEARTBEAT_TIMEOUT_S


def armed(robot: dict, now: float | None = None) -> bool:
    """Whether the robot's owner has armed it, as far as we last heard."""
    stamp = now if now is not None else time.time()
    until = robot.get("armed_until")
    if not until:
        return False
    return float(until) > stamp


def describe_robot(robot: dict, now: float | None = None) -> dict:
    """What the owner's page shows about one duck."""
    stamp = now if now is not None else time.time()
    health = robot.get("health")
    policies = robot.get("policies")
    try:
        health = json.loads(health) if health else None
    except (TypeError, ValueError):
        health = {"raw": health}
    try:
        policies = json.loads(policies) if policies else []
    except (TypeError, ValueError):
        policies = []
    return {
        "robot_id": robot["robot_id"],
        "name": robot.get("name") or robot["robot_id"],
        "agent_id": robot.get("agent_id"),
        "revoked": bool(robot.get("revoked")),
        "online": online(robot, stamp),
        "last_heartbeat": robot.get("last_heartbeat"),
        "last_seen": robot.get("last_seen"),
        "armed": armed(robot, stamp),
        "armed_until": robot.get("armed_until"),
        "health": health,
        "policies": policies,
    }
