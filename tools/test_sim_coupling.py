#!/usr/bin/env python3
"""Check the coupling to the simulator -- the part that can lie.

Every one of these is a case where the site would say something false:

  * a <video> pointing at a 503 is a black box with no explanation
  * a cut-short preview that did not fall proves nothing, and a page that
    says "it did not fall" is making a claim the machine cannot support
  * "fell over" is the trunk's ORIENTATION, not its height -- a duck that
    sits down on purpose has a low trunk and is not fallen over
  * the renderer version is a plain string; it is compared whole, and two
    builds of the same renderer must not look like two different renderers

No server needed: these are pure functions. Run it:

    .venv/bin/python tools/test_sim_coupling.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import sim  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def test_preview_state() -> None:
    print("1. 有没有可播的片段")
    live = {"preview_available": True, "preview_source": "published"}
    state = sim.preview_state(None, live)
    show("模拟器说有片段 -> 有", state["available"] is True)
    show("说的是哪来的", state["source"] == "published")
    show("页面上会说清楚不是真机", "不是真机" in state["text"], state["text"])

    live = {"preview_available": False, "preview_source": "none"}
    state = sim.preview_state(None, live)
    show("模拟器说没有 -> 没有", state["available"] is False)
    show("页面上会解释为什么没有", "还没有发布" in state["text"] or "不现场渲染" in state["text"], state["text"])

    # The manifest's snapshot may not carry the key at all -- the simulator
    # is the one that knows what is in its own stock, so its answer wins.
    state = sim.preview_state(
        {"preview_available": False},
        {"preview_available": True, "preview_source": "published"},
    )
    show("模拟器的答案压过 manifest 里的旧快照", state["available"] is True)

    state = sim.preview_state(None, None)
    show("谁都没说 -> 不知道（不是「有」）", state["available"] is None)

    # Only the manifest knows (the simulator is down).
    state = sim.preview_state({"preview_available": True, "preview_source": "published"}, None)
    show("只有 manifest 说了也算", state["available"] is True)


def test_truncated() -> None:
    print("2. 预览被时间上限截断")
    show("没截断 -> 没有话说", sim.truncated_state({"fell_over": False}) is None)
    show("没截断 -> 没有话说（连键都没有）", sim.truncated_state({}) is None)

    cut = sim.truncated_state({"truncated": True, "fell_over": False})
    show("截断了 -> 有话说", cut is not None)
    show("说清楚是机器慢，不是策略的问题", "这台机器慢" in cut["text"], cut["text"])
    show("没摔说明不了什么", "说明不了" in cut["text"], cut["text"])

    cut = sim.truncated_state({"truncated": True, "fell_over": True})
    show("摔了就摔了，不用再加一句「说明不了什么」", "说明不了" not in cut["text"], cut["text"])


def test_freshness() -> None:
    print("3. 渲染器版本")
    # health() refuses to answer when no simulator is configured, and the
    # cached copy is what these checks read.
    sim.SIM_URL = "http://127.0.0.1:9"
    sim._health_cache["data"] = {"renderer_version": "2"}
    sim._health_cache["at"] = time.monotonic()

    fresh = sim.freshness({"renderer_version": "2"})
    show("一样 -> 不多嘴", fresh["state"] == "current", str(fresh))

    stale = sim.freshness({"renderer_version": "1"})
    show("不一样 -> 说这是旧渲染器出的", stale["state"] == "stale", str(stale))
    show("旧渲染器的消息里带两个版本", "1" in stale["text"] and "2" in stale["text"], stale["text"])

    unknown = sim.freshness({"duration_s": 9.4})
    show("报告里没有这个键 -> 未知（不是「新鲜」）", unknown["state"] == "unknown", str(unknown))

    # The old key was one string with the build in it: "1@42f4768" on a git
    # checkout, "1" on a tar deployment. The version is now its own key, and
    # it is compared WHOLE -- never split at "@". So a legacy snapshot and
    # the current renderer are different strings, and the site says so.
    legacy = sim.freshness({"renderer_version": "1@42f4768"})
    show("老格式（带 @）不拆开比", legacy["state"] == "stale", str(legacy))


def test_live_state() -> None:
    print("4. 实时流在不在")
    sim._live_rate_cache["state"] = "unknown"
    sim._live_rate_cache["fps"] = None
    show("还没量过 -> 不给链接", sim.live_available() is False)

    sim._live_rate_cache["state"] = "ok"
    sim._live_rate_cache["fps"] = 0.15
    show("量过了 -> 给链接", sim.live_available() is True)
    show("速度照实说", "0.15" in sim.live_rate_text(), sim.live_rate_text())

    sim._live_rate_cache["state"] = "unavailable"
    sim._live_rate_cache["fps"] = None
    show("模拟器拒了 -> 不给链接", sim.live_available() is False)
    show("页面上不假装有", sim.live_rate_text() == "这台服务器不提供实时流。", sim.live_rate_text())


def test_phase_direction() -> None:
    print("5. 相位的方向不能反")
    over = sim.phase_check({"motion_completes_at_phi": 1.0, "end_phase": 0.7})
    show("动作超过交还点 -> 会被掐断", over["fits"] is False, over["text"])
    under = sim.phase_check({"motion_completes_at_phi": 0.4, "end_phase": 0.7})
    show("动作在交还点之前播完 -> 装得下", under["fits"] is True, under["text"])


def test_slow_url() -> None:
    print("6. 慢动作片段的地址")
    sim.SIM_URL = "https://microduck.20231114.xyz/sim"
    sim.SIM_INTERNAL_URL = "http://127.0.0.1:8791"
    url = sim.slow_url("cmu43-walk", "youttiao/microduck-cmu43-walk")
    show("给访客的是公网地址", (url or "").startswith("https://microduck.20231114.xyz/sim/"), str(url))
    show("绝不是内网地址", "127.0.0.1" not in (url or ""), str(url))
    show("路径是 /slow/", "/slow/" in (url or ""), str(url))

    sim.SIM_URL = ""
    show("没配模拟器就没有地址", sim.slow_url("x", "y") is None)
    sim.SIM_URL = "https://microduck.20231114.xyz/sim"


def main() -> int:
    test_preview_state()
    test_truncated()
    test_freshness()
    test_live_state()
    test_phase_direction()
    test_slow_url()
    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
