#!/usr/bin/env python3
"""The sitemap, and the one address a policy page claims.

The catalogue is well over a thousand pages and there is no link between
them: a policy page is reachable only by guessing its slug. A crawler that
starts at the homepage walks into the first page of the list and stops, so
without a sitemap most of the catalogue is invisible to it.

And one policy has two addresses -- `/p/<slug>` and `/p/<owner>/<repo>` --
which are the same page. Both have to claim the same canonical address, or
the same content is indexed twice and one of them drops out of the results.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_sitemap.py
"""
from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402

failed = 0

NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def canonical(html: str) -> str:
    found = re.search(r'<link rel="canonical" href="([^"]*)"', html)
    return found.group(1) if found else ""


def test_sitemap(entries, client) -> None:
    print("1. /sitemap.xml")
    r = client.get("/sitemap.xml")
    show("返回 200", r.status_code == 200, f"got {r.status_code}")
    show("是 XML", "xml" in r.headers.get("content-type", ""),
         r.headers.get("content-type", ""))

    try:
        root = ET.fromstring(r.text)
    except ET.ParseError as exc:
        show("能当 XML 解析", False, str(exc))
        return
    show("能当 XML 解析", True)

    locs = [el.text for el in root.findall("s:url/s:loc", NS)]
    show("站点首页在里面", f"{'https://microduck.20231114.xyz/'}" in locs,
         f"{len(locs)} 条")
    for path in ("/tasks", "/install"):
        show(f"{path} 在里面", f"https://microduck.20231114.xyz{path}" in locs)

    slugs = {e.slug for e in entries}
    in_sitemap = {loc.rsplit("/p/", 1)[-1] for loc in locs if "/p/" in loc}
    missing = slugs - in_sitemap
    show(f"目录里 {len(slugs)} 条策略都在里面", not missing,
         f"缺 {len(missing)} 条: " + ", ".join(sorted(missing)[:3]))
    show("没有多余的地址", not (in_sitemap - slugs),
         ", ".join(sorted(in_sitemap - slugs)[:3]))
    show("没有重复的地址", len(locs) == len(set(locs)),
         f"{len(locs)} 条地址，{len(set(locs))} 个不同")


def test_robots_points_at_the_sitemap(client) -> None:
    print("2. robots.txt 得指路")
    r = client.get("/robots.txt")
    show("返回 200", r.status_code == 200, f"got {r.status_code}")
    show("里面写了 sitemap 的地址",
         "Sitemap: https://microduck.20231114.xyz/sitemap.xml" in r.text)


def test_one_policy_one_address(entries, client) -> None:
    print("3. 一条策略只能有一个地址")
    with_repo = [e for e in entries if "/" in e.repo_id]
    show("目录里有能按仓库号寻址的策略", bool(with_repo), f"{len(with_repo)} 条")

    checked = 0
    wrong = []
    for entry in with_repo[:20]:
        by_slug = client.get(f"/p/{entry.slug}")
        by_repo = client.get(f"/p/{entry.repo_id}")
        if by_slug.status_code != 200 or by_repo.status_code != 200:
            wrong.append(f"{entry.slug}: HTTP {by_slug.status_code}/{by_repo.status_code}")
            continue
        checked += 1
        a, b = canonical(by_slug.text), canonical(by_repo.text)
        if not a:
            wrong.append(f"{entry.slug}: 没有 canonical")
        elif a != b:
            wrong.append(f"{entry.slug}: {a} vs {b}")
        elif not a.endswith(f"/p/{entry.slug}"):
            wrong.append(f"{entry.slug}: canonical 不是 slug 形式（{a}）")

    show(f"抽查 {checked} 条，两个入口说的是同一个地址", not wrong,
         "; ".join(wrong[:3]))
    show("抽查的页面够多，样本有意义", checked >= 5, f"{checked} 个")


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的（本地没有缓存），这轮测不了。先跑一次 refresh-catalog。")
        return 1

    with TestClient(app) as client:
        test_sitemap(entries, client)
        test_robots_points_at_the_sitemap(client)
        test_one_policy_one_address(entries, client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
