#!/usr/bin/env python3
"""The Hub preview proxy: what it will serve, and what it will not.

The site fetches a policy's preview clip from the Hub and serves it back, so
a visitor whose route to the Hub is slow gets the clip anyway. The clip is
fetched once and kept on disk; after that the origin is not asked again.

What matters is the other half: this must not become a way to pull anything
off the Hub. It serves one file per policy -- the preview the catalogue
names -- and only for a repo the catalogue lists.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_hub_proxy.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db, hub  # noqa: E402
from app.main import app  # noqa: E402

failed = 0

CLIP = b"\x00\x00\x00\x18ftypmp42" + b"microduck-preview-bytes" * 40


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


class FakeHub(BaseHTTPRequestHandler):
    """A Hub that serves one clip and nothing else."""

    served = 0

    def do_GET(self) -> None:  # noqa: N802 - the name is the framework's
        type(self).served += 1
        if "missing" in self.path:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(CLIP)))
        self.end_headers()
        self.wfile.write(CLIP)

    def log_message(self, *args) -> None:
        pass


def main() -> int:
    db.init_db()

    entries = catalog.load_catalogue()
    with_preview = [e for e in entries if e.preview_url]
    if not with_preview:
        print("  ✘ 目录里没有一条带预览的策略 —— 这台机器的缓存是空的")
        return 1
    entry = with_preview[0]
    repo_id = entry.repo_id
    preview = entry.preview_url
    print(f"  （用 {repo_id} 的 {preview} 试）")

    server = HTTPServer(("127.0.0.1", 0), FakeHub)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # The module reads the Hub's address at request time, so pointing it at
    # the fake is enough.
    hub.HF_API = f"http://127.0.0.1:{port}"

    # The cache, though, must not be the app's own. This test picks a policy
    # the catalogue really lists, and it used to empty the real cache directory
    # and write its 932-byte fake clip to that policy's real cache path -- so a
    # developer who ran the tests was left with a warm cache deleted and a site
    # that served a clip the Hub never had, for as long as the file sat there.
    # A directory of its own costs nothing and keeps the test honest.
    cache_root = Path(tempfile.mkdtemp(prefix="hub-proxy-test-"))
    hub.HF_CACHE_DIR = cache_root
    hub._CACHE_BYTES = 0

    with TestClient(app) as client:
        url = f"/hf/{repo_id}/resolve/main/{preview}"

        r = client.get(url)
        show("目录里那条策略的预览 -> 200", r.status_code == 200, f"got {r.status_code}")
        show("拿到的就是那段预览", r.content == CLIP, f"{len(r.content)} bytes")
        show("类型是视频", r.headers.get("content-type", "").startswith("video/mp4"),
             r.headers.get("content-type", ""))

        # The Hub was asked exactly once, and the copy is on disk.
        show("只问了一次 Hub", FakeHub.served == 1, f"served {FakeHub.served}")
        cached = cache_root / repo_id.split("/", 1)[0] / repo_id.split("/", 1)[1] / preview
        show("落盘了", cached.is_file(), str(cached))

        # Now the Hub is gone: a second visit must still work.
        server.shutdown()
        r = client.get(url)
        show("Hub 断了也能出（走缓存）", r.status_code == 200, f"got {r.status_code}")
        show("内容一样", r.content == CLIP, f"{len(r.content)} bytes")

    # What it will not serve.
    server2 = HTTPServer(("127.0.0.1", 0), FakeHub)
    threading.Thread(target=server2.serve_forever, daemon=True).start()
    hub.HF_API = f"http://127.0.0.1:{server2.server_address[1]}"

    with TestClient(app) as client:
        r = client.get("/hf/nobody/nothing/resolve/main/media/preview.mp4")
        show("目录里没有的仓库 -> 404", r.status_code == 404, f"got {r.status_code}")

        r = client.get(f"/hf/{repo_id}/resolve/main/policy.onnx")
        show("不是预览的文件 -> 404", r.status_code == 404, f"got {r.status_code}")

        r = client.get(f"/hf/{repo_id}/resolve/main/%2e%2e%2f%2e%2e%2fetc%2fpasswd")
        show("想穿出去 -> 404", r.status_code == 404, f"got {r.status_code}")

        r = client.get(f"/hf/{repo_id}/resolve/main/missing.mp4")
        show("Hub 上没有这个文件 -> 404", r.status_code == 404, f"got {r.status_code}")

        r = client.get(f"/hf/{repo_id}/resolve/main/{preview}?x=1")
        show("带查询参数的同一个文件 -> 200", r.status_code == 200, f"got {r.status_code}")

    server2.shutdown()

    print("4. 预览打不开的时候，文案不能把原因说死")
    source = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(
        encoding="utf-8"
    )
    show("没有把「文件不是视频」写成事实",
         "仓库里那个文件不是能播放的视频" not in source)
    show("说了另一种可能（这次没拉下来）", "没拉下来" in source)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
