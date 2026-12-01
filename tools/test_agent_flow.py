#!/usr/bin/env python3
"""End-to-end check of the website half of the agent protocol.

Runs against a live server -- start one first:

    .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8790 &
    .venv/bin/python tools/test_agent_flow.py

It mints a throwaway robot, then walks the whole protocol: register, poll,
result, heartbeat -- and checks the refusals too, because a protocol that only
works when everything is right is not a protocol.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import agent, db  # noqa: E402

BASE = os.environ.get("MD_TEST_BASE", "http://127.0.0.1:8790")
PREFIX = "/api/agent/v1"

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  ✔ {name}")
    else:
        failed += 1
        print(f"  ✘ {name}  {detail}")


def mint(robot_id: str) -> str:
    """A token, the same way the CLI mints one."""
    token = agent.new_token()
    db.robot_put(robot_id, agent.token_hash(token), name=robot_id)
    return token


def post(path: str, token: str | None, body: dict) -> httpx.Response:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.post(f"{BASE}{PREFIX}{path}", json=body, headers=headers, timeout=60.0)


def main() -> int:
    robot_id = f"test-{int(time.time())}"
    token = mint(robot_id)

    print("register")
    r = post("/register", None, {"token": token, "agent": {"robot_id": robot_id, "robot_name": "Test"}})
    check("a valid token registers", r.status_code == 200, r.text)
    agent_id = r.json().get("agent_id", "")

    r = post("/register", None, {"token": "mdk_not_a_real_token", "agent": {"robot_id": robot_id}})
    check("a wrong token is refused", r.status_code == 401, r.text)
    check(
        "the refusal uses the protocol's error shape",
        r.json().get("error", {}).get("code") == "bad_token",
        r.text,
    )

    print("poll")
    r = post("/poll", token, {"agent_id": agent_id, "seq": 1, "state": {"armed": False}})
    check("a poll without a state block does not crash", r.status_code == 200, r.text)

    r = post("/poll", None, {"agent_id": agent_id})
    check("a poll without a token is refused", r.status_code == 401, r.text)

    r = post("/poll", token, {"agent_id": agent_id, "state": "not an object"})
    check("a state block of the wrong shape is refused", r.status_code == 400, r.text)

    print("commands")
    command = agent.queue_command(
        robot_id,
        "policy.install",
        {"name": "cmu43-walk", "repo": "youttiao/microduck-cmu43-walk", "class": "c", "period_s": 13.457143},
    )
    db.command_insert(command)

    r = post("/poll", token, {"agent_id": agent_id, "seq": 2})
    body = r.json()
    check("the queued command is handed over", len(body.get("commands", [])) == 1, r.text)
    envelope = (body.get("commands") or [{}])[0]
    check("the envelope has the fields the agent expects",
          all(k in envelope for k in ("id", "op", "args", "issued_at", "expires_at", "nonce")),
          str(envelope))
    check("the period keeps its exact digits", envelope.get("args", {}).get("period_s") == 13.457143,
          str(envelope.get("args")))

    r = post("/poll", token, {"agent_id": agent_id, "seq": 3})
    check("the same command is never handed over twice", r.json().get("commands") == [], r.text)

    # Two commands queued at once. The poll hands over one -- and the other
    # must still be QUEUED, waiting for its own poll. It used to be taken four
    # at a time and then only one was sent, so the rest were marked sent and
    # never delivered: queue two commands and the second vanished with no
    # trace, and the owner's page showed it as sent with no result.
    print("two commands at once")
    extra = []
    for n in ("cmu43-walk-b", "cmu43-walk-c"):
        cmd = agent.queue_command(
            robot_id,
            "policy.install",
            {"name": n, "repo": "youttiao/microduck-cmu43-walk", "class": "c", "period_s": 13.457143},
        )
        db.command_insert(cmd)
        extra.append(cmd)

    r = post("/poll", token, {"agent_id": agent_id, "seq": 4})
    handed = r.json().get("commands", [])
    check("a poll hands over one command", len(handed) == 1, r.text)

    rows = [db.command_get(c["command_id"]) for c in extra]
    statuses = sorted(row["status"] for row in rows if row is not None)
    check("the command that was not handed over is still queued",
          statuses == ["queued", "sent"], str(statuses))

    # tidy up: the one still queued would otherwise be handed over by a
    # later poll in this same run
    for row in rows:
        if row is not None and row["status"] == "queued":
            db.command_set_result(row["command_id"], "ok", {}, None)

    print("result")
    r = post("/result", token, {
        "agent_id": agent_id,
        "command_id": envelope["id"],
        "op": "policy.install",
        "status": "ok",
        "exit_code": 0,
        "note": "robotd was not told to re-read its config",
    })
    check("a result is accepted", r.status_code == 200, r.text)

    row = db.command_get(envelope["id"])
    check("the result is stored", row is not None and row["status"] == "ok", str(row))
    check("the note is kept", row is not None and row.get("note") is not None, str(row))

    r = post("/result", token, {"agent_id": agent_id, "command_id": envelope["id"], "status": "weird"})
    check("an unknown status is refused", r.status_code == 400, r.text)

    print("heartbeat")
    r = post("/heartbeat", token, {
        "agent_id": agent_id,
        "ts": int(time.time()),
        "uptime_s": 42,
        "health": {"state": "ok", "degraded": False},
        "policies": [{"name": "cmu43-walk", "repo": "youttiao/microduck-cmu43-walk", "class": "c"}],
    })
    check("a heartbeat is accepted", r.status_code == 200, r.text)

    robot = db.robot_get(robot_id)
    check("the duck counts as online after a heartbeat", agent.online(robot), str(robot))

    print("refusals")
    for op, args, why in [
        ("policy.install", {"name": "x", "repo": "someone/else", "class": "a"}, "a repo that is not ours"),
        ("policy.install", {"name": "x", "repo": "youttiao/microduck-x", "class": "c"}, "class c without a period"),
        ("policy.install", {"name": "x", "repo": "youttiao/microduck-x", "class": "c", "period_s": 900}, "a period out of range"),
        ("policy.install", {"name": "x; rm -rf /", "repo": "youttiao/microduck-x", "class": "a"}, "a name with a shell metacharacter"),
        ("policy.remove", {"name": "../etc/passwd"}, "a name with a path in it"),
        ("pad.bind", {"button": "z", "skill": "x"}, "a button the pad does not have"),
    ]:
        try:
            # queue_command is the real path: it validates the args AND the
            # repository's owner, which is the check that keeps this site from
            # being an open proxy onto somebody else's duck.
            agent.queue_command(robot_id, op, args)
            check(why + " is refused", False, "it was accepted")
        except agent.ProtocolError:
            check(why + " is refused", True)

    try:
        agent.queue_command(robot_id, "robot.move", {"vx": 0.5})
        check("an op that is not on the allowlist is refused", False, "it was accepted")
    except agent.ProtocolError:
        check("an op that is not on the allowlist is refused", True)

    print("revocation")
    db.robot_revoke(robot_id)
    r = post("/poll", token, {"agent_id": agent_id})
    check("a revoked token stops the agent", r.status_code == 410, r.text)

    # tidy up
    with db.db() as conn:
        conn.execute("DELETE FROM command WHERE robot_id = ?", (robot_id,))
        conn.execute("DELETE FROM robot WHERE robot_id = ?", (robot_id,))

    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
