#!/usr/bin/env python3
"""The provenance table has to be readable by a screen reader.

A table of "label / value" rows looks right to the eye: the left column says
what the right column is. A screen reader does not see columns. It reads the
left cell as a bare word -- "训练任务" -- and then the value, with nothing
tying the two together, so it says the label and the value as two unrelated
pieces of text.

`scope="row"` is what says "this cell is the header of the row it sits in",
and a `<caption>` is what gives the table a name to announce, instead of
"table, two columns, eleven rows".

There are two copies of this table: the policy page's provenance table (on
every policy page there is) and the owner's command history. Both have to
carry it.

The caption is hidden from sight on purpose (`sr-only`): the table already
has a heading of its own right above it ("它是怎么来的"), and a visible
caption would say the same thing twice.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_policy_table_a11y.py
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# The owner pages only exist when this is set, and it is read at import.
os.environ.setdefault("OWNER_TOKEN", "owner-table-a11y-test-token")

from fastapi.testclient import TestClient  # noqa: E402

from app import agent, catalog, db  # noqa: E402
from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def table_of(html: str) -> str:
    """The first provenance table in the page."""
    m = re.search(r'<table class="prov">.*?</table>', html, re.S)
    return m.group(0) if m else ""


def check_table(label: str, table: str) -> None:
    print(f"   {label}")
    show("表在", bool(table))
    if not table:
        return

    caption = re.search(r"<caption[^>]*>(.*?)</caption>", table, re.S)
    show("有 caption（表有个名字可以念）", bool(caption))
    if caption:
        show("caption 有内容", bool(caption.group(1).strip()),
             repr(caption.group(1).strip()[:30]))
        show("caption 是视觉隐藏的（sr-only，页面看起来没变）",
             "sr-only" in caption.group(0))
        show("caption 在表的最前面",
             table.index("<caption") < table.index("<tr"))

    headers = re.findall(r"<th\b[^>]*>", table)
    show("表里有表头", bool(headers), f"{len(headers)} 个")
    without = [h for h in headers if "scope=" not in h]
    show("每个表头都说了自己是哪一行的表头（scope=\"row\"）",
         not without, " ".join(without[:3]))

    # The table must still be a table with the same rows -- scope is a
    # semantic attribute, it cannot change what the page shows.
    rows = re.findall(r"<tr\b", table)
    cells = re.findall(r"<td\b", table)
    show("表格结构没被动过（还有 tr 和 td）", bool(rows) and bool(cells),
         f"{len(rows)} 行 / {len(cells)} 个值")


def main() -> int:
    db.init_db()

    entries = catalog.load_catalogue()
    if not entries:
        print("本地没有目录缓存，这轮测不了。先跑一次 refresh-catalog。")
        return 1
    entry = entries[0]

    with TestClient(app) as client:
        print("1. 策略页的来源表")
        r = client.get(f"/p/{entry.slug}")
        show(f"/p/{entry.slug} -> 200", r.status_code == 200, f"got {r.status_code}")
        check_table("策略页", table_of(r.text))

        print()
        print("2. 车主页的命令历史表")
        robot_id = "owner-table-a11y-test"
        db.robot_put(robot_id, "hash-owner-table-a11y", name="表格测试鸭")
        command = agent.queue_command(robot_id, "policy.install", {
            "name": "pick", "repo": "youttiao/microduck-x",
            "class": "c", "period_s": "13.457143",
        })
        db.command_insert(command)
        db.command_set_result(command["command_id"], "ok", {
            "status": "ok", "exit_code": 0, "stdout": "", "stderr": "",
        }, "装好了。")
        login = client.post("/owner/login",
                            data={"token": "owner-table-a11y-test-token"},
                            follow_redirects=False)
        show("登录 -> 303", login.status_code == 303, f"got {login.status_code}")
        r = client.get("/owner/ducks")
        show("车主页 -> 200", r.status_code == 200, f"got {r.status_code}")
        check_table("车主页", table_of(r.text))

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
