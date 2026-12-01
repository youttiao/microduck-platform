"""Admin CLI.

    python -m app.cli refresh-catalog [--force]
    python -m app.cli set-meta <repo> --zh "…" --walks no --falls "1/3" --licence "…"
    python -m app.cli get-meta <repo>
    python -m app.cli list
    python -m app.cli task-status <task_id> <待训|训练中|已发布|已上架> [--note "…"]
    python -m app.cli tasks [--class C]

Metadata lives in SQLite so it can be edited without touching a file that other
tools share.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import catalog, db, tasks
from .policy import CLASS_INFO


def cmd_refresh(args: argparse.Namespace) -> int:
    result = catalog.refresh(force=args.force)
    if result.get("error"):
        print(f"[catalog] 没刷新成：{result['error']}", file=sys.stderr)
        print(f"[catalog] 手上还有 {result.get('count', 0)} 条缓存", file=sys.stderr)
        return 1
    print(f"[catalog] {result.get('count', 0)} 个仓库，最新的 {result.get('count', 0)} 条")
    return 0


def cmd_set_meta(args: argparse.Namespace) -> int:
    fields = {
        "name": args.name,
        "zh": args.zh,
        "behaviour": args.behaviour,
        "walks": args.walks,
        "falls": args.falls,
        "spins": args.spins,
        "licence": args.licence,
        "preview_url": args.preview_url,
        "notes": args.notes,
        "period_s": args.period,
        "install_class": args.install_class,
    }
    if args.publish:
        fields["published"] = 1
    if args.unpublish:
        fields["published"] = 0
    fields = {k: v for k, v in fields.items() if v is not None}
    if not fields:
        print("没有要写的字段。", file=sys.stderr)
        return 2
    row = db.set_policy_meta(args.repo, **fields)
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


def cmd_get_meta(args: argparse.Namespace) -> int:
    row = db.get_policy_meta(args.repo)
    if row is None:
        print(f"没有 {args.repo} 的元数据。", file=sys.stderr)
        return 1
    print(json.dumps(row, ensure_ascii=False, indent=2))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的。先跑 `python -m app.cli refresh-catalog`。")
        return 0
    for entry in entries:
        info = CLASS_INFO.get(entry.klass, {})
        print(f"{entry.klass}  {entry.name:28s} {entry.repo_id:44s} {info.get('label', '')}")
    return 0


def cmd_task_status(args: argparse.Namespace) -> int:
    try:
        db.set_task_status(args.task_id, args.status, args.note)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"{args.task_id} → {args.status}")
    return 0


def cmd_tasks(args: argparse.Namespace) -> int:
    for task in tasks.all_tasks():
        if args.klass and task.klass != args.klass:
            continue
        print(f"{task.klass}  {task.status:6s}  {task.task_id:52s}  {task.train_command}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli", description="MicroDuck 策略库管理")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("refresh-catalog", help="重新从 Hugging Face 拉一次目录")
    p.add_argument("--force", action="store_true", help="忽略缓存新鲜度")
    p.set_defaults(func=cmd_refresh)

    p = sub.add_parser("set-meta", help="写某个策略的站点自有元数据")
    p.add_argument("repo", help="owner/microduck-<name>")
    p.add_argument("--name")
    p.add_argument("--zh", help="中文一句话")
    p.add_argument("--behaviour", help="行为分类：走路 / 舞蹈 / 跑 / 翻滚 …")
    p.add_argument("--walks", help="会不会走动：会 / 不会 / 原地")
    p.add_argument("--falls", help="会不会摔：不会 / 约 1/3 / 未知")
    p.add_argument("--spins", help="会不会原地转")
    p.add_argument("--licence")
    p.add_argument("--preview-url")
    p.add_argument("--notes")
    p.add_argument("--period", type=float, help="class C 的 ground_pick_period（秒）")
    p.add_argument("--install-class", choices=["A", "B", "C", "S"], help="覆盖自动判定的安装类别")
    p.add_argument("--publish", action="store_true")
    p.add_argument("--unpublish", action="store_true")
    p.set_defaults(func=cmd_set_meta)

    p = sub.add_parser("get-meta", help="看某个策略的元数据")
    p.add_argument("repo")
    p.set_defaults(func=cmd_get_meta)

    p = sub.add_parser("list", help="列出目录里的策略")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("task-status", help="改训练任务板上的状态")
    p.add_argument("task_id")
    p.add_argument("status", choices=list(db.TASK_STATUSES))
    p.add_argument("--note")
    p.set_defaults(func=cmd_task_status)

    p = sub.add_parser("tasks", help="列出训练任务")
    p.add_argument("--class", dest="klass", choices=["A", "B", "C", "S"])
    p.set_defaults(func=cmd_tasks)

    args = parser.parse_args(argv)
    db.init_db()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
