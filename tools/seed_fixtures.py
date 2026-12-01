#!/usr/bin/env python3
"""Seed the local database with fixture policies, one per install class.

The real catalogue comes from Hugging Face. On a laptop with no HF token (or
while the Hub is rate-limiting us) there is nothing to show, so this writes
four policies into the cache -- one of each class -- plus their site metadata.

    .venv/bin/python tools/seed_fixtures.py
    .venv/bin/python tools/seed_fixtures.py --clear

The manifests below are the real schema-2 shape, with the fields the daemon
actually reads. They are for looking at the site, not for shipping.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402

FIXTURES = [
    {
        "repo_id": "youttiao/microduck-polite-bow",
        "manifest": {
            "schema_version": 2,
            "model_api": 1,
            "obs_len": 61,
            "action_len": 14,
            "robot": {"model": "microduck", "hw_rev": 1, "servos": "xl330", "control_hz": 50},
            "name": "polite-bow",
            "kind": "episodic",
            "duration_s": 4.0,
            "chain": False,
            "entry_pose": "standing",
            "description": "Bows from a two-foot stand and comes back up.",
            "command": {
                "encoding": "constant",
                "idle": [0.0, 0.0, 0.0],
                "twist": "unused (zeros)",
                "head": "unused (zeros)",
                "body": "unused (zeros)",
            },
            "training": {
                "task_id": "Mjlab-PoliteBow-Flat-MicroDuck",
                "repo": "youttiao/microduck_rl",
                "commit": "0bf9897",
                "branch": "bow",
                "dirty": False,
                "run": "youttiao/mjlab_microduck/abc123",
                "checkpoint": 3000,
                "exported": "2026-09-02T14:05:00Z",
            },
            "eval": {"license": "CC0-1.0", "install_class": "a"},
        },
        "meta": {
            "zh": "鞠一个躬，然后自己站回来。",
            "behaviour": "表达",
            "walks": "不会",
            "falls": "不会 —— 蹲下去再起来，不快不慢。",
            "spins": "不会",
            "licence": "CC0-1.0",
        },
    },
    {
        "repo_id": "youttiao/microduck-heavy-walk",
        "manifest": {
            "schema_version": 2,
            "model_api": 1,
            "obs_len": 61,
            "action_len": 14,
            "robot": {"model": "microduck", "hw_rev": 1, "servos": "xl330", "control_hz": 50},
            "name": "heavy-walk",
            "kind": "perpetual",
            "slot": "walk",
            "entry_pose": "standing",
            "description": "A walk that leans into every step.",
            "command": {
                "encoding": "constant",
                "idle": [0.0, 0.0, 0.0],
                "twist": "unused (zeros)",
                "head": "unused (zeros)",
                "body": "unused (zeros)",
            },
            "training": {
                "task_id": "Mjlab-Velocity-Flat-MicroDuck",
                "repo": "youttiao/microduck_rl",
                "commit": "a1b2c3d",
                "branch": "develop",
                "dirty": False,
                "run": "youttiao/mjlab_microduck/heavy01",
                "checkpoint": 2500,
                "exported": "2026-11-20T10:00:00Z",
            },
            "eval": {"license": "Apache-2.0", "install_class": "b"},
        },
        "slot_hint": "walk",
        "meta": {
            "zh": "每一步都往一边倒，像在赌气。装上之后走路就是这个脾气。",
            "behaviour": "走路",
            "walks": "会",
            "falls": "偶尔 —— 转弯太快的时候会。",
            "spins": "会 —— 推杆推到底就是原地转。",
            "licence": "Apache-2.0",
        },
    },
    {
        "repo_id": "youttiao/microduck-cmu43-walk",
        "manifest": {
            "schema_version": 2,
            "model_api": 1,
            "obs_len": 61,
            "action_len": 14,
            "robot": {"model": "microduck", "hw_rev": 1, "servos": "xl330", "control_hz": 50},
            "name": "cmu43-walk",
            "kind": "episodic",
            "duration_s": 9.42,
            "chain": False,
            "entry_pose": "standing",
            "description": "A retargeted human walk, 9.4 seconds.",
            "command": {
                "encoding": "phase",
                "period_s": 13.457143,
                "end_phase": 0.7,
                "idle": [0.0, 0.0, 0.0],
                "twist": "相位跑在 twist.vx / twist.vy",
                "head": "unused (zeros)",
                "body": "unused (zeros)",
            },
            "training": {
                "task_id": "Mjlab-Expressive-Cmu43T01Walk-MicroDuck",
                "repo": "youttiao/microduck_rl",
                "commit": "7574f08",
                "branch": "develop",
                "dirty": False,
                "run": "youttiao/mjlab_microduck/cmu43a1",
                "checkpoint": 1000,
                "exported": "2026-12-01T00:00:00Z",
            },
            "eval": {
                "license": "CMU Graphics Lab mocap — free for all uses",
                "install_class": "c",
                # The render report the publisher ships inside the manifest.
                # This is the real signature of a mistrained phase policy: the
                # move needs the whole phase, and the robot hands the control
                # back at 70% of it.
                "render": {
                    "install_class": "c",
                    "duration_s": 9.42,
                    "fell_over": False,
                    "fell_at_frame": None,
                    "handed_back": True,
                    "handed_back_at_phi": 0.6985,
                    "period_used_s": 13.457143,
                    "period_trained_s": 9.42,
                    "motion_completes_at_phi": 1.0,
                    "end_phase": 0.7,
                    "frames": 165,
                    "fps": 20,
                    "realtime_factor": 1.31,
                    "min_trunk_z": 0.0407,
                    "final_trunk_z": 0.0411,
                    "notes": [
                        "这条策略训练时的周期是 9.420s，动作要到相位 1.00 才播完，"
                        "而真机在 0.70 就交还控制权 —— 动作会被掐断。"
                        "用周期 13.457143s 重新训练才能装。",
                        "预览按周期 13.457143s 播放（也就是安装时要填进 robotd.toml 的那个数），"
                        "但策略是按 9.420000s 训练的。",
                    ],
                },
            },
        },
        "meta": {
            "zh": "从一段人类动捕重定向过来的走路，9.4 秒。",
            "behaviour": "走路",
            "walks": "会 —— 往前挪一小段，不走远。",
            "falls": "还说不准 —— 这条刚训完，还没在真机上试过。",
            "spins": "不会",
            "licence": "CMU Graphics Lab mocap — free for all uses",
            "period_s": 13.457,
        },
    },
    {
        "repo_id": "youttiao/microduck-sit-stand",
        "manifest": {
            "schema_version": 2,
            "model_api": 1,
            "obs_len": 61,
            "action_len": 14,
            "robot": {"model": "microduck", "hw_rev": 1, "servos": "xl330", "control_hz": 50},
            "name": "sit-stand",
            "kind": "scripted",
            "entry_pose": "standing",
            "description": "Sits down and stands back up.",
            "command": {
                "encoding": "posture_flag",
                "idle": [0.0, 0.0, 0.0],
                "twist": "标志位在 twist.vx",
                "head": "unused (zeros)",
                "body": "unused (zeros)",
            },
            "training": {
                "task_id": "Mjlab-SitStand-Flat-MicroDuck",
                "repo": "youttiao/microduck_rl",
                "commit": "77ffadf",
                "branch": "sitstand_no_fall_back",
                "dirty": False,
                "run": "youttiao/mjlab_microduck/vfhxgrum",
                "checkpoint": 2250,
                "exported": "2026-10-01T00:00:00Z",
            },
            "eval": {"license": "Apache-2.0", "install_class": "s"},
        },
        "meta": {
            "zh": "坐下，再站起来。坐下之后头还能转。",
            "behaviour": "坐下",
            "walks": "不会",
            "falls": "不会 —— 从下往上起来的时候有点慢。",
            "spins": "不会",
            "licence": "Apache-2.0",
        },
    },
]


def main() -> int:
    parser = argparse.ArgumentParser(description="写入测试用的策略")
    parser.add_argument("--clear", action="store_true", help="清空之后什么都不写")
    args = parser.parse_args()

    db.init_db()

    if args.clear:
        with db.db() as conn:
            conn.execute("DELETE FROM catalog_cache")
            conn.execute("DELETE FROM policy_meta")
        print("清空了。")
        return 0

    for fixture in FIXTURES:
        repo_id = fixture["repo_id"]
        tags = ["microduck", "robotics", "reinforcement-learning", "onnx"]
        slot_hint = fixture.get("slot_hint")
        if slot_hint:
            tags.append(f"microduck-slot:{slot_hint}")
        db.cache_put(
            repo_id,
            fixture["manifest"],
            {
                "files": ["policy.onnx", "manifest.json", "README.md"],
                "tags": tags,
                "front_matter_tags": tags,
                "slot_hint": slot_hint,
                "library_name": "microduck",
                "kind": "model",
                "preview": None,
            },
        )
        db.set_policy_meta(repo_id, **fixture["meta"])

    print(f"写了 {len(FIXTURES)} 条测试策略：")
    for fixture in FIXTURES:
        print(f"  {fixture['repo_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
