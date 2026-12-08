#!/usr/bin/env python3
"""The page for humans has to say how to check that the install worked.

`/install` is the page a person reads when they are putting a policy on
their own duck. It walks them through opening the community switch and
running the right command for the policy's class. It then stops.

It never says how to find out whether it worked. `robotctl policy list` and
`robotctl health` appear on the site -- in the agent prompt, in the policy
page's install panel -- but not once on this page. So the human who just
typed the command has no idea whether the policy landed, and a machine whose
config layer was silently dropped looks exactly like one where everything
went fine.

The period is worse. The page says, twice and in detail, that the period is
never validated by the robot and that one wrong digit makes the duck run at
the wrong phase rate. Then it never says how to look at the number you just
wrote. The plan the site hands out already knows it (`verify`), and the
agent prompt says to use it; the page should say the same thing.

And the template's own tags have to match: `<h2>` closed with `</h3>` is
what a parser has to guess about.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_install_verify.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
INSTALL_HTML = ROOT / "app" / "templates" / "install.html"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def main() -> int:
    with TestClient(app) as client:
        r = client.get("/install")
        show("/install -> 200", r.status_code == 200, f"got {r.status_code}")
        html = r.text

        print()
        print("1. 装完得教人怎么验")
        show("说了 robotctl policy list", "robotctl policy list" in html)
        show("说了 robotctl health", "robotctl health" in html)
        show("说了两条都过了才算装好", "算装好" in html)
        show("说了 degraded 的后果", "degraded" in html)

        print()
        print("2. 周期得教人怎么核对")
        show("说了 configure --list --json", "robotctl configure --list --json" in html)
        show("点了 ground_pick_period 这个键", "ground_pick_period" in html)
        show("说要一个字符不差", "一个字符不差" in html)
        show("点了策略页上那个数", "动作周期" in html)

        print()
        print("3. 跟给 agent 的说明书说同一件事")
        prompt = client.get("/prompts/install.md").text
        for command in ("robotctl policy list", "robotctl health"):
            show(f"{command:<22} 两边都有",
                 command in html and command in prompt)

        print()
        print("4. 模板自己的标签得对得上")
        source = INSTALL_HTML.read_text(encoding="utf-8")
        mismatched = re.findall(r"<h2>[^<]*</h3>", source)
        show("没有 <h2> 用 </h3> 收尾", not mismatched, " ".join(mismatched[:2]))
        opens = len(re.findall(r"<h2\b", source))
        closes = len(re.findall(r"</h2>", source))
        show("h2 开闭配平", opens == closes, f"{opens} 开 / {closes} 闭")

        # The page must still be a page: one h1, and the steps are still h2.
        headings = re.findall(r"<h([1-4])\b", html)
        show("页面只有一个 h1", headings.count("1") == 1, str(headings.count("1")))
        show("步骤标题还是 h2", headings.count("2") >= 5, str(headings.count("2")))

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
