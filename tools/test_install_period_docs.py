#!/usr/bin/env python3
"""The period has to be described the same way everywhere.

The site is fanatical about one number -- the phase period -- and says so in
the map, on the policy page and on the task board: take `command.period_s` out
of the manifest, copy it as it is, do not round it. The robot does not check
that number at all.

The install page was the one place that did not say it. It said:

    策略的 manifest 里写了不算数 —— 真机的解码器把那个字段丢掉了。

which reads two ways, and the reading that hurts is "the number in the
manifest does not count". It also showed `ground_pick_period = <秒>` with
nothing saying where the seconds come from, so somebody installing by hand
had to guess.

What has to be true:

  * the install page says which number to write, and says to copy it as it
    is;
  * the old wording, the one that can be read as "the manifest's number does
    not count", is gone -- the point it was making (the manifest alone does
    not configure the robot) is still there;
  * the label the install page points at is the one the policy page actually
    prints;
  * the map says the catalogue JSON can be filtered by servo, because it can.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_install_period_docs.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def main() -> int:
    with TestClient(app) as client:
        install = client.get("/install").text
        policy = client.get("/p/groundpick-flat").text
        map_text = client.get("/llms.txt").text

        print("1. 安装页说清楚这个数从哪来")
        show("安装页 -> 200", bool(install))
        show("说了 command.period_s", "command.period_s" in install)
        show("说了原样抄", "原样抄" in install)
        show("说了别圆整", "别圆整" in install)
        show("说了真机不校验", "没有校验" in install)

        print()
        print("2. 旧的歧义说法没了，但它要说的那件事还在")
        show(
            "没有「manifest 里写了不算数」这句",
            "manifest 里写了不算数" not in install,
            "还在" if "manifest 里写了不算数" in install else "",
        )
        show(
            "仍然说了 manifest 不会自动配好机器人",
            "不会自动配好机器人" in install,
        )
        show("仍然说了解码器把字段丢了", "解码器" in install)

        print()
        print("3. 安装页指的那个标签，策略页真的印着")
        show("策略页 -> 200", bool(policy))
        show(
            "策略页印着「manifest 的 command.period_s」",
            "manifest 的 command.period_s" in policy,
        )
        show("安装页提到了这个标签", "command.period_s" in install)

        print()
        print("4. 地图说清楚了目录 JSON 也能按舵机筛")
        show("地图里写了 servo=", "servo=" in map_text)
        show("地图里两个舵机都写了", "servo=xl330" in map_text and "servo=hd1910" in map_text)
        show("地图说目录 JSON 也能筛", "目录 JSON" in map_text)

        print()
        print("5. 地图里说的筛选，接口真的认")
        for query, expect in (
            ("?servo=xl330", "servo"),
            ("?servo=hd1910", "servo"),
            ("?class=C", "class"),
            ("?q=walk", "q"),
            ("?ours=1", "ours"),
            ("?tagged=1", "tagged"),
        ):
            data = client.get(f"/api/catalogue{query}").json()
            shown = data.get("filters", {}).get(expect)
            show(f"目录 JSON 认 {query}", shown not in (None, "", False), f"filters 里是 {shown!r}")

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
