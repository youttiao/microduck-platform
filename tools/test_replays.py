#!/usr/bin/env python3
"""三维回放：网站这一侧该保证的事。

模拟器仓库里的 `tools/verify_replays.py` 检查数据本身；这里检查网站有没有把
它用对，以及缺口有没有被藏起来：

  * 本站发布的每一条策略都要有三维回放，除非在 `tools/replay_pending.json`
    里写明了为什么还没有 —— 这条查的是线上目录，不是那份可能过期的目标清单；
  * 每条回放的资源地址都带版本号。nginx 和 Cloudflare 对 /assets/ 是 30 天
    immutable，不带版本号的地址会一直发旧文件；
  * 缺回放时，详情页和目录页都要把缺口说出来，而不是让那一段悄悄消失。

应用在进程内跑，不需要起服务：

    .venv/bin/python tools/test_replays.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, replays  # noqa: E402
from app.main import app  # noqa: E402

REPLAY_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "replay"
PENDING = Path(__file__).resolve().parent / "replay_pending.json"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def pending_slugs() -> set[str]:
    """Slugs somebody has explicitly said have no replay yet, and why.

    A list of strings, or an object with a `pending` list. Absent means none.
    """
    try:
        data = json.loads(PENDING.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if isinstance(data, dict):
        data = data.get("pending") or []
    return {str(item) for item in data}


def main() -> int:
    index = json.loads((REPLAY_DIR / "index.json").read_text(encoding="utf-8"))
    policies = index.get("policies") or {}
    have = set(policies)

    show("索引里有回放", bool(have), f"{len(have)} 条")
    show("slugs_with_replay() 跟索引一致", replays.slugs_with_replay() == have)

    entries = catalog.load_catalogue()
    ours = {entry.slug for entry in entries if entry.ours}
    gaps = sorted(ours - have - pending_slugs())
    show("本站发布的策略都有三维回放（或在 replay_pending.json 里写明）",
         not gaps,
         f"缺：{'、'.join(gaps)}" if gaps else f"{len(ours)} 条都有")

    # A resource URL without a version is served stale for a month.
    unversioned = []
    for slug in sorted(have):
        info = replays.for_policy(slug)
        if info is None:
            unversioned.append(f"{slug}：没有回放信息")
            continue
        for key in ("sceneUrl", "posesUrl", "threeUrl"):
            if "?v=" not in (info.get(key) or ""):
                unversioned.append(f"{slug}：{key} 没有版本号")
    show("每条回放的资源地址都带版本号", not unversioned, "；".join(unversioned[:3]))

    # The deep checks live in the simulator's verifier; this is the cheap half,
    # and it catches a deploy that dropped or truncated a file.
    problems = []
    for slug, entry in sorted(policies.items()):
        try:
            doc = json.loads((REPLAY_DIR / entry["file"]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{slug}：读不到 {entry['file']}（{exc}）")
            continue
        try:
            if (REPLAY_DIR / doc["poseFile"]).stat().st_size != doc["poseBytes"]:
                problems.append(f"{slug}：位姿文件大小和说明对不上")
        except OSError:
            problems.append(f"{slug}：位姿文件不在")
        camera = doc.get("camera") or {}
        if not camera.get("file") or not (REPLAY_DIR / camera["file"]).is_file():
            problems.append(f"{slug}：没有相机文件，网页没法从视频机位起步")
        if not (REPLAY_DIR / f"scene-{doc['scene']}.json").is_file():
            problems.append(f"{slug}：场景 {doc['scene']} 不在")
    show("每条回放的文件都在、大小对得上", not problems, "；".join(problems[:3]))

    show("网格的许可说明跟着数据走", (REPLAY_DIR / "LICENSE-MODELS.txt").is_file())

    with TestClient(app) as client:
        if have:
            slug = sorted(have)[0]
            response = client.get(f"/p/{slug}")
            show(f"/p/{slug} 有三维回放区块",
                 response.status_code == 200 and 'id="replay"' in response.text)

        # The same pages when the index has nothing in it. This is the state a
        # newly published policy is in, and it has to be visible rather than
        # looking like a policy that never had a 3D view.
        replays._cache["mtime"] = (REPLAY_DIR / "index.json").stat().st_mtime
        replays._cache["index"] = {}
        try:
            if ours:
                slug = sorted(ours)[0]
                response = client.get(f"/p/{slug}")
                show(f"/p/{slug} 没有回放时把缺口写出来",
                     response.status_code == 200 and "还没有 3D 回放" in response.text)
            response = client.get("/?ours=1")
            show("目录页也标出缺口",
                 response.status_code == 200 and "还没有 3D 回放" in response.text)
        finally:
            # A stale mtime makes the next read load the real index again.
            replays._cache["mtime"] = None
            replays._cache["index"] = {}

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
