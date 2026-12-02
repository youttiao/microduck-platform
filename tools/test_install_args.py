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

import json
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

    # 文本进，文本出 —— 一个数字都不许少。
    clean = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": "13.457143"})
    show("字符串形式的周期也收", clean.get("period_s") == "13.457143", str(clean.get("period_s")))

    # 数字进，数字出。形状跟着来，不换。
    clean_num = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": 13.457143})
    show("数字形式的周期还是数字",
         isinstance(clean_num.get("period_s"), float)
         and clean_num.get("period_s") == 13.457143,
         str(clean_num.get("period_s")))

    # 排进队列之后还是那个形状 —— 校验过的那份才是发出去的那份。
    queued = agent.queue_command("duck-1", "policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": plan.period_text})
    show("排进队列的是文本",
         queued["args"].get("period_s") == "13.457143", str(queued["args"].get("period_s")))
    show("发出去的就是 manifest 的那几个数字",
         queued["args"].get("period_s") == plan.period_text,
         f"{queued['args'].get('period_s')!r} vs {plan.period_text!r}")


def test_period_keeps_its_value() -> None:
    print("5. 周期不丢精度")
    # manifest 是 JSON —— 它的 period_s 在进站之前就已经是一个 double 了。
    # 所以「manifest 自己的数字」就是那个 double 的最短往返写法，
    # 而不是一段可以更长的十进制文本。
    raw = ('{"schema_version": 2, "model_api": 1, "obs_len": 61, "action_len": 14,'
           ' "robot": {"model": "microduck"}, "name": "pick", "kind": "episodic",'
           ' "entry_pose": "standing",'
           ' "command": {"encoding": "phase", "idle": [0, 0, 0],'
           ' "period_s": 2.718281828459045235}}')
    m = json.loads(raw)
    plan = plan_for(m)
    show("manifest 的文本是最短往返写法",
         plan.period_text == "2.718281828459045", str(plan.period_text))

    # 就算传的是一段比 double 还能多带数字的文本，真机读到的那个数也一样：
    # repr 是最短往返表示，float(repr(float(x))) 恒等于 float(x)。
    clean = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": "2.718281828459045235"})
    show("文本一个数字都没少", clean["period_s"] == "2.718281828459045235", str(clean.get("period_s")))
    show("真机读到的还是同一个 double",
         float(clean["period_s"]) == float("2.718281828459045235"),
         str(clean.get("period_s")))

    # 发的是数字就还是数字 —— 调用方的形状不是站上的东西。
    clean = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": 13.457143})
    show("发的是数字就还是数字",
         clean["period_s"] == 13.457143, str(clean.get("period_s")))


def test_the_load_comes_before_the_period() -> None:
    print("6. C 类：先装，再设周期")
    # The order is a correctness property, not a style choice.
    # `robotctl policy load` writes the slot and swaps the running policy but
    # does NOT re-read the config -- so a period written before the load is
    # not what the daemon runs with, and a failed load leaves that period
    # behind on a robot that is still running its own ground pick.
    plan = plan_for(manifest("pick", "episodic", "phase", period_s=13.457143))
    cmds = [" ".join(s.cmd) for s in plan.steps]
    titles = [s.title for s in plan.steps]

    load_at = next((i for i, c in enumerate(cmds) if "policy load" in c), None)
    period_at = next((i for i, s in enumerate(plan.steps)
                      if any("ground_pick_period" in n for n in s.needs)), None)
    show("有装策略这一步", load_at is not None, str(titles))
    show("有设周期这一步", period_at is not None, str(titles))
    show("装在设周期前面",
         load_at is not None and period_at is not None and load_at < period_at,
         str(titles))

    load_needs = plan.steps[load_at].needs if load_at is not None else []
    show("装那一步不要求周期已经设好",
         not any("ground_pick_period" in n for n in load_needs), str(load_needs))

    block = plan.block
    show("复制块里也是先装再设周期",
         "policy load ground_pick" in block
         and "robotctl configure" in block
         and block.index("policy load ground_pick") < block.index("robotctl configure"))

    # The other classes are untouched by that: one step each, no period.
    for klass, m in (("A", manifest("bow", "episodic", "constant", period_s=3.0)),
                     ("B", manifest("walk", "perpetual", "constant", slot="walk")),
                     ("S", manifest("sit", "scripted", "posture_flag"))):
        other = plan_for(m)
        show(f"{klass} 类没有周期这一步",
             not any("ground_pick_period" in n for s in other.steps for n in s.needs),
             str([s.title for s in other.steps]))


def test_the_trained_period_travels() -> None:
    print("7. 训练周期跟着命令走")
    # The agent compares the period the policy was trained at against the
    # one it is about to install, and refuses before it writes anything --
    # the daemon checks nothing, and a policy driven at a rate nobody
    # trained it for still looks like walking.
    clean = agent.check_args("policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": "13.457143", "trained_period_s": "9.42"})
    show("C 类收下训练周期", clean.get("trained_period_s") == "9.42", str(clean))

    queued = agent.queue_command("duck-1", "policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x", "class": "c",
        "period_s": "13.457143", "trained_period_s": "9.42"})
    show("排进队列的也是那一个",
         queued["args"].get("trained_period_s") == "9.42", str(queued["args"]))

    def refused(args: dict) -> bool:
        try:
            agent.check_args("policy.install", args)
        except agent.ProtocolError:
            return True
        return False

    show("别的类别带这个要被拒",
         refused({"name": "walk", "repo": "youttiao/microduck-x", "class": "b",
                  "trained_period_s": "9.42"}))
    show("不是数要被拒",
         refused({"name": "pick", "repo": "youttiao/microduck-x", "class": "c",
                  "period_s": 4.0, "trained_period_s": "nope"}))
    show("出范围要被拒",
         refused({"name": "pick", "repo": "youttiao/microduck-x", "class": "c",
                  "period_s": 4.0, "trained_period_s": 999}))


def main() -> int:
    test_slots_per_class()
    test_check_args_keeps_the_slot()
    test_check_args_refuses_the_wrong_slot()
    test_period_travels_as_written()
    test_period_keeps_its_value()
    test_the_load_comes_before_the_period()
    test_the_trained_period_travels()
    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
