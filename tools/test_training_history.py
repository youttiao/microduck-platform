#!/usr/bin/env python3
"""训练跑完之后，这一轮要留下来。

训练箱一次只跑一个策略：下一轮把状态文件盖掉，短片也从 Hub 上删掉。所以
一轮训完，必须当场把数字和短片抄一份 —— 否则最后那一次成功跟着训练箱一起
没了，站点上只剩一句「现在没有正在训的策略」。

这个脚本走全链路：塞一份假的状态文件进去，看它在跑的时候页面怎么写；把
迭代数推到最后一轮，看它是不是被抄进存档、页面是不是换成了「没有在训练」，
而那一轮的数字还在。

    .venv/bin/python tools/test_training_history.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

# Everything this script writes goes into a temporary directory: the site's own
# database and its clip cache are not a test bench.
TMP = Path(tempfile.mkdtemp(prefix="md-training-history-"))
os.environ["DB_PATH"] = str(TMP / "platform.db")
os.environ["HF_CACHE_DIR"] = str(TMP / "hub-cache")
os.environ["TRAINING_CLIP_DIR"] = str(TMP / "training-clips")
os.environ["TRAINING_WATCH_S"] = "3600"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import db, training  # noqa: E402
from app.main import app  # noqa: E402

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


SOURCE = "microduck_rl · 2026-12-08_13-08-47_flamingocyclehard_flat_hd1910"
CLIP = "flamingo-v2-ramp-it4499-stages.mp4"


def a_run(iteration: int, total: int = 4500) -> dict:
    return {
        "task_id": "Mjlab-FlamingoCycleHard-Flat-MicroDuck-HD1910",
        "label": "flamingo v2 · ramp 奖励（HD-1910）",
        "iteration": iteration,
        "total_iters": total,
        "updated_at": "2026-12-08 18:12",
        "instrument": "脚底接触传感器 + 脚踝位置",
        "clip": CLIP,
        "clip_label": "站右脚（左脚离地）",
        "sides": {
            "right_stance": {"mean_swing_clearance_mm": 158.4, "stance_down_frac": 1.0,
                             "swing_down_frac": 0.02},
            "left_stance": {"mean_swing_clearance_mm": 96.2, "stance_down_frac": 1.0,
                            "swing_down_frac": 0.08},
        },
        "single_support_pct": 94.1,
        "both_down_pct": 5.9,
        "fall_rate": 0.4,
        "note": "这一轮在修 ramp 奖励。",
        "trajectory": [
            {"iteration": 100, "best_mm": 152.0, "weak_mm": 74.0},
            {"iteration": 4499, "best_mm": 158.4, "weak_mm": 96.2},
        ],
        "published": {
            "label": "flamingo v1",
            "sides": {
                "right_stance": {"mean_swing_clearance_mm": 160.1},
                "left_stance": {"mean_swing_clearance_mm": 88.0},
            },
            "trajectory": [{"iteration": 4499, "weak_mm": 88.0}],
        },
    }


def put_status(runs: list[dict], source: str = SOURCE) -> None:
    """Put a status file in place, as if the training box had written it."""
    with training._lock:
        training._cache.update({
            "at": time.time(),
            "data": {"source": source, "updated_at": "2026-12-08 18:12", "runs": runs},
            "error": None,
            "stale": False,
        })


def test_a_run_in_flight_is_on_the_panel(client) -> None:
    print("1. 还在跑的一轮：面板上写着「训练中」")
    put_status([a_run(100)])
    page = client.get("/training")
    show("/training -> 200", page.status_code == 200, f"got {page.status_code}")
    show("写着「训练中 · 未上架」", "训练中 · 未上架" in page.text)
    show("写着任务名", "FlamingoCycleHard" in page.text)
    show("短片指向还没结束的预览", f"/training/preview/{CLIP}" in page.text)
    show("没有说「现在没有正在训的策略」", "现在没有正在训的策略" not in page.text)
    show("存档还是空的", not db.training_runs())


def test_a_run_that_is_not_over_is_not_archived(client) -> None:
    print("2. 预算没用完的一轮：不抄进存档")
    put_status([a_run(100)])
    training.sweep()
    show("存档还是空的", not db.training_runs())
    page = client.get("/training")
    show("面板上还是「训练中」", "训练中 · 未上架" in page.text)


def test_the_last_iteration_ends_the_run(client) -> None:
    print("3. 最后一轮跑完：这一轮就结束了")
    # 4500 轮的训练，最后一个检查点叫 4499 —— 轮数是从 0 数起的。
    show("4499 / 4500 算跑完了", training.budget_spent(a_run(4499)))
    show("4498 / 4500 还没跑完", not training.budget_spent(a_run(4498)))
    show("轮数认不出来的时候不当它跑完",
         not training.budget_spent({"iteration": "abc", "total_iters": 4500}))


def test_a_finished_run_is_kept(client) -> None:
    print("4. 训完的一轮：抄进存档，页面换状态")
    # 短片先放进缓存里，抄存档的时候就不用去 Hub 拉了。
    cached = Path(os.environ["HF_CACHE_DIR"]) / training.REPO.replace("/", "_") / CLIP
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"fake mp4")

    put_status([a_run(4499)])
    archived = training.sweep()
    show("抄进了存档", len(archived) == 1, f"got {len(archived)}")
    rows = db.training_runs()
    show("存档里有一行", len(rows) == 1, f"got {len(rows)}")
    if rows:
        row = rows[0]
        show("任务名对", row["task_id"].endswith("HD1910"), row["task_id"])
        show("轮数对", row["iteration"] == 4499, str(row["iteration"]))
        show("数字整块留下来了", row["payload"]["sides"]["left_stance"]["mean_swing_clearance_mm"] == 96.2)
        show("短片也留下来了", bool(row["clip"]), str(row["clip"]))

    page = client.get("/training")
    show("页面换成了「现在没有正在训的策略」", "现在没有正在训的策略" in page.text)
    show("不再写「训练中 · 未上架」", "训练中 · 未上架" not in page.text)
    show("留着「最近训完的」", "最近训完的" in page.text)
    show("数字还在页面上", "96.2" in page.text)
    show("短片指向存档里的那一份", "/training/archive/" in page.text)

    row_id = rows[0]["id"] if rows else 0
    clip = client.get(f"/training/archive/{row_id}/clip.mp4")
    show("存档的短片能取到", clip.status_code == 200, f"got {clip.status_code}")
    show("取到的是那一份", clip.content == b"fake mp4")
    missing = client.get("/training/archive/999999/clip.mp4")
    show("没有的存档是 404", missing.status_code == 404, f"got {missing.status_code}")


def test_a_run_that_moves_on_comes_back(client) -> None:
    print("5. 抄错了的：又往前走的轮子回到面板上")
    # 中途停下来的一轮是人手工抄进存档的。后来它又跑起来了 —— 那它就没完。
    put_status([a_run(100)])
    training.archive_run(a_run(100), SOURCE)
    show("已经在存档里", len(db.training_runs()) == 1)
    page = client.get("/training")
    show("抄进存档的那一轮不在面板上", "训练中 · 未上架" not in page.text)

    put_status([a_run(200)])
    training.sweep()
    show("存档被撤回了", not db.training_runs())
    page = client.get("/training")
    show("面板上又是「训练中」", "训练中 · 未上架" in page.text)


def test_the_archive_survives_the_next_run(client) -> None:
    print("6. 下一轮来了：上一轮的数字还在")
    put_status([a_run(4499)])
    training.sweep()
    # 训练箱换了内容：新一轮的状态文件把上一轮盖掉了。
    put_status([a_run(120)], source="microduck_rl · 2026-12-09_09-00-00_other_run")
    rows = db.training_runs()
    show("上一轮还在存档里", len(rows) == 1, f"got {len(rows)}")
    if rows:
        show("数字没丢", rows[0]["payload"]["sides"]["left_stance"]["mean_swing_clearance_mm"] == 96.2)
    page = client.get("/training")
    show("面板上是新一轮", "训练中 · 未上架" in page.text)
    show("存档里也还看得到上一轮", "最近训完的" in page.text)


def test_a_box_that_stopped_writing_is_not_training(client) -> None:
    print("7. 训练箱不写了：面板上就不再是「训练中」")
    put_status([a_run(100)], source="microduck_rl · 2026-12-09_09-00-00_other_run")
    with training._lock:
        training._cache["written_at"] = time.time() - 4 * 3600
    show("状态文件算旧了", training.status_outdated())
    page = client.get("/training")
    show("面板上写着「现在没有正在训的策略」", "现在没有正在训的策略" in page.text)
    show("说了训练箱多久没写", "小时没有写过来了" in page.text)
    show("不再写「训练中 · 未上架」", "训练中 · 未上架" not in page.text)

    # 训练箱醒了。
    with training._lock:
        training._cache["written_at"] = time.time()
    page = client.get("/training")
    show("训练箱醒了，面板上又是「训练中」", "训练中 · 未上架" in page.text)


def main() -> int:
    db.init_db()
    client = TestClient(app)
    test_a_run_in_flight_is_on_the_panel(client)
    test_a_run_that_is_not_over_is_not_archived(client)
    test_the_last_iteration_ends_the_run(client)
    test_a_finished_run_is_kept(client)
    test_a_run_that_moves_on_comes_back(client)
    test_the_archive_survives_the_next_run(client)
    test_a_box_that_stopped_writing_is_not_training(client)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
