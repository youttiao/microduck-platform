#!/usr/bin/env python3
"""The task board must not round the phase period.

The phase period is the one number on this site that goes into the robot's
config verbatim: `ground_pick_period` has no validation on the robot at all,
so a value that is not the manifest's own is a policy running at a phase rate
nobody trained it at. `app/policy.py` says so in as many words -- its
`format_number` refuses to re-format the number for exactly this reason.

The board's own copy of the period comes out of TASKS.json, which carries it
rounded to three decimals: 38.457 where the manifest says 38.457143. So the
board and the policy page were giving two different numbers for the same
thing, and the one that looked authoritative (a bare "相位周期 38.457 秒") was
the rounded one.

What has to be true:

  * for a task whose policy is published, the board shows the manifest's own
    period -- the same string the policy page and the install plan give;
  * a task that is not published has no manifest to read, so its number stays
    an estimate, and says so;
  * a number with more than three decimals never loses its tail on the board.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_task_period.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db, tasks  # noqa: E402
from app.main import app  # noqa: E402
from app.policy import manifest_period_text  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def card_for(html: str, task_id: str) -> str:
    """The block of one task card on the board."""
    marker = f'class="task__id">{task_id}</div>'
    start = html.find(marker)
    if start < 0:
        return ""
    nxt = html.find('class="task__id"', start + len(marker))
    return html[start : nxt if nxt > 0 else len(html)]


def period_in(card: str) -> str:
    """The number the card prints as the phase period, verbatim."""
    m = re.search(r"相位周期\s*≈?([0-9.]+)\s*秒", card)
    return m.group(1) if m else ""


def published_c_tasks() -> dict[str, tuple[str, str]]:
    """task_id -> (slug, the manifest's own period) for our published C policies."""
    out: dict[str, tuple[str, str]] = {}
    for entry in catalog.load_catalogue():
        if not entry.ours or entry.klass != "C" or not entry.task_id:
            continue
        text = manifest_period_text(entry.manifest)
        if text:
            out.setdefault(entry.task_id, (entry.slug, text))
    return out


def test_published_tasks_show_the_manifest_number(client: TestClient, published) -> None:
    print("1. 已发布的任务：板上写 manifest 自己的那个数")
    html = client.get("/tasks").text
    checked = 0
    for task_id, (slug, text) in sorted(published.items()):
        card = card_for(html, task_id)
        if not card:
            show(f"{task_id[:40]} 在板上找得到", False, "找不到这张卡")
            continue
        shown = period_in(card)
        show(f"{task_id[:34]:34} 板上写的是 manifest 的那个数", shown == text, f"板上 {shown!r}，manifest {text!r}")
        show(f"{task_id[:34]:34} 板上说清了它是 manifest 的数", "原样抄" in card)
        # And the plan the installer writes into the robot must be the same number.
        plan = client.get(f"/api/policy/{slug}/install.json").json()["policy"]
        show(
            f"{task_id[:34]:34} 安装计划写的也是同一个数",
            plan.get("period_text") == shown,
            f"install.json {plan.get('period_text')!r}，板上 {shown!r}",
        )
        checked += 1
    show("有已发布的 C 类任务可以查", checked > 0, f"{checked} 个")


def test_unpublished_tasks_say_it_is_an_estimate(client: TestClient, published) -> None:
    print("2. 还没发布的任务：那个数是估算，得写出来")
    html = client.get("/tasks").text
    board = tasks.board()
    pending = [
        t
        for column in board.values()
        for t in column
        if t.klass == "C" and t.ground_pick_period_s and t.task_id not in published
    ]
    show("有还没发布的 C 类任务", len(pending) > 0, f"{len(pending)} 个")
    for task in pending[:4]:
        card = card_for(html, task.task_id)
        shown = period_in(card)
        show(f"{task.task_id[:34]:34} 写的是 ≈ 估算值", shown == str(task.ground_pick_period_s), f"板上 {shown!r}")
        show(f"{task.task_id[:34]:34} 明说了是估算", "估算" in card)


def test_no_tail_is_lost(client: TestClient, published) -> None:
    print("3. 超过三位小数的数，尾巴不能丢")
    html = client.get("/tasks").text
    long_ones = [(t, txt) for t, (_, txt) in published.items() if len(txt.split(".")[-1]) > 3]
    show("确实有超过三位小数的周期", len(long_ones) > 0, f"{len(long_ones)} 个")
    for task_id, text in long_ones[:4]:
        card = card_for(html, task_id)
        show(f"{task_id[:34]:34} 尾巴还在", period_in(card) == text, f"板上 {period_in(card)!r}，manifest {text!r}")


def main() -> int:
    db.init_db()
    published = published_c_tasks()
    if not published:
        print("本地没有目录缓存，这轮测不了。先跑一次 refresh-catalog。")
        return 1
    with TestClient(app) as client:
        test_published_tasks_show_the_manifest_number(client, published)
        test_unpublished_tasks_say_it_is_an_estimate(client, published)
        test_no_tail_is_lost(client, published)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
