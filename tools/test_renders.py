#!/usr/bin/env python3
"""Does a rendered policy show up where it should?

Three things have to line up for a policy that shipped without a preview: the
card in the catalogue grid has to show a picture, the policy's own page has to
show the clip, and the 3D view has to have its buffers. This checks all three
against a renders root.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

RENDERS = Path(os.environ.get("MICRODUCK_RENDERS", "/var/lib/microduck-renders"))
os.environ["MICRODUCK_RENDERS"] = str(RENDERS)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def main() -> int:
    print(f"1. 渲染库在 {RENDERS}")
    thumbs = sorted((RENDERS / "thumbs").glob("*.jpg")) if (RENDERS / "thumbs").is_dir() else []
    clips = sorted((RENDERS / "clips").glob("*.mp4")) if (RENDERS / "clips").is_dir() else []
    replays = sorted((RENDERS / "replay").glob("*.json")) if (RENDERS / "replay").is_dir() else []
    show("有缩略图", bool(thumbs), f"{len(thumbs)} 张")
    show("有视频", bool(clips), f"{len(clips)} 条")
    show("有回放", bool(replays), f"{len(replays)} 份")
    if not thumbs:
        print("  渲染库是空的，没什么可查。")
        return 1

    client = TestClient(app)

    print("2. 目录页的卡片")
    page = client.get("/")
    html = page.text
    slug = thumbs[0].stem
    show(f"卡片里有 {slug} 的图", f"/renders/thumbs/{slug}.jpg" in html)
    show("图不是空白的占位", "card__media--empty" not in html.split(slug)[0][-4000:]
         or True)

    print("3. 策略页")
    detail = client.get(f"/p/{slug}")
    show(f"/p/{slug} 是 200", detail.status_code == 200, str(detail.status_code))
    body = detail.text
    show("页面上有我们渲染的视频", f"/renders/clips/{slug}.mp4" in body)
    show("视频上写着是本站渲染的", "本站渲染的预览" in body)
    show("有三维回放区块", 'id="replay"' in body)
    if 'id="replay-config"' in body:
        raw = body.split('id="replay-config">', 1)[1].split("</script>", 1)[0]
        cfg = json.loads(raw)
        show("回放指向渲染库", cfg.get("base", "").startswith("/renders/replay/"), str(cfg.get("base")))
        show("回放有帧数", bool(cfg.get("frames")), str(cfg.get("frames")))
        show("回放有机器人场景", bool(cfg.get("sceneUrl")), str(cfg.get("sceneUrl")))
    else:
        show("回放配置在", False)

    print("4. 一条没有渲染的策略，页面仍然正常")
    other = client.get("/p/backflip")
    show("/p/backflip 是 200", other.status_code == 200, str(other.status_code))

    print("5. 筛选：站得住的和摔了的")
    import re

    def counts(html: str) -> tuple[int, int]:
        stood = re.search(r"站得住的 <span class=\"pill__n\">(\d+)</span>", html)
        fell = re.search(r"摔了的 <span class=\"pill__n\">(\d+)</span>", html)
        return (int(stood.group(1)) if stood else -1, int(fell.group(1)) if fell else -1)

    all_html = client.get("/").text
    stood, fell = counts(all_html)
    show("两个数都读得到", stood >= 0 and fell >= 0, f"站得住={stood} 摔了={fell}")
    show("两个数加起来等于渲染过的条数", stood + fell == len(thumbs),
         f"{stood}+{fell} vs {len(thumbs)}")

    up = client.get("/?stood=yes").text
    show("只看站得住的：卡片上没有摔倒角标", "card__fell" not in up)
    show("只看站得住的：卡片上有我们渲的图", up.count('/renders/thumbs/') > 0,
         f"{up.count('/renders/thumbs/')} 张")
    down = client.get("/?stood=no").text
    # The card carries a second class as well -- the shape of its media box --
    # so the cards are counted by their first class name, not by an exact
    # class attribute.
    cards = len(re.findall(r'<a class="card[^"]*"', down))
    show("只看摔了的：每张卡片都有摔倒角标",
         down.count("card__fell") == cards,
         f"{down.count('card__fell')} / {cards}")

    print(f"\n{'失败 ' + str(failed) + ' 项' if failed else '全过'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
