#!/usr/bin/env python3
"""The install prompt has to tell the agent how to find a policy, and how to
check that the install worked.

Two things the prompt did not say, both of which change what the agent does:

  * **How to find the policy.** The prompt opened with "GET /api/catalogue",
    the whole catalogue, before the plan -- and the catalogue is a thousand
    policies in one JSON. An agent that follows that literally spends most
    of its context on a list it did not need: it usually knows the name
    already, and when it does not, the catalogue takes `q=` and `limit=`.
    The map at /llms.txt says this (it says so in the round that added the
    catalogue's size to it); the prompt did not, and the prompt is the one
    a human pastes into their agent.

  * **What to check afterwards.** The prompt's section 5 hardcoded two
    commands -- `robotctl policy list` and `robotctl health`. Neither of
    them looks at the period, and the period is the one number the robot
    does not validate: a rounded period is a policy running at the wrong
    phase rate, and it looks fine. The plan already carries the check, in
    `verify`, with the exact digits in `expect_value`.

So: the prompt has to point at the plan's `verify`, and it has to say how to
find a policy without pulling the whole catalogue.

And the number it quotes has to be the number the catalogue has today -- so
it is filled in at render time, like the task count.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_install_find_policy.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog  # noqa: E402
from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def promised_fields(prompt: str) -> list[str]:
    """The field names of the prompt's table, in order."""
    return re.findall(r"^\| `([^`]+)` \|", prompt, re.M)


def main() -> int:
    entries = catalog.load_catalogue()
    if not entries:
        print("本地没有目录缓存，这轮测不了。先跑一次 refresh-catalog。")
        return 1

    with TestClient(app) as client:
        prompt = client.get("/prompts/install.md").text
        show("/prompts/install.md -> 200", bool(prompt))

        print()
        print("1. 说明书得教 agent 怎么找策略")
        show("先说取计划的那个接口",
             "/api/policy/install.json?policy=" in prompt)
        show("说了知道名字就不用先拉目录", "不用先拉目录" in prompt)
        show("说了目录要筛（q=）", "q=" in prompt)
        show("说了目录要限条数（limit=）", "limit=" in prompt)
        show("说了别整份拉（上下文）", "上下文" in prompt)

        print()
        print("2. 目录条数是渲染时算的，不是写死的")
        show("没有漏出占位符", "{{POLICY_COUNT}}" not in prompt)
        quoted = re.search(r"目录现在有 (\d+) 条策略", prompt)
        show("文里写了个条数", bool(quoted))
        if quoted:
            live = catalog.catalogue_status()["count"]
            show("写的数就是当下目录里的条数",
                 int(quoted.group(1)) == live,
                 f"文里 {quoted.group(1)}，目录 {live}")
        source = (Path(__file__).resolve().parent.parent / "app" / "prompts.py").read_text(
            encoding="utf-8"
        )
        show("这个数是占位符渲染出来的，不是写死的", "{{POLICY_COUNT}}" in source)

        print()
        print("3. 字段表承诺的字段，接口里都有")
        fields = promised_fields(prompt)
        show("表里有 verify", "verify" in fields, str(fields))
        show("表里有 warnings", "warnings" in fields)
        show("表里有 class_mismatch", "class_mismatch" in fields)
        plan = client.get(f"/api/policy/{entries[0].slug}/install.json").json()
        top = set(plan.keys())
        for field in ("verify", "warnings", "class_mismatch", "manifest_problems"):
            show(f"{field:20} 在顶层", field in top)

        print()
        print("4. 第 5 节得指向计划里的 verify")
        show("说了以计划里的 verify 为准", "verify" in prompt)
        show("说了 expect_value", "expect_value" in prompt)
        show("说了核对周期那个数", "period_text" in prompt)

        print()
        print("5. 计划里的 verify 真的核对了周期")
        phase = [e for e in entries if e.klass == "C"]
        show("目录里有相位类策略", bool(phase), f"{len(phase)} 条")
        checked = 0
        for entry in phase[:5]:
            plan = client.get(f"/api/policy/{entry.slug}/install.json").json()
            policy = plan.get("policy") or {}
            expect = None
            for item in plan.get("verify") or []:
                if item.get("expect") == "policy.ground_pick_period":
                    expect = item.get("expect_value")
            show(f"{entry.slug[:26]:26} expect_value == period_text",
                 expect is not None and str(expect) == str(policy.get("period_text")),
                 f"{expect!r} vs {policy.get('period_text')!r}")
            checked += 1

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
