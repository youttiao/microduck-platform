#!/usr/bin/env python3
"""What a page says about itself, to a crawler.

Every page on this site used to carry the same three meta tags and nothing
else: charset, viewport, and one description written for the homepage. So a
search result for "Amour Impossible" showed the site's generic blurb, and a
link pasted into a chat had no preview at all.

What has to be true:

  * every public page has exactly one description, one canonical, and one
    set of Open Graph tags -- and they are all filled in;
  * the canonical and og:url are absolute and agree with each other;
  * the description is the page's own, not the site's default on every page;
  * a 404 has no canonical: pointing a crawler at a dead address as the real
    one is worse than saying nothing.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_meta_tags.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def meta(html: str, **attrs: str) -> list[str]:
    """Every <meta> whose attributes match, with its content."""
    out = []
    for tag in re.findall(r"<meta\b[^>]*>", html):
        if all(f'{name}="{value}"' in tag for name, value in attrs.items()):
            found = re.search(r'content="([^"]*)"', tag)
            out.append(found.group(1) if found else "")
    return out


def links(html: str, rel: str) -> list[str]:
    out = []
    for tag in re.findall(r"<link\b[^>]*>", html):
        if f'rel="{rel}"' in tag:
            found = re.search(r'href="([^"]*)"', tag)
            out.append(found.group(1) if found else "")
    return out


def check_page(label: str, html: str, expect_canonical: bool = True) -> dict:
    print(f"  {label}")
    desc = meta(html, name="description")
    show("只有一条 description", len(desc) == 1, str(len(desc)))
    show("description 不是空的", bool(desc and desc[0].strip()), (desc or [""])[0][:70])

    og_title = meta(html, property="og:title")
    og_desc = meta(html, property="og:description")
    og_url = meta(html, property="og:url")
    og_type = meta(html, property="og:type")
    show("og:title 有", len(og_title) == 1 and bool(og_title[0].strip()))
    show("og:description 有", len(og_desc) == 1 and bool(og_desc[0].strip()))
    show("og:url 有", len(og_url) == 1 and bool(og_url[0].strip()))
    show("og:type 有", len(og_type) == 1 and bool(og_type[0].strip()))
    show("twitter:card 有", len(meta(html, name="twitter:card")) == 1)
    show("robots 有", len(meta(html, name="robots")) == 1)

    canonical = links(html, "canonical")
    if expect_canonical:
        show("只有一条 canonical", len(canonical) == 1, str(len(canonical)))
        show("canonical 是绝对地址", bool(canonical) and canonical[0].startswith("https://"),
             (canonical or [""])[0])
        show("canonical 和 og:url 是同一个地址",
             bool(canonical) and bool(og_url) and canonical[0] == og_url[0],
             f"{canonical} vs {og_url}")
    else:
        show("没有 canonical", not canonical, str(canonical))

    return {"desc": desc[0] if desc else "", "canonical": canonical[0] if canonical else ""}


def test_robots_agree_with_canonical(client) -> None:
    """A page must not say two contradictory things about itself.

    `noindex` and `canonical` are both instructions to a crawler, and they
    contradict each other: one says "do not put this in an index", the other
    says "if you do, this is the address to use". A 404 used to say `index,
    follow` -- it asked to be indexed while answering with a status code that
    says there is nothing here. The owner's pages had the other half of the
    contradiction: `noindex` and a canonical, both at once.
    """
    print("5. 爬虫的信号得自洽")

    missing = client.get("/definitely-not-a-page")
    robots = meta(missing.text, name="robots")
    show("404 页说 noindex", bool(robots) and "noindex" in robots[0], str(robots))
    show("404 页没有 canonical", not links(missing.text, "canonical"))

    # The owner's pages are behind a token. On a machine without OWNER_TOKEN
    # they are not there at all, so fall back to reading the template.
    login = client.get("/owner/login")
    if login.status_code == 200:
        robots = meta(login.text, name="robots")
        show("车主入口说 noindex", bool(robots) and "noindex" in robots[0], str(robots))
        show("车主入口没有 canonical", not links(login.text, "canonical"))
    else:
        source = (ROOT / "app" / "templates" / "owner_login.html").read_text(encoding="utf-8")
        show("车主入口的模板关掉了 canonical", "block canonical" in source)

    home = client.get("/").text
    robots = meta(home, name="robots")
    show("正常页面说 index, follow", bool(robots) and "index" in robots[0], str(robots))
    show("正常页面有 canonical", len(links(home, "canonical")) == 1)


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    with TestClient(app) as client:
        print("1. 每一页")
        home = check_page("首页", client.get("/").text)
        tasks = check_page("训练任务板", client.get("/tasks").text)
        install = check_page("怎么装", client.get("/install").text)

        policy_html = ""
        label = "策略页"
        if entries:
            entry = next((e for e in entries if e.name != e.slug), entries[0])
            label = f"策略页（{entry.slug}）"
            policy_html = client.get(f"/p/{entry.slug}").text
            policy = check_page(label, policy_html)
        else:
            print("  目录是空的，跳过策略页")

        print("2. 404 页")
        check_page("不存在的页面", client.get("/definitely-not-a-page").text, expect_canonical=False)

        print("3. 每一页得说自己的话")
        pages = {"首页": home, "训练任务板": tasks, "怎么装": install}
        if policy_html:
            pages["策略页"] = policy
        distinct = len({p["desc"] for p in pages.values()})
        show("description 不是每页都一样", distinct == len(pages),
             f"{len(pages)} 页，{distinct} 种")

        print("4. 地址得对得上")
        if policy_html and entries:
            entry = next((e for e in entries if e.name != e.slug), entries[0])
            addressed = policy["canonical"].rsplit("/p/", 1)[-1]
            show("策略页的 canonical 里有 slug", entry.slug in policy["canonical"],
                 policy["canonical"])
            # The name is a substring of plenty of slugs ("igapro-backroll"
            # contains "backroll"), so compare the whole path segment.
            show("canonical 指的是 slug，不是 name", addressed == entry.slug,
                 f"{addressed} != {entry.slug}")

        test_robots_agree_with_canonical(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
