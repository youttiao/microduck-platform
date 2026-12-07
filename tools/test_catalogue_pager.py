#!/usr/bin/env python3
"""Every pager link has to go somewhere.

Two things were wrong with the pager, and both of them were one line of
code:

  * the window is seven numbers wide, so on a catalogue of a thousand-odd
    policies the two ends were out of reach -- the last page could only be
    reached by clicking "next" twenty-seven times;

  * the link to page one was built with the same helper that writes the
    other pages, and that helper leaves `page=1` off. What was left was an
    empty href, which a browser reads as "this very page". So on page two the
    "previous" link reloaded page two, and the "1" in the middle of the
    window on page four reloaded page four.

What has to be true now:

  * no link in the pager is ever empty -- an empty href is a link that goes
    nowhere, and it looks like it works;
  * "previous" on page two goes to page one, and the "1" on page four goes to
    page one;
  * the first and the last page each have a link of their own, and those
    links keep the filters that are on;
  * the "1" of the window is not repeated by a "首页" link next to it, and
    the last page of the window is not repeated by a "末页" link;
  * a catalogue that fits on one page still has no pager at all.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_catalogue_pager.py
"""
from __future__ import annotations

import re
import sys
from html import unescape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog  # noqa: E402
from app.main import PAGE_SIZE  # noqa: E402
from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def pager_links(html: str) -> list[tuple[str, str]]:
    """The (label, href) pairs of the pager, in the order they are printed."""
    block = re.search(r'<nav class="pager".*?</nav>', html, re.S)
    if not block:
        return []
    return [
        (label.strip(), unescape(href.strip()))
        for href, label in re.findall(r'href="([^"]*)"[^>]*>([^<]*)</a>', block.group(0))
    ]


def href_of(links: list[tuple[str, str]], label: str) -> str | None:
    for text, href in links:
        if text == label:
            return href
    return None


def main() -> int:
    entries = catalog.load_catalogue()
    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)
    print(f"目录 {len(entries)} 条，每页 {PAGE_SIZE} 条，共 {pages} 页")

    with TestClient(app) as client:
        print()
        print("1. 翻页器里没有一个空链接")
        for path in ("/", f"/?page=2", f"/?page=4", f"/?page={pages}", "/?tagged=1", "/?q=walk"):
            links = pager_links(client.get(path).text)
            empty = [label for label, href in links if href == ""]
            show(f"{path:14} 没有空 href", not empty, f"空的：{empty}" if empty else "")

        print()
        print("2. 「上一页」和「1」真的去第一页")
        links2 = pager_links(client.get("/?page=2").text)
        prev = href_of(links2, "上一页")
        show("第 2 页的「上一页」指向第一页", prev == "/", f"href {prev!r}")
        links4 = pager_links(client.get("/?page=4").text)
        one = href_of(links4, "1")
        show("第 4 页窗口里的「1」指向第一页", one == "/", f"href {one!r}")

        print()
        print("3. 两头各有一个自己的链接")
        first = pager_links(client.get("/").text)
        show("第一页有翻页器", bool(first), f"{len(first)} 个链接")
        labels_first = [label for label, _ in first]
        show("第一页没有「首页」（第一页就在眼前）", "首页" not in labels_first, str(labels_first))
        last_href = href_of(first, "末页")
        show("第一页有「末页」", last_href is not None, str(last_href))
        show("「末页」指着最后一页", last_href == f"/?page={pages}", f"末页 {last_href!r}，最后一页 {pages}")

        last = pager_links(client.get(f"/?page={pages}").text)
        labels_last = [label for label, _ in last]
        show("末页没有「末页」（末页就在眼前）", "末页" not in labels_last, str(labels_last))
        home_href = href_of(last, "首页")
        show("末页有「首页」", home_href is not None, str(home_href))
        show("「首页」指着第一页", home_href == "/", f"href {home_href!r}")

        print()
        print("4. 两头的链接不跟窗口里的页码重复")
        show("第一页的窗口里只有一次「1」", labels_first.count("1") == 1, str(labels_first))
        show("末页的窗口里只有一次末页数字", labels_last.count(str(pages)) == 1, str(labels_last))

        print()
        print("5. 筛选不能被翻页器弄丢")
        tagged_last = pager_links(client.get("/?tagged=1").text)
        tagged_last_href = href_of(tagged_last, "末页")
        show("带筛选时也有「末页」", tagged_last_href is not None, str(tagged_last_href))
        show("带筛选时「末页」带着筛选", bool(tagged_last_href) and "tagged=1" in tagged_last_href, str(tagged_last_href))
        pages_tagged = max(
            1,
            (len([e for e in entries if e.tagged]) + PAGE_SIZE - 1) // PAGE_SIZE,
        )
        show(
            "带筛选时「末页」指着筛选后的最后一页",
            tagged_last_href == f"/?tagged=1&page={pages_tagged}",
            f"{tagged_last_href!r}，应该是 page={pages_tagged}",
        )
        tagged_home = pager_links(client.get(f"/?tagged=1&page={pages_tagged}").text)
        tagged_home_href = href_of(tagged_home, "首页")
        show("带筛选时也有「首页」", tagged_home_href is not None, str(tagged_home_href))
        show(
            "带筛选时「首页」指着筛选后的第一页",
            tagged_home_href == "/?tagged=1",
            f"href {tagged_home_href!r}",
        )

        print()
        print("6. 只有一页的时候没有翻页器")
        one_page = client.get("/?ours=1")
        ours_pages = max(1, (len([e for e in entries if e.ours]) + PAGE_SIZE - 1) // PAGE_SIZE)
        if ours_pages <= 1:
            show("只有一页时没有翻页器", not pager_links(one_page.text), str(one_page.url))
        else:
            show("这一项跳过（本站已发布超过一页）", True, f"ours=1 有 {ours_pages} 页")

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
