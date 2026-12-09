"""Admin CLI.

    python -m app.cli refresh-catalog [--force]
    python -m app.cli set-meta <repo> --zh "…" --walks no --falls "1/3" --licence "…"
    python -m app.cli get-meta <repo>
    python -m app.cli list
    python -m app.cli task-status <task_id> <待训|训练中|已发布|已上架> [--note "…"]
    python -m app.cli tasks [--class C]
    python -m app.cli add-robot --name Woody [--robot-id duck-01]
    python -m app.cli robots
    python -m app.cli queue <robot_id> policy.install --arg name=cmu43-walk --arg repo=…
    python -m app.cli revoke-robot <robot_id>
    python -m app.cli training-archive
    python -m app.cli training-history

Metadata lives in SQLite so it can be edited without touching a file that other
tools share.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import agent, catalog, db, tasks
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


# --------------------------------------------------------------------------- robots


def cmd_add_robot(args: argparse.Namespace) -> int:
    """Mint a token for one duck. It is shown once, and never again."""
    robot_id = args.robot_id or args.name
    robot_id = robot_id.strip().lower().replace(" ", "-")
    if db.robot_get(robot_id):
        print(f"{robot_id} 已经在了。要换 token 就先 revoke-robot 再 add-robot。", file=sys.stderr)
        return 1

    token = agent.new_token()
    db.robot_put(robot_id, agent.token_hash(token), name=args.name, note=args.note)
    print(f"鸭子：{robot_id}")
    print(f"名字：{args.name}")
    print()
    print("这个 token 只显示这一次 —— 存的是它的哈希，站点没有明文：")
    print(f"    {token}")
    print()
    print("把它填进鸭子上的 agent 配置里。别贴到任何公开的地方。")
    return 0


def cmd_robots(args: argparse.Namespace) -> int:
    rows = db.robots()
    if not rows:
        print("还没有鸭子。`python -m app.cli add-robot --name Woody` 加一个。")
        return 0
    for row in rows:
        state = "离线"
        if agent.online(row):
            state = "在线"
        if row.get("revoked"):
            state = "已吊销"
        print(
            f"{row['robot_id']:20s} {state:6s} "
            f"{(row.get('name') or ''):16s} agent={row.get('agent_id') or '—'}"
        )
    return 0


def cmd_revoke_robot(args: argparse.Namespace) -> int:
    if db.robot_get(args.robot_id) is None:
        print(f"没有 {args.robot_id} 这台鸭子。", file=sys.stderr)
        return 1
    db.robot_revoke(args.robot_id, not args.unrevoke)
    print(f"{args.robot_id} → {'恢复' if args.unrevoke else '吊销'}")
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    robot = db.robot_get(args.robot_id)
    if robot is None:
        print(f"没有 {args.robot_id} 这台鸭子。", file=sys.stderr)
        return 1
    if robot.get("revoked"):
        print(f"{args.robot_id} 的 token 已经吊销了。", file=sys.stderr)
        return 1

    raw: dict = {}
    for pair in args.arg or []:
        key, _, value = pair.partition("=")
        if not _:
            print(f"--arg 要写成 key=value：{pair}", file=sys.stderr)
            return 2
        raw[key.strip()] = value.strip()

    try:
        command = agent.queue_command(args.robot_id, args.op, raw)
    except agent.ProtocolError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 2

    db.command_insert(command)
    print(f"{command['command_id']}  {command['op']}  →  {args.robot_id}")
    print(json.dumps(command["args"], ensure_ascii=False))
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    for row in db.command_history(args.robot_id, args.limit):
        note = f"  note: {row['note']}" if row.get("note") else ""
        print(f"{row['created_at']:.0f}  {row['status']:8s} {row['op']:16s} {row['command_id']}{note}")
    return 0


def cmd_training_archive(args: argparse.Namespace) -> int:
    """把现在这一轮抄进存档。

    训练箱下一次推送就会把状态文件盖掉，短片也会删掉。轮次跑完预算的时候
    站点自己会抄；这条命令是给中途停下来的那一轮用的。

    已经跑完、但下一轮已经把状态文件盖掉的那一轮，在 Hub 的历史里：
        python -m app.cli training-archive --revision <commit>
    """
    from . import training

    if args.file:
        try:
            data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"读不了 {args.file}：{exc}", file=sys.stderr)
            return 1
    elif args.revision:
        data = training.status_at(args.revision)
        if not data:
            print(f"读不到 {args.revision} 这一版的状态文件。", file=sys.stderr)
            return 1
    else:
        data = training.status(force=True)
        if not data:
            error = training.status_error()
            print(f"没读到训练箱的状态{('：' + error) if error else ''}。", file=sys.stderr)
            return 1

    items = data.get("runs")
    items = items if isinstance(items, list) else []
    source = str(data.get("source") or "")
    count = 0
    for run in items:
        if not isinstance(run, dict):
            continue
        if args.task_id and run.get("task_id") != args.task_id:
            continue
        row = training.archive_run(run, source, args.revision or "")
        if row:
            count += 1
            print(
                f"存档：{row.get('label') or row.get('task_id')}  "
                f"第 {row.get('iteration')} / {row.get('total_iters')} 轮"
            )
    if not count:
        print("没有要存档的轮次。")
    return 0


def cmd_training_history(args: argparse.Namespace) -> int:
    """看存档里有哪些轮。"""
    from . import training

    rows = training.archived_runs(limit=args.limit)
    if not rows:
        print("存档是空的。")
        return 0
    for row in rows:
        clip = "有短片" if row.get("clip") else "没有短片"
        print(
            f"{row.get('archived_at')}  {row.get('label') or row.get('task_id')}  "
            f"第 {row.get('iteration')} / {row.get('total_iters')} 轮  {clip}"
        )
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

    p = sub.add_parser("add-robot", help="给一台鸭子发一个 token（只显示一次）")
    p.add_argument("--name", required=True, help="它的名字，比如 Woody")
    p.add_argument("--robot-id", help="鸭子自己的 id。不写就用名字")
    p.add_argument("--note")
    p.set_defaults(func=cmd_add_robot)

    p = sub.add_parser("robots", help="列出所有鸭子")
    p.set_defaults(func=cmd_robots)

    p = sub.add_parser("revoke-robot", help="吊销一台鸭子的 token")
    p.add_argument("robot_id")
    p.add_argument("--unrevoke", action="store_true", help="恢复")
    p.set_defaults(func=cmd_revoke_robot)

    p = sub.add_parser("queue", help="给一台鸭子排一条命令")
    p.add_argument("robot_id")
    p.add_argument("op", choices=sorted(agent.OPS))
    p.add_argument("--arg", action="append", help="key=value，可以给多次")
    p.set_defaults(func=cmd_queue)

    p = sub.add_parser("history", help="看一台鸭子最近收到过什么命令")
    p.add_argument("robot_id")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("training-archive", help="把现在这一轮抄进存档")
    p.add_argument("--task-id", help="只抄某一个任务")
    p.add_argument("--file", help="从一份状态文件抄（本地路径）")
    p.add_argument("--revision", help="从 Hub 上某一版状态文件抄（commit）")
    p.set_defaults(func=cmd_training_archive)

    p = sub.add_parser("training-history", help="看存档里有哪些轮")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_training_history)

    args = parser.parse_args(argv)
    db.init_db()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
