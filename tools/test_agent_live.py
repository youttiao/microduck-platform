#!/usr/bin/env python3
"""端到端验收：对着**真跑着的**站点走一遍 agent 协议。

`tools/test_agent_flow.py` 验的是协议规则（该拒的都拒了）。这个验的是**活的**
那条路：站点起没起、token 认不认、命令排得进去、agent 领得到、结果回得来、
站长页面看不看得见这台鸭子。

在服务器上跑（它得能访问那个站点）：

    cd /opt/microduck-platform
    .venv/bin/python -m app.cli add-robot --name 验收 --robot-id accept-test-1
    # 把上面打印的那个 token 填进来
    MD_TOKEN=mdk_... .venv/bin/python tools/test_agent_live.py

    # 验完记得吊销
    .venv/bin/python -m app.cli revoke-robot accept-test-1

也可以对着公网站点跑：

    MD_BASE=https://microduck.20231114.xyz MD_TOKEN=mdk_... \
        .venv/bin/python tools/test_agent_live.py

**撞上服务重启会自动重试。** 别的会话推 main 时 CI 会重启这个服务，
那几秒里连接会被拒 —— 那是部署，不是 bug。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import httpx

BASE = os.environ.get("MD_BASE", "http://127.0.0.1:8790").rstrip("/")
API = BASE + "/api/agent/v1"
TOKEN = os.environ.get("MD_TOKEN", "")
ROBOT = os.environ.get("MD_ROBOT", "accept-test-1")


def _app_dir() -> str:
    """Where the website's package lives — the CLI is run from there.

    `python -m app.cli` only finds the package if the working directory holds
    it. The obvious guess (this script's parent's parent) is wrong whenever the
    script is copied somewhere else — which is exactly what happens when it is
    run from /tmp on the server. So: the explicit override first, then any
    directory that actually has the package in it.
    """
    override = os.environ.get("MD_APP_DIR")
    if override:
        return override
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isdir(os.path.join(here, "app")):
        return here
    cwd = os.getcwd()
    if os.path.isdir(os.path.join(cwd, "app")):
        return cwd
    return here


CLI_DIR = _app_dir()

failed = 0


def post(path: str, **kw):
    """POST，撞上服务重启就等它起来重试。"""
    last = None
    for _ in range(12):
        try:
            return httpx.post(f"{API}{path}", **kw)
        except httpx.ConnectError as exc:
            last = exc
            time.sleep(2)
    raise last


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app.cli", *args],
        capture_output=True, text=True, cwd=CLI_DIR,
    )


def main() -> int:
    if not TOKEN:
        print("没有 MD_TOKEN。先 `app.cli add-robot` 拿一个。", file=sys.stderr)
        return 2

    headers = {"Authorization": f"Bearer {TOKEN}"}

    print("1. register")
    r = post("/register", headers=headers, json={
        "token": TOKEN,
        "agent": {"robot_id": ROBOT, "robot_name": "验收用的鸭子", "board": "e2e"},
    }, timeout=20)
    show("register 返回 200", r.status_code == 200, f"got {r.status_code} {r.text[:120]}")
    if r.status_code != 200:
        return 1
    reg = r.json()
    agent_id = reg["agent_id"]
    print(f"    agent_id = {agent_id}")

    print("2. 错 token 必须被拒")
    r = post("/register", headers={"Authorization": "Bearer nope"},
             json={"token": "nope", "agent": {"robot_id": ROBOT}}, timeout=20)
    show("错 token -> 401", r.status_code == 401, f"got {r.status_code}")

    print("3. 站点给这台鸭子排一条命令")
    out = cli("queue", ROBOT, "policy.list")
    show("queue 成功", out.returncode == 0, out.stderr.strip()[:200])
    print("   ", out.stdout.strip().replace("\n", "\n    "))

    print("4. agent 领命令")
    r = post("/poll", headers=headers, json={
        "agent_id": agent_id,
        "state": {"armed": False, "posture": "standing"},
    }, timeout=40)
    show("poll 返回 200", r.status_code == 200, f"got {r.status_code}")
    cmds = r.json().get("commands", [])
    show("领到 1 条命令", len(cmds) == 1, f"got {len(cmds)}")
    if not cmds:
        return 1
    cmd = cmds[0]
    print("    ", json.dumps(cmd, ensure_ascii=False)[:300])
    show("命令有 nonce", bool(cmd.get("nonce")))
    show("命令有过期时间", bool(cmd.get("expires_at")))
    show("命令有 id", bool(cmd.get("id")))
    # 信封里的字段叫 id，回报结果时叫 command_id —— 鸭子端 agent 就是这么转的
    command_id = cmd["id"]

    print("5. 同一条命令不会再发第二次")
    r2 = post("/poll", headers=headers, json={"agent_id": agent_id}, timeout=40)
    again = r2.json().get("commands", [])
    show("第二次 poll 不给同一条", all(c["id"] != command_id for c in again), f"got {len(again)}")

    print("6. agent 回报结果")
    r = post("/result", headers=headers, json={
        "agent_id": agent_id, "command_id": command_id,
        "status": "ok", "note": "端到端验收跑通了",
    }, timeout=20)
    show("result 返回 200", r.status_code == 200, f"got {r.status_code} {r.text[:120]}")

    print("7. 坏状态必须被拒")
    r = post("/result", headers=headers, json={
        "agent_id": agent_id, "command_id": command_id, "status": "whatever",
    }, timeout=20)
    show("乱写的 status -> 400", r.status_code == 400, f"got {r.status_code}")

    print("8. 心跳")
    r = post("/heartbeat", headers=headers, json={
        "agent_id": agent_id,
        "health": {"version": "1.2.3", "battery": 4.1},
        "policies": ["walk", "stand"],
        "armed_until": 0,
    }, timeout=20)
    show("heartbeat 返回 200", r.status_code == 200, f"got {r.status_code}")

    print("9. 站点自己看得见这台鸭子")
    h = httpx.get(f"{BASE}/healthz", timeout=10).json()
    print("    healthz.agent =", json.dumps(h.get("agent"), ensure_ascii=False))
    show("agent 已启用", h.get("agent", {}).get("enabled") is True)
    show("机器人 ≥ 1", h.get("agent", {}).get("robots", 0) >= 1)

    print("10. 命令历史里有刚才那条")
    out = cli("history", ROBOT)
    show("history 有输出", out.returncode == 0 and out.stdout.strip() != "", out.stderr[:120])
    print("   ", out.stdout.strip()[:400])

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
