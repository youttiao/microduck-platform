#!/usr/bin/env python3
"""Every view of the catalogue has to say which view it is.

The catalogue is 28 pages long, and every one of those pages carried the
same `<title>` and the same meta description. So a tab list showed eight
entries all called "MicroDuck 策略库 —— 给小鸭换新动作", a bookmark list
could not tell them apart, and a link pasted into a chat arrived with a
preview that said nothing about which slice it was.

What has to be true:

  * the first page of the whole catalogue keeps the name the site has
    always had -- that is the page people bookmark;
  * every other page names the page it is;
  * a filtered view names the filter;
  * no two views share a title or a description;
  * and the canonical still points every view at `/`: a filtered or a paged
    view is a view of one page rather than a second page of it, so this
    change does not move the site's indexing.

    .venv/bin/python tools/test_catalogue_titles.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import PAGE_SIZE, SITE_ORIGIN, app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def title_of(html: str) -> str:
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def description_of(html: str) -> str:
    m = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', html)
    return m.group(1) if m else ""


def canonical_of(html: str) -> str:
    for tag in re.findall(r"<link\b[^>]*>", html):
        if 'rel="canonical"' in tag:
            found = re.search(r'href="([^"]*)"', tag)
            return found.group(1) if found else ""
    return ""


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)

    print(f"1. 本地目录：{len(entries)} 条，{pages} 页")

    with TestClient(app) as client:
        home = client.get("/")
        show("首页 200", home.status_code == 200, str(home.status_code))

        home_title = title_of(home.text)
        show("首页还是原来的名字",
             home_title == "MicroDuck 策略库 —— 给小鸭换新动作", home_title)
        show("首页的 description 还是原来那段",
             f"{len(entries)} 条用强化学习训出来的小鸭策略" in description_of(home.text),
             description_of(home.text)[:60])

        views: list[tuple[str, str]] = [("/", home.text)]

        print("2. 分页的每一页都说出自己是第几页")
        if pages < 2:
            show("本地目录只有一页（跳过分页检查）", True, "skipped")
        else:
            for number in (2, pages):
                r = client.get(f"/?page={number}")
                show(f"第 {number} 页 200", r.status_code == 200, str(r.status_code))
                title = title_of(r.text)
                show(f"第 {number} 页的标题里有页码", f"第 {number} 页" in title, title)
                show(f"第 {number} 页的标题里有总页数", f"共 {pages} 页" in title, title)
                show(f"第 {number} 页的标题跟首页不一样", title != home_title, title)
                views.append((f"/?page={number}", r.text))

        print("3. 筛选过的视图说出自己筛了什么")
        classes = {e.klass for e in entries}
        if "C" not in classes:
            show("目录里没有 C 类策略（跳过类别检查）", True, "skipped")
        else:
            r = client.get("/?class=C")
            title = title_of(r.text)
            show("C 类视图的标题里有 C", "C" in title, title)
            show("C 类视图的标题里有类别名", "原地循环的动作" in title, title)
            show("C 类视图的标题跟首页不一样", title != home_title, title)
            views.append(("/?class=C", r.text))

        if any(e.name for e in entries):
            r = client.get("/?q=tug")
            title = title_of(r.text)
            show("搜索视图的标题里有搜的字", "tug" in title, title)
            views.append(("/?q=tug", r.text))

        r = client.get("/?ours=1")
        title = title_of(r.text)
        show("只看本站的视图的标题说得出", "本站发布的" in title, title)
        views.append(("/?ours=1", r.text))

        print("4. 没有两个视图长得一样")
        titles = [title_of(html) for _, html in views]
        descs = [description_of(html) for _, html in views]
        show("title 各不相同", len(set(titles)) == len(titles),
             f"{len(titles)} 个视图，{len(set(titles))} 种")
        for (path, _), title in zip(views, titles):
            if len(set(titles)) != len(titles):
                print(f"      {path} -> {title}")
        show("description 也各不相同", len(set(descs)) == len(descs),
             f"{len(descs)} 个视图，{len(set(descs))} 种")

        print("5. 地址没动：每个视图仍然 canonical 到 /")
        for path, html in views:
            show(f"{path} 的 canonical 还是 /", canonical_of(html) == SITE_ORIGIN + "/",
                 canonical_of(html))

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
