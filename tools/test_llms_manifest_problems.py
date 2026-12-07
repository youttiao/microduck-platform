#!/usr/bin/env python3
"""The map has to say what is on the road, not just where the roads are.

`/llms.txt` is the one page that tells an agent what this site has and where
to fetch it. Every field an install plan carries is written down there --
`servos`, `variants`, `same_name` -- except the one that decides whether the
policy can be installed at all.

About a hundred policies in the catalogue have a manifest the daemon reads as
blank: one field of the wrong type and the whole file reads as empty, the
policy still downloads and runs, and every field of it is silently gone. The
command block says so (`manifest_problems`), `install.json` says so, the
install prompt says so, the catalogue card says so. The map said nothing --
so an agent that follows the map installs a policy the robot cannot read, and
the duck looks broken for reasons nobody wrote down.

So the map says it too: the field, what a non-empty list means, and what to
do about it. And it says the catalogue is not something to pull whole -- one
request for all of it is a JSON of every policy the site has, which is more
than an agent's context can hold.

    .venv/bin/python tools/test_llms_manifest_problems.py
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


# --------------------------------------------------------------------------- the map


def test_the_map_names_the_field(client) -> str:
    print("1. 地图得说 manifest_problems 这个字段")
    r = client.get("/llms.txt")
    show("/llms.txt -> 200", r.status_code == 200, f"got {r.status_code}")
    text = r.text

    show("地图里有 manifest_problems", "manifest_problems" in text)
    # The catalogue JSON calls the same list `problems`. An agent that reads
    # the map and then reads a catalogue entry has to find it under that name.
    show("说了目录 JSON 里那个列表叫 problems", "`problems`" in text)
    # The consequence, in the words the install prompt uses.
    show("说了真机会把整个 manifest 读成空的",
         "读成空的" in text or "当成空的" in text)
    show("说了先别装", "先别装" in text or "别装" in text)
    show("说了要跟用户说清楚", "跟用户说" in text)
    show("说了 class_mismatch 是什么意思", "class_mismatch" in text)
    return text


def test_the_map_agrees_with_the_api(client, text: str) -> None:
    print("2. 地图说的话得跟 API 对得上")
    entries = catalog.load_catalogue()
    show("目录里确实有 manifest 有问题的策略",
         bool([e for e in entries if e.problems]),
         f"{sum(1 for e in entries if e.problems)} 条")

    broken = [e for e in entries if e.problems]
    if not broken:
        return
    entry = broken[0]

    plan = client.get("/api/policy", params={"policy": entry.slug}).json()
    show("命令块里的 manifest_problems 就是站点算出来的那几条",
         list(plan.get("manifest_problems") or []) == list(entry.problems))

    catalogue = client.get("/api/catalogue").json()
    rows = {row.get("slug"): row for row in catalogue.get("policies", [])}
    row = rows.get(entry.slug)
    show("目录 JSON 里那条找得到", row is not None, entry.slug)
    if row is not None:
        show("目录 JSON 里那个字段真的叫 problems", "problems" in row)
        show("目录 JSON 里那个列表跟命令块的是同一个",
             list(row.get("problems") or []) == list(entry.problems))

    # The map quotes the size of the catalogue. A number written down when the
    # map was written is a number that lies the next time somebody publishes.
    quoted = re.search(r"现在目录里有 (\d+) 条策略", text)
    show("地图里写了个目录条数", bool(quoted))
    if quoted:
        show("写的数就是当下目录里的条数",
             int(quoted.group(1)) == len(entries),
             f"文里 {quoted.group(1)}，目录 {len(entries)}")
    source = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    show("这个数是算出来的，不是写死的", "{status['count']}" in source)


def test_the_map_warns_about_the_whole_catalogue(client, text: str) -> None:
    print("3. 地图得说别把整份目录拉下来")
    # `limit=0` means "all of it" and the map has to keep saying so -- that is
    # the API's promise. It just has to say what "all of it" costs.
    show("说了 limit=0 是不限", "limit=0" in text)
    show("说了自己要哪几条就给 limit=", "给 `limit=`" in text)
    show("说了别默认全量拉", "别默认全量拉" in text)
    show("说了全量有多大", "上下文" in text)


def test_no_size_written_down(client) -> None:
    print("4. 接口说明里不能写死目录有多大")
    r = client.get("/openapi.json")
    show("/openapi.json -> 200", r.status_code == 200, f"got {r.status_code}")
    found = re.findall(r"\d+\s*KB", r.text)
    show("说明里没有写死的 KB 数字", not found, "; ".join(found[:3]))


def main() -> int:
    db.init_db()
    with TestClient(app) as client:
        text = test_the_map_names_the_field(client)
        test_the_map_agrees_with_the_api(client, text)
        test_the_map_warns_about_the_whole_catalogue(client, text)
        test_no_size_written_down(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
