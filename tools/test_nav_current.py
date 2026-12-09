#!/usr/bin/env python3
"""The nav has to point at the page you are on -- and only at that one.

`aria-current="page"` says "this link is the page you are looking at", and
the stylesheet draws it: the current item gets the yellow underline. On a 404
that underline was on "catalogue", so the page said, in two ways at once,
that the reader was on the catalogue -- when they were on an address that
does not exist.

The 404 is the case that matters most: it is the page a reader lands on after
following a stale link, and telling them where they are not is the one thing
it must not do.

    .venv/bin/python tools/test_nav_current.py
"""
from __future__ import annotations

import re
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


def nav_block(html: str) -> str:
    """The three links in the nav -- nothing else on the page."""
    m = re.search(r'<div class="nav__links">(.*?)</div>', html, re.S)
    return m.group(1) if m else ""


def test_the_nav_points_at_the_page_you_are_on(client) -> None:
    print("1. 真实页面：导航要标出当前页")
    cases = [
        ("/", "/", "目录"),
        ("/motions", "/motions", "动作库"),
        ("/tasks", "/tasks", "训练任务板"),
        ("/install", "/install", "怎么装"),
    ]
    for path, href, label in cases:
        r = client.get(path)
        show(f"{path} -> 200", r.status_code == 200, f"got {r.status_code}")
        show(f"{path} 的「{label}」标成当前页",
             f'href="{href}" aria-current="page"' in r.text)
        block = nav_block(r.text)
        show(f"{path} 的导航只标了一项",
             block.count('aria-current="page"') == 1,
             f"{block.count('aria-current=\"page\"')} 项")


def test_a_policy_page_points_back_at_the_catalogue(client) -> None:
    print("2. 策略页是目录的子页，标在「目录」上")
    r = client.get("/api/catalogue?limit=1")
    slug = r.json()["policies"][0]["slug"]
    page = client.get(f"/p/{slug}")
    show(f"/p/{slug} -> 200", page.status_code == 200, f"got {page.status_code}")
    show("「目录」标成当前页", 'href="/" aria-current="page"' in page.text)


def test_a_dead_end_points_at_nothing(client) -> None:
    print("3. 404：导航一个都不能标")
    cases = [
        ("/p/definitely-not-a-policy-xyz", "不存在的策略"),
        ("/definitely-not-a-page-xyz", "不存在的路径"),
        ("/owner/login", "车主入口（没配 OWNER_TOKEN 时这一页不存在）"),
    ]
    for path, label in cases:
        r = client.get(path)
        show(f"{path} ({label}) -> 404", r.status_code == 404, f"got {r.status_code}")
        block = nav_block(r.text)
        show(f"{path} 的导航里没有 aria-current",
             "aria-current" not in block, block.strip()[:120])
        show(f"{path} 整页里也没有 aria-current=\"page\"",
             'aria-current="page"' not in r.text)


def main() -> int:
    client = TestClient(app)
    test_the_nav_points_at_the_page_you_are_on(client)
    test_a_policy_page_points_back_at_the_catalogue(client)
    test_a_dead_end_points_at_nothing(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
