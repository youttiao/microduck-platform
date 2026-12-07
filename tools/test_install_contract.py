#!/usr/bin/env python3
"""The install prompt's field table has to match the install plan.

`/prompts/install.md` is the instruction an agent follows before it touches a
robot. Its table says `install.json` has a `class` field. It did not: the
answer was called `install_class`, so an agent that went looking for `class`
found nothing and fell back to deriving the class from the manifest -- which
is the answer the site itself calls the less reliable one (the publisher's
`eval.install_class` and a human override both beat it).

The same table lists fields without saying which level they live on. The
period is in `install.json["policy"]["period_text"]`, not at the top level;
the plan's `steps`, `same_name` and `safety` are. An agent that guesses
wrong finds nothing and has to go looking.

What has to be true:

  * every field the prompt promises exists in the plan -- at the level the
    prompt says;
  * `class` is there, and it is the same answer the catalogue gives for the
    same policy;
  * the prompt says where the fields live.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_install_contract.py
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
    with TestClient(app) as client:
        prompt = client.get("/prompts/install.md").text
        fields = promised_fields(prompt)

        print("1. 说明书说了字段在哪一层")
        show(
            "说了 policy 子对象怎么取",
            'install.json["policy"]["period_text"]' in prompt,
            "",
        )
        show(
            "顶层和 policy 里的字段分开说了",
            "顶层" in prompt and "policy` 对象里" in prompt,
            "",
        )

        # A policy that exists locally, so the plan is a real one.
        entries = [e for e in catalog.load_catalogue() if e.slug]
        if not entries:
            print("本地没有目录缓存，这轮测不了。先跑一次 refresh-catalog。")
            return 1
        entry = entries[0]
        plan = client.get(f"/api/policy/{entry.slug}/install.json").json()
        policy = plan.get("policy") or {}
        top = set(plan.keys())
        steps = plan.get("steps") or []

        print()
        print("2. 说明书承诺的字段，接口里都有")
        show("说明书确实有一张字段表", bool(fields), f"{len(fields)} 个字段")
        for field in fields:
            if field.startswith("steps[]."):
                key = field.split(".", 1)[1]
                ok = bool(steps) and all(key in step for step in steps)
                show(f"{field:18} 每一步都有", ok)
            elif field == "steps[]":
                show(f"{field:18} 顶层有，而且是个数组", "steps" in top and isinstance(steps, list))
            else:
                where = []
                if field in top:
                    where.append("顶层")
                if field in policy:
                    where.append("policy")
                show(f"{field:18} 有", bool(where), "/".join(where))

        print()
        print("3. `class` 是站点判定的那个答案")
        show("policy 里有 class", "class" in policy, str(policy.get("class")))
        show("class 和 install_class 是同一个数", policy.get("class") == policy.get("install_class"))
        catalogue = {p["slug"]: p for p in client.get("/api/catalogue?limit=200").json()["policies"]}
        row = catalogue.get(entry.slug)
        if row:
            show(
                "跟目录 JSON 里同一条的 class 一样",
                row.get("class") == policy.get("class"),
                f"目录 {row.get('class')!r}，安装计划 {policy.get('class')!r}",
            )

        print()
        print("4. 类别是 A / B / C / S 里的一个")
        show("class 在四个类别里", policy.get("class") in ("A", "B", "C", "S"), str(policy.get("class")))

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
