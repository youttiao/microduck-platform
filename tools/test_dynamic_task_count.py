#!/usr/bin/env python3
"""The task count the site quotes must be the task count the site has.

Two places used to write the number down by hand: the agent map at
``/llms.txt`` and the training prompt. The number was right on the day it
was written and wrong the next time a task was added -- and a training
prompt that says "91 tasks" when the board has 92 sends somebody looking
for a task that is not there.

So the count is read from the board at render time. This checks that the
rendered pages agree with the board, and that the placeholder never leaks
out to a reader.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_dynamic_task_count.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, tasks  # noqa: E402
from app.main import app  # noqa: E402

failed = 0

# Any number followed by these words is a quoted count, wherever it came from.
COUNT_WORDS = r"个(?:训练)?任务"


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def quoted_count(text: str) -> list[int]:
    """Every task count written out in the text."""
    return [int(n) for n in re.findall(rf"(\d+)\s*{COUNT_WORDS}", text)]


def test_llms_txt_matches_the_board(client) -> None:
    print("1. /llms.txt 里的任务数必须是板子上的数")
    r = client.get("/llms.txt")
    show("/llms.txt -> 200", r.status_code == 200, f"got {r.status_code}")
    counts = quoted_count(r.text)
    show("文里确实写了一个任务数", bool(counts), str(counts))
    show("写的数就是板子上的数",
         bool(counts) and set(counts) == {tasks.counts()["total"]},
         f"文里 {counts}，板上 {tasks.counts()['total']}")
    show("没有漏出占位符", "{{TASK_COUNT}}" not in r.text)


def test_train_prompt_matches_the_board(client) -> None:
    print("2. 训练说明书里的任务数必须是板子上的数")
    r = client.get("/prompts/train.md")
    show("/prompts/train.md -> 200", r.status_code == 200, f"got {r.status_code}")
    counts = quoted_count(r.text)
    show("文里确实写了一个任务数", bool(counts), str(counts))
    show("写的数就是板子上的数",
         bool(counts) and set(counts) == {tasks.counts()["total"]},
         f"文里 {counts}，板上 {tasks.counts()['total']}")
    show("没有漏出占位符", "{{TASK_COUNT}}" not in r.text)


def test_every_surface_agrees(client) -> None:
    print("3. 首页卡片和 /api/prompts 得说同一个数")
    total = tasks.counts()["total"]

    r = client.get("/")
    show("首页 -> 200", r.status_code == 200, f"got {r.status_code}")
    counts = quoted_count(r.text)
    # The homepage shows more than the total: the corpus bar carries one
    # count per install class, and the prompt card carries the total again.
    # Every number on the page has to be one the board actually has.
    allowed = {total} | {n for k, n in tasks.counts().items() if k != "total"}
    show("首页说的每个数都是板子上的数",
         bool(counts) and set(counts) <= allowed,
         f"文里 {sorted(set(counts))}，板上 {sorted(allowed)}")
    show("总数在里面", total in counts, f"总数 {total}")
    show("首页没有漏出占位符", "{{TASK_COUNT}}" not in r.text)

    r = client.get("/api/prompts")
    show("/api/prompts -> 200", r.status_code == 200, f"got {r.status_code}")
    payload = r.json()
    train = next((p for p in payload["prompts"] if p["key"] == "train"), None)
    show("JSON 里有训练说明书", train is not None)
    if train:
        counts = quoted_count(train["text"])
        show("JSON 里说的数是板子上的数",
             bool(counts) and set(counts) == {total},
             f"文里 {counts}，板上 {total}")
        show("JSON 里没有漏出占位符", "{{TASK_COUNT}}" not in train["text"])


def test_the_number_is_not_written_down_anywhere() -> None:
    print("4. 源码里不能再有写死的任务数")
    root = Path(__file__).resolve().parent.parent
    sources = [root / "app" / "prompts.py", root / "app" / "main.py"]
    bad = []
    for path in sources:
        text = path.read_text(encoding="utf-8")
        # A number next to the word 任务, not inside one of the two placeholders.
        for match in re.finditer(rf"(\d+)\s*{COUNT_WORDS}", text):
            if "{" not in match.group(0):
                bad.append(f"{path.name}: {match.group(0).strip()}")
    show("prompts.py / main.py 里没有写死的任务数", not bad, "; ".join(bad[:4]))


def main() -> int:
    db.init_db()
    counts = tasks.counts()
    print(f"板子上共 {counts['total']} 个任务：{counts}")
    if not counts["total"]:
        print("板子是空的，这轮测不了。")
        return 1

    with TestClient(app) as client:
        test_llms_txt_matches_the_board(client)
        test_train_prompt_matches_the_board(client)
        test_every_surface_agrees(client)
    test_the_number_is_not_written_down_anywhere()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
