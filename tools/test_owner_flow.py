#!/usr/bin/env python3
"""验活线上站长的那一半：登录 → 拿到会话 cookie → 用 cookie 打开鸭子的页面。

这三步各自对应一个真修过的 bug：
  * `request.form()` 在同步端点里是 awaitable —— 端点不改 async 就 500
  * cookie 载荷里的时间戳带小数点，用 partition(".") 切签名会切在点上
  * cookie 的 Secure 标志得跟请求自己的 scheme 走
所以这条路径必须真的走一遍，不能只看 healthz。

用法（在服务器上）：
    OWNER_TOKEN=... .venv/bin/python tools/test_owner_flow.py
"""
from __future__ import annotations

import os
import sys

import httpx

BASE = os.environ.get("MD_BASE", "https://microduck.20231114.xyz")
TOKEN = os.environ.get("OWNER_TOKEN", "")
ROBOT = os.environ.get("MD_ROBOT", "accept-test-1")
# 鸭子自己的 token（app.cli add-robot 打印的那个），用来发心跳。
DUCK_TOKEN = os.environ.get("MD_TOKEN", "")
H = {"Authorization": f"Bearer {DUCK_TOKEN}"}
AGENT_ID = ""

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def main() -> int:
    global AGENT_ID
    if not TOKEN:
        print("没有 OWNER_TOKEN。", file=sys.stderr)
        return 2
    if not DUCK_TOKEN:
        print("没有 MD_TOKEN（鸭子的那个）。", file=sys.stderr)
        return 2

    print("0. 鸭子注册一次，拿到 agent_id")
    r = httpx.post(f"{BASE}/api/agent/v1/register", headers=H, json={
        "token": DUCK_TOKEN,
        "agent": {"robot_id": ROBOT, "robot_name": "验收用的鸭子", "board": "e2e"},
    }, timeout=20)
    show("register -> 200", r.status_code == 200, f"got {r.status_code} {r.text[:120]}")
    if r.status_code != 200:
        return 1
    AGENT_ID = r.json().get("agent_id", "")

    print("1. 登录页在")
    # 一个 client 走完整个流程 —— httpx.post() 是一次性的，每次调用都开新的
    # cookie jar，登录拿到的会话 cookie 会在下一次调用时丢掉（那就白测了）。
    # 所以下面 2–6 步全都用**同一个** client：没有会话 cookie 的话，
    # /owner/ducks 会（正确地）弹回登录页，测的就不是车主那一页了。
    with httpx.Client(follow_redirects=False) as c:
        r = c.get(f"{BASE}/owner/login", timeout=20)
        show("/owner/login -> 200", r.status_code == 200, f"got {r.status_code}")

        print("2. 错口令必须被拒")
        r = c.post(f"{BASE}/owner/login", data={"token": "nope"}, timeout=20)
        show("错口令 -> 401", r.status_code == 401, f"got {r.status_code}")
        show("错口令不发 cookie", len(r.cookies) == 0, f"cookies={list(r.cookies)}")

        print("3. 对口令换会话 cookie")
        r = c.post(f"{BASE}/owner/login", data={"token": TOKEN}, timeout=20)
        show("登录 -> 303", r.status_code == 303, f"got {r.status_code} {r.text[:120]}")
        show("发了会话 cookie", len(r.cookies) > 0, f"cookies={list(r.cookies)}")
        if r.status_code != 303:
            return 1
        raw = c.cookies.get("md_owner") or ""
        show("cookie 载荷是 owner|<过期>|<签名>", raw.startswith("owner|"), raw[:40])

        print("4. 拿 cookie 打开鸭子的页面")
        r = c.get(f"{BASE}/owner/ducks", timeout=20)
        show("/owner/ducks -> 200（没被弹回登录页）", r.status_code == 200, f"got {r.status_code}")
        if r.status_code == 200:
            show("页面里有这台鸭子的 id", ROBOT in r.text)
            show("页面里有鸭子的名字", "验收" in r.text or "鸭子" in r.text)
            show("页面写了遥控还没做", "规划中" in r.text)

        print("5. 鸭子报策略：协议说的形状（对象）")
        hb = {
            "agent_id": AGENT_ID,
            "health": {"state": "ok", "degraded": False},
            "policies": [{"name": "cmu43-walk", "repo": "youttiao/microduck-cmu43-walk", "class": "a"}],
            "armed_until": 0,
        }
        r = c.post(f"{BASE}/api/agent/v1/heartbeat", headers=H, json=hb, timeout=20)
        show("heartbeat -> 200", r.status_code == 200, f"got {r.status_code}")
        r = c.get(f"{BASE}/owner/ducks", timeout=20)
        show("车主页还是 200", r.status_code == 200, f"got {r.status_code}")
        show("页面显示了策略名", "cmu43-walk" in r.text)

        print("6. 鸭子报了别的形状：也不能把站长的页面打成 500")
        hb["policies"] = ["walk", "stand"]   # 不是协议说的形状
        r = c.post(f"{BASE}/api/agent/v1/heartbeat", headers=H, json=hb, timeout=20)
        show("heartbeat -> 200", r.status_code == 200, f"got {r.status_code}")
        r = c.get(f"{BASE}/owner/ducks", timeout=20)
        show("车主页还是 200", r.status_code == 200, f"got {r.status_code}")

    print("7. 站点看得见这只鸭子")
    h = httpx.get(f"{BASE}/healthz", timeout=20).json()
    print("    healthz.agent =", h.get("agent"))
    show("agent 开着", h.get("agent", {}).get("enabled") is True)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
