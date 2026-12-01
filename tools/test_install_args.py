#!/usr/bin/env python3
"""What the site tells a duck to install, and what the agent is told.

Two halves of one command, and they have to agree:

  * the SITE builds the arguments -- the class, the slot, the period
  * the SITE validates them again before they are queued (app/agent.py)

The slot is the interesting one. A gait's slot is a real choice -- walk,
stand, a kick, a roll -- and the agent's own fallback when nobody says is
"walk". So a site that leaves the slot out quietly puts a non-walking gait
into the walk slot. And a phase policy may only ever go into the phase
slot: the daemon drives a phase for that one and no other.

No server needed. Run it:

    .venv/bin/python tools/test_install_args.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent  # noqa: E402
from app.policy import build_plan  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def manifest(name: str, kind: str, encoding: str, slot: str | None = None,
             period_s: float | None = None) -> dict:
    m = {
        "schema_version": 2,
        "model_api": 1,
        "obs_len": 61,
        "action_len": 14,
        "robot": {"model": "microduck"},
        "name": name,
        "kind": kind,
        "entry_pose": "standing",
        "command": {"encoding": encoding, "idle": [0.0, 0.0, 0.0]},
    }
    if slot:
        m["slot"] = slot
    if period_s is not None:
        m["command"]["period_s"] = period_s
    return m


def plan_for(m: dict, repo: str = "youttiao/microduck-x", **kw):
    return build_plan(m, repo, **kw)


def test_slots_per_class() -> None:
    print("1. 每一类装进哪个槽")
    # A: a one-shot trick. No slot -- it is a skill, not a gait.
    plan = plan_for(manifest("bow", "episodic", "constant", period_s=3.0))
    show("A 类没有槽", plan.slot is None, str(plan.slot))

    # B: a gait. The slot is the gait's own.
    plan = plan_for(manifest("walk", "perpetual", "constant", slot="walk"))
    show("B 类用自己的槽", plan.slot == "walk", str(plan.slot))
    plan = plan_for(manifest("stand", "perpetual", "constant", slot="stand"))
    show("B 类也可以是别的槽", plan.slot == "stand", str(plan.slot))
    plan = plan_for(manifest("walk", "perpetual", "constant"))
    show("B 类没写槽 -> 走路槽", plan.slot == "walk", str(plan.slot))

    # C: a phase move. The daemon drives a phase for one slot only.
    plan = plan_for(manifest("pick", "episodic", "phase", period_s=4.0))
    show("C 类恒是 ground_pick", plan.slot == "ground_pick", str(plan.slot))

    # S: the posture policy the daemon owns.
    plan = plan_for(manifest("sit", "scripted", "posture_flag"))
    show("S 类恒是 sitstand", plan.slot == "sitstand", str(plan.slot))


def test_check_args_keeps_the_slot() -> None:
    print("2. 站上的校验不能把槽丢掉")
    clean = agent.check_args("policy.install", {
        "name": "walk", "repo": "youttiao/microduck-x", "class": "b", "slot": "stand"})
    show("B 类的槽留下来了", clean.get("slot") == "stand", str(clean))

    clean = agent.check_args("policy.install", {
        "name": "sit", "repo": "youttiao/microduck-x", "class": "s", "slot": "sitstand"})
    show("S 类的槽留下来了", clean.get("slot") == "sitstand", str(clean))

    clean = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": 4.0, "slot": "ground_pick"})
    show("C 类的槽留下来了", clean.get("slot") == "ground_pick", str(clean))

    clean = agent.check_args("policy.install", {
        "name": "bow", "repo": "youttiao/microduck-x", "class": "a"})
    show("A 类没有槽", "slot" not in clean, str(clean))


def test_check_args_refuses_the_wrong_slot() -> None:
    print("3. 错的槽要在这里就被拒")

    def refused(args: dict) -> bool:
        try:
            agent.check_args("policy.install", args)
        except agent.ProtocolError:
            return True
        return False

    base = {"name": "x", "repo": "youttiao/microduck-x"}
    show("真机没有的槽", refused({**base, "class": "b", "slot": "nose"}))
    show("相位策略不能装进别的槽",
         refused({**base, "class": "c", "period_s": 4.0, "slot": "walk"}))
    show("姿势策略不能装进别的槽",
         refused({**base, "class": "s", "slot": "walk"}))
    show("槽不是字符串", refused({**base, "class": "b", "slot": 3}))


def test_period_travels_as_written() -> None:
    print("4. 周期原样传")
    plan = plan_for(manifest("pick", "episodic", "phase", period_s=13.457143))
    show("plan 里是 manifest 的原样的数字", plan.period_text == "13.457143", str(plan.period_text))

    clean = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": "13.457143"})
    show("字符串形式的周期也收", clean.get("period_s") == 13.457143, str(clean.get("period_s")))


def main() -> int:
    test_slots_per_class()
    test_check_args_keeps_the_slot()
    test_check_args_refuses_the_wrong_slot()
    test_period_travels_as_written()
    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
