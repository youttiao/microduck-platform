#!/usr/bin/env python3
"""A HEAD request has to answer like the GET it stands for.

FastAPI registers exactly the methods a route declares: an `@app.get` route
does not answer HEAD (Starlette's own routes do). So every page on this site
answered 405 to HEAD -- and HEAD is what a link checker, a crawler or an
uptime monitor sends when it asks "is this URL alive?". The static files
under /assets answered 200 the whole time, so the same site said two
different things about itself depending on the URL.

What has to be true:

  * HEAD on a page answers 200, with the same status, content-type and
    content-length as the GET would;
  * the body of a HEAD response is empty;
  * HEAD on something that is not there still answers 404 (with no body);
  * HEAD on a route that only accepts POST still answers 405 -- the rewrite
    must not turn a POST route into a GET one;
  * GET still answers with its body: nothing else changed.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_head_requests.py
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


PAGES = [
    "/",
    "/tasks",
    "/install",
    "/i.sh",
    "/llms.txt",
    "/robots.txt",
    "/sitemap.xml",
    "/healthz",
    "/api/catalogue?limit=3",
]

# /healthz carries live state (the catalogue status has a timestamp in it), so
# two requests one second apart are not the same length. Comparing its
# content-length with the GET's would be a coin toss, not a check.
LIVE = {"/healthz"}


def test_head_answers_like_get(client: TestClient) -> None:
    print("1. HEAD 要像 GET 一样答")
    for path in PAGES:
        got = client.get(path)
        head = client.head(path)
        show(f"HEAD {path} -> 200", head.status_code == 200, f"got {head.status_code}")
        show(f"HEAD {path} 没有 body", head.content == b"", f"{len(head.content)} bytes")
        if path not in LIVE:
            show(
                f"HEAD {path} 的 content-length 和 GET 一样",
                head.headers.get("content-length") == got.headers.get("content-length"),
                f"HEAD={head.headers.get('content-length')} GET={got.headers.get('content-length')}",
            )
        show(
            f"HEAD {path} 的 content-type 和 GET 一样",
            head.headers.get("content-type") == got.headers.get("content-type"),
        )


def test_head_on_a_policy_page(client: TestClient, entries) -> None:
    print("2. 策略页也一样")
    if not entries:
        print("   （本地没有目录缓存，这一条跳过）")
        return
    entry = entries[0]
    got = client.get(f"/p/{entry.slug}")
    head = client.head(f"/p/{entry.slug}")
    show(f"HEAD /p/{entry.slug} -> 200", head.status_code == 200, f"got {head.status_code}")
    show("HEAD 策略页没有 body", head.content == b"")
    show(
        "HEAD 策略页的 content-length 和 GET 一样",
        head.headers.get("content-length") == got.headers.get("content-length"),
        f"HEAD={head.headers.get('content-length')} GET={got.headers.get('content-length')}",
    )


def test_missing_still_missing(client: TestClient) -> None:
    print("3. 没有的还是没有")
    head = client.head("/p/definitely-not-a-policy-xyz")
    show("HEAD 不存在的策略 -> 404", head.status_code == 404, f"got {head.status_code}")
    show("404 的 HEAD 也没有 body", head.content == b"")


def test_post_only_route_still_refuses_head(client: TestClient) -> None:
    print("4. 只收 POST 的路由仍然不接 HEAD")
    head = client.head("/api/agent/v1/register")
    show("HEAD /api/agent/v1/register -> 405", head.status_code == 405, f"got {head.status_code}")
    show("405 的 Allow 头写着 POST", "POST" in head.headers.get("allow", ""))


def test_get_still_has_a_body(client: TestClient) -> None:
    print("5. GET 还是照旧有 body")
    got = client.get("/")
    show("GET / -> 200", got.status_code == 200)
    show("GET / 有 body", len(got.content) > 1000, f"{len(got.content)} bytes")
    show("GET / 的 content-type 是 html", "text/html" in got.headers.get("content-type", ""))


def test_static_assets_still_answer_head(client: TestClient) -> None:
    print("6. 静态资源照旧")
    head = client.head("/assets/style.css")
    show("HEAD /assets/style.css -> 200", head.status_code == 200, f"got {head.status_code}")
    show("HEAD 静态资源没有 body", head.content == b"")


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    with TestClient(app) as client:
        test_head_answers_like_get(client)
        test_head_on_a_policy_page(client, entries)
        test_missing_still_missing(client)
        test_post_only_route_still_refuses_head(client)
        test_get_still_has_a_body(client)
        test_static_assets_still_answer_head(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
