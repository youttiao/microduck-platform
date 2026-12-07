#!/usr/bin/env python3
"""A gif is a preview too, so it has to be shown as one.

The daemon's own convention for finding a preview ends with "any gif", so a
repo may ship a gif and the catalogue accepts it. But every preview went
into a `<video>` element, and a `<video>` cannot play a gif: the browser
gives up, and the page says "this preview will not open" -- about a file
that was never broken, and that the browser could have shown. The card said
the same thing.

What has to be true:

  * `is_image_preview` tells a picture from a movie;
  * the daemon's order still stands: a video beats a gif, and a gif is
    used when there is no video;
  * a policy whose preview is a gif shows an `<img>` with an alt, and no
    `<video>` at all;
  * a policy whose preview is a movie still shows a `<video>`;
  * and the card in the catalogue grid does the same thing the page does.

    .venv/bin/python tools/test_preview_images.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import PAGE_SIZE, app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def test_rule() -> None:
    print("1. 什么算图，什么算视频")
    for url in ("a.gif", "A.GIF", "media/preview.webp", "clip.gif"):
        show(f"{url} 算图", catalog.is_image_preview(url))
    for url in ("a.mp4", "a.webm", "a.mov", "a.mkv", "a.avi", "", "preview"):
        show(f"{url or '(空)'} 不算图", not catalog.is_image_preview(url))


def test_resolution_order() -> None:
    print("2. 真机那套顺序没被改坏")
    show("有视频就用视频", catalog.resolve_preview(["clip.gif", "replay.mp4"]) == "replay.mp4",
         str(catalog.resolve_preview(["clip.gif", "replay.mp4"])))
    show("只有 gif 就用 gif", catalog.resolve_preview(["clip.gif"]) == "clip.gif")
    show("media/preview.mp4 仍然排第一",
         catalog.resolve_preview(["clip.gif", "media/preview.mp4"]) == "media/preview.mp4")
    show("没有预览就是没有", catalog.resolve_preview([]) is None)


def test_pages(client) -> None:
    entries = catalog.load_catalogue()
    pictures = [e for e in entries if e.preview_is_image]
    movies = [e for e in entries if e.preview_url and not e.preview_is_image]

    print(f"3. 目录里有 {len(pictures)} 条预览是图的，{len(movies)} 条是视频的")
    if not pictures:
        show("本地目录里没有图预览的策略（跳过渲染检查）", True, "skipped")
        return
    if not movies:
        show("本地目录里没有视频预览的策略（跳过渲染检查）", True, "skipped")
        return

    entry = pictures[0]
    src = f"/hf/{entry.repo_id}/resolve/main/{entry.preview_url}"
    r = client.get(f"/p/{entry.slug}")
    show(f"{entry.slug} -> 200", r.status_code == 200, str(r.status_code))
    html = r.text
    show("页面用的是 <img>", f'<img class="video" src="{src}"' in html)
    show("页面里没有 <video>", "<video" not in html)
    show("图有 alt", f'<img class="video" src="{src}"' in html and "alt=" in html)
    show("说明写的是预览图", "预览图" in html)

    print("4. 视频预览仍然是视频")
    movie = movies[0]
    msrc = f"/hf/{movie.repo_id}/resolve/main/{movie.preview_url}"
    html = client.get(f"/p/{movie.slug}").text
    show(f"{movie.slug} 用的还是 <video>", f'<video class="video" src="{msrc}"' in html)
    show("视频页里没有 <img class=\"video\">", '<img class="video"' not in html)
    show("说明写的是预览视频", "预览视频" in html)

    print("5. 目录里的卡片也是一样的做法")
    index = entries.index(entry)
    page = index // PAGE_SIZE + 1
    html = client.get(f"/?page={page}").text
    show(f"第 {page} 页 200", bool(html))
    show("卡片用的是 <img>", f'<img src="{src}"' in html)
    show("卡片里没有 <video src=\"/hf/", f'<video src="{src}"' not in html)
    show("卡片里的图有 alt", f'<img src="{src}"' in html and "alt=" in html)


def main() -> int:
    db.init_db()
    test_rule()
    test_resolution_order()
    with TestClient(app) as client:
        test_pages(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
