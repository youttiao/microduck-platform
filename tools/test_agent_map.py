#!/usr/bin/env python3
"""The map for agents must be a map, not a list of wishes.

`/llms.txt` is the thing an agent reads when it lands on the site and wants to
know where things are. Every link in it has to be a link that opens.

It used to contain two links whose URL still had the template placeholder in
it -- `{SITE_ORIGIN}/api/tasks` -- because those two lines were plain strings
where the lines around them were f-strings. An agent following the map went
looking for a URL that cannot exist, and the map said nothing about it.

So: no unresolved placeholders, and every link in the map actually opens.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_agent_map.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.config import SITE_ORIGIN  # noqa: E402
from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def links_in(text: str) -> list[str]:
    """Every markdown link target in the text."""
    return re.findall(r"\]\(([^)\s]+)\)", text)


def test_no_placeholder_leaks(client) -> None:
    print("1. 地图里不能留着没替换的占位符")
    for path in ("/llms.txt", "/prompts/install.md", "/prompts/train.md", "/api/prompts"):
        r = client.get(path)
        show(f"{path} -> 200", r.status_code == 200, f"got {r.status_code}")
        # A leftover template placeholder is a brace that did not get filled in.
        leftovers = re.findall(r"\{[A-Za-z_][A-Za-z_0-9]*\}", r.text)
        show(f"{path} 里没有没替换的占位符", not leftovers, "; ".join(leftovers[:3]))


def test_every_link_opens(client) -> None:
    print("2. 地图里的每条链接都得能打开")
    r = client.get("/llms.txt")
    links = links_in(r.text)
    show("地图里确实有链接", bool(links), f"{len(links)} 条")

    entries = catalog.load_catalogue()
    slug = entries[0].slug if entries else "microduck-walk"

    origin = SITE_ORIGIN.rstrip("/")
    broken = []
    checked = 0
    for raw in links:
        # A link that still carries a template placeholder is broken even though
        # it does not look like a site URL -- it would send the agent after a
        # URL that cannot exist.
        if "{" in raw:
            broken.append(f"{raw} 里有没替换的占位符")
            continue
        if not raw.startswith(origin):
            continue
        path = raw[len(origin) :]
        if not path.startswith("/"):
            continue
        # `<策略名>` is meant to be filled in by the reader. Fill it in.
        path = re.sub(r"<[^>]+>", slug, path)
        checked += 1
        resp = client.get(path)
        if resp.status_code >= 400:
            broken.append(f"{path} -> {resp.status_code}")
    show(f"地图里 {checked} 条站内链接全部打得开", not broken, "; ".join(broken[:4]))
    show("站内链接至少查了 5 条", checked >= 5, f"{checked} 条")


def test_the_map_points_at_real_things(client) -> None:
    print("3. 地图上写的接口都存在")
    wanted = {
        "/api/catalogue": "策略目录",
        "/api/tasks": "训练任务板",
        "/prompts/install.md": "装策略的说明书",
        "/prompts/train.md": "训策略的说明书",
    }
    text = client.get("/llms.txt").text
    missing = [what for path, what in wanted.items() if path not in text]
    show("地图上写着的几个入口都在", not missing, "; ".join(missing))

    for path in wanted:
        r = client.get(path)
        show(f"{path} -> 200", r.status_code == 200, f"got {r.status_code}")


def test_the_map_explains_how_to_address_a_policy(client) -> None:
    """The map has to say how to address one policy, not just where the list is.

    A name is not an address: several policies in the catalogue share one, and
    the map that sends an agent to `?policy=<name>` has to warn it that the
    name may not be the policy the agent meant -- and say by how much.
    """
    print("4. 地图得说清楚怎么找到一条策略")
    text = client.get("/llms.txt").text
    entries = catalog.load_catalogue()
    slug = entries[0].slug if entries else "microduck-walk"

    show("地图里有策略页的地址", "/p/<slug>" in text)
    show("地图里有按名字查安装计划的地址", "/api/policy?policy=" in text)
    # The map says a name is not an address -- and then hands out two URLs
    # that take a name. An agent that follows it lands on whichever
    # repository claimed that name first. The slug form is the same plan
    # under an address that cannot be ambiguous, and the install prompt
    # already points at it; the map did not.
    show("地图里有按 slug 查安装计划的地址", "/api/policy/<slug>/install.json" in text)
    show("地图里有按 slug 查命令块的地址", "/api/policy/<slug>" in text)
    # The catalogue is the one endpoint an agent pages through, so the map
    # has to say how -- and `limit=0` means "all of it", not "none of it".
    show("地图里说了目录怎么分页", "limit=0" in text and "offset" in text)

    for path in (
        f"/p/{slug}",
        f"/api/policy?policy={slug}",
        f"/api/policy/{slug}/install.json",
        f"/api/policy/{slug}",
    ):
        resp = client.get(path)
        show(f"{path} -> 200", resp.status_code == 200, f"got {resp.status_code}")

    # How many names are shared, counted now. The catalogue grows every day,
    # so a number written down when the map was written is a number that
    # lies -- and the map is read by things that trust it.
    names = [e.name for e in entries]
    groups = len({name for name in names if names.count(name) > 1})
    show("地图里说的重名组数是当下数出来的", f"{groups} 组" in text, f"{groups} 组")

    source = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(
        encoding="utf-8"
    )
    show("这个数是算出来的，不是写死的", "{duplicate_names}" in source)

    # The prompt is the other thing an agent reads: the human pastes it into
    # their agent and the agent follows it. It used to show the path form,
    # which cannot carry a name with a space in it.
    prompt = client.get("/prompts/install.md").text
    show("安装说明书指向查询参数形式", "/api/policy/install.json?policy=" in prompt)
    show("安装说明书不再指向把名字拼进路径的形式",
         "/api/policy/<名字>/install.json" not in prompt)
    show("安装说明书提到了 same_name", "same_name" in prompt)


def main() -> int:
    db.init_db()
    with TestClient(app) as client:
        test_no_placeholder_leaks(client)
        test_every_link_opens(client)
        test_the_map_points_at_real_things(client)
        test_the_map_explains_how_to_address_a_policy(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
