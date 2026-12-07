#!/usr/bin/env python3
"""The JSON twin has to filter like the page does.

The catalogue page can be searched and filtered -- by name, by install class,
by what this site published, by what somebody tagged. The JSON twin
(`/api/catalogue`) had none of that: it always answered with the whole
catalogue, so an agent that wanted one policy had to pull 770 KB of JSON and
sift it there. The site promises that every page has a JSON twin, and a twin
that cannot filter is half a twin.

What has to be true:

  * `q` finds the same policies the page's search box finds -- the two must
    not drift apart, so the test compares them against each other;
  * `class`, `ours=1` and `tagged=1` filter the way the page's pills do;
  * `total` counts what the filter selected, so `has_more` goes false when
    the matches run out and an agent paging by `q` does not loop forever;
  * the unfiltered size is still there, under its own name;
  * with no filter at all, nothing changes: everything comes back.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_catalogue_filters.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def page_counts(html: str) -> tuple[int, int]:
    """(matched, total) as the catalogue page reports them."""
    m = re.search(r"<h2>策略目录</h2>.*?(\d+)\s*条（共\s*(\d+)\s*条）", html, re.S)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"<h2>策略目录</h2>.*?(\d+)\s*条", html, re.S)
    if m:
        return int(m.group(1)), int(m.group(1))
    return 0, 0


def searchable(policy: dict) -> str:
    """The text a query is matched against -- the same fields the page uses."""
    return " ".join(
        str(policy.get(field) or "")
        for field in ("name", "slug", "repo", "description", "task_id")
    ).casefold()


def test_twin_agrees_with_the_page(client: TestClient) -> None:
    print("1. 页面和它的 JSON 双胞胎要说同样的话")
    for query in ("backroll", "walk", "youttiao"):
        page = client.get("/", params={"q": query}).text
        matched, total = page_counts(page)
        api = client.get("/api/catalogue", params={"q": query}).json()
        show(
            f"q={query}: 双胞胎的 total 和页面说的匹配条数一样",
            api["total"] == matched,
            f"JSON={api['total']} 页面={matched}",
        )
        show(
            f"q={query}: 双胞胎的 catalogue_total 和页面说的总数一样",
            api["catalogue_total"] == total,
            f"JSON={api['catalogue_total']} 页面={total}",
        )
        show(
            f"q={query}: 每一条都真的含这个词",
            all(all(term in searchable(p) for term in query.split()) for p in api["policies"]),
        )


def test_search_that_matches_nothing(client: TestClient) -> None:
    print("2. 搜不到就是搜不到")
    api = client.get("/api/catalogue", params={"q": "zzz-not-a-policy-xyz"}).json()
    show("count 是 0", api["count"] == 0, f"got {api['count']}")
    show("total 是 0", api["total"] == 0, f"got {api['total']}")
    show("has_more 是 False", api["has_more"] is False)
    show("catalogue_total 还是整个目录的条数", api["catalogue_total"] > 0, f"got {api['catalogue_total']}")
    show("filters 里记着搜的词", api["filters"]["q"] == "zzz-not-a-policy-xyz")


def test_class_ours_tagged(client: TestClient, entries) -> None:
    print("3. 类别、已发布、打了标签的")
    if not entries:
        print("   （本地没有目录缓存，这一条跳过）")
        return

    by_class: dict[str, int] = {}
    ours = 0
    tagged = 0
    for entry in entries:
        by_class[entry.klass] = by_class.get(entry.klass, 0) + 1
        ours += 1 if entry.ours else 0
        tagged += 1 if entry.tagged else 0

    klass = sorted(by_class)[0]
    api = client.get("/api/catalogue", params={"class": klass}).json()
    show(f"class={klass} 的条数和目录里一样", api["total"] == by_class[klass], f"got {api['total']}")
    show("每一条的 class 都对", all(p["class"] == klass for p in api["policies"]))

    api = client.get("/api/catalogue", params={"ours": "1"}).json()
    show("ours=1 的条数和目录里一样", api["total"] == ours, f"got {api['total']}")
    show("每一条都是本站已发布", all(p["ours"] for p in api["policies"]))

    api = client.get("/api/catalogue", params={"tagged": "1"}).json()
    show("tagged=1 的条数和目录里一样", api["total"] == tagged, f"got {api['total']}")
    show("每一条都打了标签", all(p["tagged"] for p in api["policies"]))


def test_paging_with_a_filter_ends(client: TestClient) -> None:
    print("4. 带着筛选翻页要能翻到头")
    api = client.get("/api/catalogue", params={"q": "backroll"}).json()
    total = api["total"]
    show("搜到的条数不止一条", total > 1, f"got {total}")

    seen = 0
    offset = 0
    rounds = 0
    while rounds < 50:
        rounds += 1
        page = client.get(
            "/api/catalogue", params={"q": "backroll", "limit": 2, "offset": offset}
        ).json()
        seen += page["count"]
        offset += page["count"]
        if not page["has_more"]:
            break
    show("翻到最后 has_more 变 False", rounds < 50, f"翻了 {rounds} 次")
    show("翻到的条数和 total 一样", seen == total, f"翻到 {seen}，total {total}")
    show("没有翻过头", seen <= total, f"翻到 {seen}，total {total}")


def test_no_filter_changes_nothing(client: TestClient, entries) -> None:
    print("5. 不筛选的时候什么都没变")
    api = client.get("/api/catalogue").json()
    show("count 和 total 一样", api["count"] == api["total"], f"got {api['count']}")
    show("catalogue_total 和 total 一样", api["catalogue_total"] == api["total"])
    show("has_more 是 False", api["has_more"] is False)
    if entries:
        show("整份目录都回来了", api["total"] == len(entries), f"got {api['total']}，目录 {len(entries)}")
    show("filters 是空的", not any(api["filters"].values()), str(api["filters"]))


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的（本地没有缓存），这轮测不了。先跑一次 refresh-catalog。")
        return 1

    with TestClient(app) as client:
        test_twin_agrees_with_the_page(client)
        test_search_that_matches_nothing(client)
        test_class_ours_tagged(client, entries)
        test_paging_with_a_filter_ends(client)
        test_no_filter_changes_nothing(client, entries)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
