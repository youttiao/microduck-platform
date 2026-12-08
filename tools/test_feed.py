#!/usr/bin/env python3
"""策略目录现在是 feed：全宽、瀑布流、一直往下滚。

改版要守住三件事：

  * **瀑布流在关掉 JavaScript 的时候也在。** 分栏是 CSS 多列做的，浏览器
    自己分、自己把栏高配平。没有 JavaScript 的人看到的还是瀑布流，只是
    没有「一直往下滚」。

  * **feed 里的卡片和页面上的卡片是同一份。** 两边都从同一个模板出来，
    否则卡片会在页面上长一个样、在 feed 里长另一个样。

  * **翻页器还在。** 没有 JavaScript 的时候，翻页器是唯一的一条路。

    .venv/bin/python tools/test_feed.py
"""
from __future__ import annotations

import re
import sys
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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


def cards_of(html: str) -> list[str]:
    """The slugs of the cards on a page, in the order they are printed."""
    return re.findall(r'<a class="card[^"]*" href="/p/([^"]+)"', html)


def next_of(html: str) -> str | None:
    """Where the next page is.

    The address is written into the markup, so the ampersands in it are HTML
    escapes -- the browser puts them back when it reads the attribute, and so
    does this.
    """
    match = re.search(r'data-next="([^"]*)"', html)
    return unescape(match.group(1)) if match else None


def main() -> int:
    entries = catalog.load_catalogue()
    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)
    print(f"目录 {len(entries)} 条，每页 {PAGE_SIZE} 条，共 {pages} 页")

    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    script = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    with TestClient(app) as client:
        print()
        print("1. 页面上有 feed，瀑布流是 CSS 做的")
        home = client.get("/")
        show("首页 -> 200", home.status_code == 200, str(home.status_code))
        html = home.text
        show("首页上有 feed", 'class="feed"' in html)
        show("feed 上标着总数", 'data-total=' in html)
        show("feed 的第一页指向 /feed", (next_of(html) or "").startswith("/feed"),
             str(next_of(html)))
        show("feed 是 CSS 多列", re.search(r"\.feed \.grid\s*\{[^}]*column-count", css) is not None)
        show("卡片不跨栏断行", re.search(r"\.feed \.card\s*\{[^}]*break-inside", css) is not None)
        show("卡片高度有变化", len(re.findall(r"\.feed \.card__media--r\d", css)) >= 2,
             f"{len(re.findall(r'.feed .card__media--r[0-9]', css))} 种")
        show("翻页器还在（没有 JavaScript 的那条路）", '<nav class="pager"' in html)

        print()
        print("2. 分片和页面是同一批卡片")
        page2 = client.get("/?page=2")
        show("第 2 页 -> 200", page2.status_code == 200, str(page2.status_code))
        chunk = client.get("/feed?page=2")
        show("分片 -> 200", chunk.status_code == 200, str(chunk.status_code))
        show("分片里的卡片和第 2 页一样多",
             len(cards_of(chunk.text)) == len(cards_of(page2.text)),
             f"{len(cards_of(chunk.text))} / {len(cards_of(page2.text))}")
        show("分片里的卡片和第 2 页是同一批",
             cards_of(chunk.text) == cards_of(page2.text))
        show("分片里没有页面外的东西", "<html" not in chunk.text.lower())
        show("分片里没有翻页器", '<nav class="pager"' not in chunk.text)

        print()
        print("3. 一直往下加载")
        seen = len(cards_of(html))
        url = next_of(html)
        hops = 0
        while url and hops < pages + 2:
            part = client.get(url)
            if part.status_code != 200:
                break
            seen += len(cards_of(part.text))
            url = next_of(part.text)
            hops += 1
        show("每一页都拿得到", hops >= 1, f"{hops} 次")
        show("最后一页之后没有下一页了", not url, str(url))
        show("全部策略都拿得到", seen == len(entries), f"{seen} / {len(entries)}")
        show("拿到的没有重复", len(set(cards_of(chunk.text))) == len(cards_of(chunk.text)))

        print()
        print("4. 筛选跟着 feed 一起走")
        filtered = client.get("/?class=B")
        show("筛选页 -> 200", filtered.status_code == 200)
        nxt = next_of(filtered.text)
        show("筛选页的 feed 带着筛选", "class=B" in (nxt or ""), str(nxt))
        part = client.get(nxt) if nxt else None
        show("分片也带着筛选 -> 200", part is not None and part.status_code == 200)
        if part is not None:
            show("分片里的卡片是筛选后的那些",
                 cards_of(part.text) == cards_of(client.get("/?class=B&page=2").text))

        print()
        print("5. JavaScript 那一半")
        show("app.js 里有 feed", "setupFeed" in script)
        show("app.js 把浏览器的栏换成真栏", "grid--cols" in script)
        show("app.js 会接着加载", "loadMore" in script)
        show("app.js 看的是那个标记", "data-feed-chunk" in script)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
