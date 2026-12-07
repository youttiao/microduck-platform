#!/usr/bin/env python3
"""The task board must not print a link that opens an error page.

The board used to print "先看看模拟" for every task that had no published
policy yet, on the assumption that the simulator would have a render for it.
It does not: the simulator serves the policies that have been published, and a
training task id is not one of those. Every one of those links was a 404 -- a
JSON error page where the visitor expected a video. (On the live site that was
77 dead links out of 77 such cards.)

The board now asks the simulator what it has, and only prints a link for an id
the simulator knows. This checks that, in the app itself:

  * the simulator has the id  -> the card links to the render;
  * the simulator has not     -> the card says 尚无预览 and links nowhere;
  * there is no simulator     -> the same;
  * every link on the board points at an id the simulator has.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_task_sim_links.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, sim, tasks  # noqa: E402
from app.main import app  # noqa: E402

PUBLIC_SIM = "https://microduck.20231114.xyz/sim"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def sim_links(html: str) -> list[str]:
    """Every link on the page that points at a simulator render."""
    return re.findall(r'href="([^"]*/render/[^"]+)"', html)


def rendered_ids(html: str) -> list[str]:
    """The ids the board links to."""
    return [href.rsplit("/", 1)[-1][:-4] for href in sim_links(html)]


def fake_ids(ids):
    """Stand in for the simulator's own list."""

    def policy_ids(timeout=None):
        return list(ids)

    return policy_ids


def main() -> int:
    db.init_db()

    board = tasks.board()
    every = [t for column in board.values() for t in column]
    show("任务板上有任务", bool(every), f"{len(every)} 个")

    # The tasks whose cards reach the "先看看模拟" branch: no policy of ours,
    # and nobody else's either.
    free = [
        t.task_id
        for t in every
        if not tasks.published_for(t.task_id) and not tasks.community_for(t.task_id)
    ]
    show("有任务没有已发布的策略", bool(free), f"{len(free)} 个")

    saved = {
        "policy_ids": sim.policy_ids,
        "measure_live_rate": sim.measure_live_rate,
        "probe_slow": sim.probe_slow,
        "SIM_URL": sim.SIM_URL,
        "SIM_INTERNAL_URL": sim.SIM_INTERNAL_URL,
    }

    try:
        # The background thread that measures the live stream must not go out
        # to the real simulator while the test is pretending.
        sim.measure_live_rate = lambda *a, **k: None
        sim.probe_slow = lambda *a, **k: False

        print()
        print("1. 模拟器有这条，板上就有链接")
        sim.SIM_URL = PUBLIC_SIM
        sim.SIM_INTERNAL_URL = PUBLIC_SIM
        sim.policy_ids = fake_ids(free[:1])
        sim.forget_known()
        with TestClient(app) as client:
            html = client.get("/tasks").text
        ids = rendered_ids(html)
        show("板上正好一条模拟链接", len(ids) == 1, f"{len(ids)} 条")
        show(
            "链接指的就是模拟器有的那条",
            ids == free[:1],
            f"板上 {ids}，模拟器 {free[:1]}",
        )
        show(
            "链接是模拟器的 render 地址",
            all(h.startswith(PUBLIC_SIM + "/render/") for h in sim_links(html)),
            "; ".join(sim_links(html)[:2]),
        )
        show("链接上写的是先看看模拟", "先看看模拟" in html)

        print()
        print("2. 模拟器没有这条，板上就不能有链接")
        sim.policy_ids = fake_ids(set())
        sim.forget_known()
        with TestClient(app) as client:
            html = client.get("/tasks").text
        show("板上没有模拟链接", not sim_links(html), "; ".join(sim_links(html)[:3]))
        show("卡片改口说尚无预览", "尚无预览" in html)
        show("没有空 href 的链接", 'href=""' not in html)

        print()
        print("3. 没有模拟器的时候，也不能有链接")
        sim.SIM_URL = ""
        sim.SIM_INTERNAL_URL = ""
        sim.forget_known()
        with TestClient(app) as client:
            html = client.get("/tasks").text
        show("板上没有模拟链接", not sim_links(html), "; ".join(sim_links(html)[:3]))

        print()
        print("4. 板上每一条模拟链接，模拟器都得有")
        sim.SIM_URL = PUBLIC_SIM
        sim.SIM_INTERNAL_URL = PUBLIC_SIM
        sim.policy_ids = fake_ids(set(free))
        sim.forget_known()
        with TestClient(app) as client:
            html = client.get("/tasks").text
        ids = rendered_ids(html)
        show("有链接", bool(ids), f"{len(ids)} 条")
        show(
            "每一条都在模拟器的清单里",
            set(ids) <= set(free),
            "; ".join(sorted(set(ids) - set(free))[:3]),
        )
        show("链接没有重复", len(ids) == len(set(ids)), f"{len(ids)} 条")
    finally:
        sim.policy_ids = saved["policy_ids"]
        sim.measure_live_rate = saved["measure_live_rate"]
        sim.probe_slow = saved["probe_slow"]
        sim.SIM_URL = saved["SIM_URL"]
        sim.SIM_INTERNAL_URL = saved["SIM_INTERNAL_URL"]
        sim.forget_known()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
