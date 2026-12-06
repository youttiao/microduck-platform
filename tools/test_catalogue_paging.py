#!/usr/bin/env python3
"""What `/api/catalogue` says about its own paging.

The endpoint answers with `count`, `total`, `offset` and `limit`, and it said
nothing about what those numbers mean. The important one is `limit=0`: it is
not "zero policies", it is "no limit" -- the whole catalogue comes back, 1306
entries and 684 KB of it. An agent that reads `limit: 0` as an empty page
stops right there and has seen nothing, and there is no way to tell that from
a catalogue that really is empty.

So three things have to hold:

  * `limit=0` (or no limit at all) means unlimited, and the response says so
    in words rather than leaving the reader to guess;
  * `has_more` tells a caller whether there is anything after this page --
    the number a paging agent actually needs, and one it had to compute
    before;
  * a limit that is not a number, or is negative, is treated as unlimited.
    That is what the code has always done; the point is that the response
    now says so instead of pretending the limit was honoured.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_catalogue_paging.py
"""
from __future__ import annotations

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


def get(client, **params):
    return client.get("/api/catalogue", params=params)


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的（本地没有缓存），这轮测不了。先跑一次 refresh-catalog。")
        return 1
    total = len(entries)

    with TestClient(app) as client:
        print("1. limit=0 是「不限」，不是「零条」")
        for label, params in (
            ("不带参数", {}),
            ("limit=0", {"limit": 0}),
        ):
            r = get(client, **params)
            d = r.json()
            show(f"{label} -> 整份目录", d["count"] == total, f"count={d['count']} total={d['total']}")
            show(f"{label} -> 没有下一页", d.get("has_more") is False, str(d.get("has_more")))
            show(f"{label} -> limit 回显 0", d.get("limit") == 0, str(d.get("limit")))
            note = d.get("pagination_note") or ""
            show(f"{label} -> 说清楚了「不限」", "不限" in note, note[:40])

        print("2. 分页给的东西和说有的一致")
        r = get(client, limit=5, offset=2)
        d = r.json()
        show("limit=5&offset=2 -> 5 条", d["count"] == 5, f"count={d['count']}")
        show("还有下一页", d.get("has_more") is True, str(d.get("has_more")))

        r = get(client, limit=5, offset=total - 2)
        d = r.json()
        show("最后一页 -> 剩下的 2 条", d["count"] == 2, f"count={d['count']}")
        show("最后一页 -> 没有下一页", d.get("has_more") is False, str(d.get("has_more")))

        r = get(client, offset=total + 100)
        d = r.json()
        show("offset 越过末尾 -> 0 条", d["count"] == 0, f"count={d['count']}")
        show("offset 越过末尾 -> 没有下一页", d.get("has_more") is False, str(d.get("has_more")))

        print("3. 不像样子的 limit 不会被悄悄当成「要这么多」")
        for label, params in (
            ("limit=-3", {"limit": -3}),
            ("limit=abc", {"limit": "abc"}),
            ("limit=999999", {"limit": 999999}),
        ):
            r = get(client, **params)
            d = r.json()
            show(f"{label} -> 整份目录（不设上限）", d["count"] == total,
                 f"count={d['count']} total={d['total']}")
            show(f"{label} -> 没有下一页", d.get("has_more") is False, str(d.get("has_more")))

        print("4. 说明写在哪儿")
        r = get(client)
        d = r.json()
        show("响应里有 pagination_note", bool(d.get("pagination_note")))
        show("响应里有 has_more", "has_more" in d)
        show("老字段没被动过",
             all(k in d for k in ("count", "total", "offset", "limit", "policies", "site")))

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
