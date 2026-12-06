#!/usr/bin/env python3
"""How a policy is addressed, and what happens when it is not there.

Two things that have to be true at the same time:

  * a policy is addressed by its slug, because its *name* is not unique. The
    catalogue has several policies called `backroll`, and each of them belongs
    to somebody else. An address built from the name lands on whichever one
    was loaded first -- which is a different repository, so the install plan
    an agent reads is not the plan for the policy it is on the page of.

  * a policy that does not exist answers 404, not 200 with an `error` key in
    the body. The status code is what a machine reads first.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_policy_addressing.py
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


def test_slugs_are_unique(entries) -> None:
    print("1. slug 必须是唯一的")
    slugs = [e.slug for e in entries]
    show("没有两条策略用同一个 slug", len(set(slugs)) == len(slugs),
         f"{len(slugs)} 条，{len(set(slugs))} 个不同 slug")


def test_page_links_use_the_slug(entries, client) -> None:
    print("2. 详情页上的链接必须带 slug，而不是 name")
    # The ones that are actually different. A policy whose name and slug are
    # the same cannot show this bug, so pick from the ones where they differ.
    different = [e for e in entries if e.name != e.slug]
    show("目录里确实有 name != slug 的策略", bool(different),
         f"{len(different)} 条")

    checked = 0
    wrong = []
    for entry in different[:40]:
        r = client.get(f"/p/{entry.slug}")
        if r.status_code != 200:
            continue
        checked += 1
        # The machine-readable link the page hands to an agent.
        for match in re.finditer(r"/api/policy/([^/]+)/install\.json", r.text):
            if match.group(1) != entry.slug:
                wrong.append(f"{entry.slug}: 链到了 {match.group(1)}")
        # The address the owner's install button posts back to.
        for match in re.finditer(r'name="back" value="(/p/[^"]+)"', r.text):
            if match.group(1) != f"/p/{entry.slug}":
                wrong.append(f"{entry.slug}: back 链到了 {match.group(1)}")

    show(f"抽查 {checked} 个详情页，没有链到别的策略", not wrong,
         "; ".join(wrong[:3]))
    show("抽查的页面够多，样本有意义", checked >= 10, f"{checked} 个")


def test_install_json_by_slug_is_this_policy(entries, client) -> None:
    print("3. 按 slug 取安装计划，拿到的必须是这条策略")
    different = [e for e in entries if e.name != e.slug]
    mismatched = []
    for entry in different[:40]:
        r = client.get(f"/api/policy/{entry.slug}/install.json")
        if r.status_code != 200:
            mismatched.append(f"{entry.slug}: HTTP {r.status_code}")
            continue
        got = r.json().get("policy", {})
        if got.get("repo") != entry.repo_id:
            mismatched.append(f"{entry.slug}: 拿到了 {got.get('repo')}")
    show(f"抽查 {len(different[:40])} 条，仓库都对得上", not mismatched,
         "; ".join(mismatched[:3]))


def test_missing_policy_is_404(client) -> None:
    print("4. 查不到的策略必须回 404")
    r = client.get("/api/policy/definitely-not-a-policy-xyz")
    show("/api/policy/<不存在> -> 404", r.status_code == 404, f"got {r.status_code}")
    show("body 还是 JSON，而且说得出是哪个名字",
         r.headers.get("content-type", "").startswith("application/json")
         and "definitely-not-a-policy-xyz" in r.text,
         r.text[:120])

    r = client.get("/api/policy/definitely-not-a-policy-xyz/install.json")
    show("/api/policy/<不存在>/install.json -> 404", r.status_code == 404,
         f"got {r.status_code}")

    r = client.get("/api/policy/nobody/nothing/install.json")
    show("/api/policy/<owner>/<repo> 查不到 -> 404", r.status_code == 404,
         f"got {r.status_code}")


def test_missing_policy_page_is_404(client) -> None:
    print("5. 页面也一样")
    r = client.get("/p/definitely-not-a-policy-xyz")
    show("/p/<不存在> -> 404", r.status_code == 404, f"got {r.status_code}")
    # A dead end with one button is a dead end. The name somebody typed is the
    # best thing to search with -- it is what they meant, even when the
    # catalogue spells it differently.
    show("404 页给出一条「搜一下」的路",
         "/?q=definitely-not-a-policy-xyz" in r.text)


def test_the_page_says_when_a_name_is_shared(entries, client) -> None:
    """A visitor who searched for a name should see that the name is shared.

    The catalogue has thirty-odd names that more than one repository uses. The
    page a visitor lands on says nothing about it: the slug in the URL is
    unique, so the page looks unambiguous -- and the alternatives are one
    search away, but nobody says where.
    """
    print("6. 名字不唯一时，页面得说清楚")
    by_name: dict[str, list] = {}
    for entry in entries:
        by_name.setdefault(entry.name, []).append(entry)
    shared = [group for group in by_name.values() if len(group) > 1]
    show("目录里确实有重名的策略", bool(shared), f"{len(shared)} 组")

    if shared:
        group = shared[0]
        entry = group[0]
        r = client.get(f"/p/{entry.slug}")
        show("重名策略的页面 -> 200", r.status_code == 200, f"got {r.status_code}")
        show("页面上说了这个名字不唯一", "这个名字不唯一" in r.text)
        for other in group:
            if other.slug != entry.slug:
                show(f"页面上给了同名的另一条（{other.owner}）",
                     f"/p/{other.slug}" in r.text)

    unique = next((e for e in entries if len(by_name.get(e.name, [])) == 1), None)
    if unique:
        r = client.get(f"/p/{unique.slug}")
        show("名字唯一的页面不该说这句话", "这个名字不唯一" not in r.text)


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的（本地没有缓存），这轮测不了。先跑一次 refresh-catalog。")
        return 1

    test_slugs_are_unique(entries)
    with TestClient(app) as client:
        test_page_links_use_the_slug(entries, client)
        test_install_json_by_slug_is_this_policy(entries, client)
        test_missing_policy_is_404(client)
        test_missing_policy_page_is_404(client)
        test_the_page_says_when_a_name_is_shared(entries, client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
