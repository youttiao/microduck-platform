#!/usr/bin/env python3
"""The owner's page: what it says when something went wrong.

Two things that page has to get right, and both are about not hiding a
failure behind a summary:

  * a duck that reports its policies in a shape the protocol does not
    describe must not take the whole page down
  * when a command failed, the robot's own words belong on the page. The
    upstream refusal reason arrives in stderr -- "refusing to write a config
    robotd would reject: ..." -- and it says exactly what is wrong, where
    the agent's own summary only says that something did.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_owner_page.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# The owner pages only exist when this is set, and it is read at import.
os.environ.setdefault("OWNER_TOKEN", "owner-page-test-token")

from fastapi.testclient import TestClient  # noqa: E402

from app import agent, db  # noqa: E402
from app.main import app  # noqa: E402

failed = 0

UPSTREAM_REFUSAL = (
    "refusing to write a config robotd would reject: "
    "policy.ground_pick_period is not a number\n"
)


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def main() -> int:
    db.init_db()
    robot_id = "owner-page-test"
    db.robot_put(robot_id, "hash-owner-page-test", name="页面测试鸭")

    # A command that failed, and the robot's own words about why.
    command = agent.queue_command(robot_id, "policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x",
        "class": "c", "period_s": "13.457143",
    })
    db.command_insert(command)
    db.command_set_result(command["command_id"], "failed", {
        "status": "failed",
        "exit_code": 1,
        "stdout": "",
        "stderr": UPSTREAM_REFUSAL,
        # The protocol says a `refused` and a `failed` result carry a reason.
        # For a phase install whose period could not be written, that reason
        # is the line the owner has to type -- so it belongs on the page.
        "reason": "the phase period could not be written: "
                  "sudo microduck-agent config --key policy.ground_pick_period "
                  "--value 13.457143",
    }, "装到 ground_pick 槽那一步失败了")

    # A command that worked, with what the agent had to say about it. The
    # note is the agent's own words -- it says what happened; the site's
    # copy says what state that leaves the duck in.
    #
    # The wording is the agent's, and the agent changes it. So the
    # assertion below pins a substring that means what we mean by it --
    # "the robot was told to re-read its config" -- not a whole sentence
    # that is theirs to edit.
    done = agent.queue_command(robot_id, "policy.install", {
        "name": "pick", "repo": "youttiao/microduck-x",
        "class": "c", "slot": "ground_pick", "period_s": "13.457143",
    })
    db.command_insert(done)
    db.command_set_result(done["command_id"], "ok", {
        "status": "ok",
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
    }, "the policy is installed and robotd was told to re-read its config. "
       "The reload interrupts what the duck is doing and ramps it to the home "
       "pose -- the standing one -- so a walking duck stops and settles; "
       "a duck that is sitting stays sitting.")

    with TestClient(app) as client:
        r = client.post("/owner/login", data={"token": "owner-page-test-token"},
                        follow_redirects=False)
        show("登录 -> 303", r.status_code == 303, f"got {r.status_code}")

        r = client.get("/owner/ducks")
        show("车主页 -> 200", r.status_code == 200, f"got {r.status_code}")
        show("上游的原话在页面上",
             "refusing to write a config robotd would reject" in r.text)
        show("agent 给的理由也在（要照着做的那一行）",
             "sudo microduck-agent config --key policy.ground_pick_period" in r.text)
        show("agent 自己的总结也在", "装到 ground_pick 槽那一步失败了" in r.text)
        show("这一条标成失败了", "failed" in r.text)
        show("成功那条的 note 也在（agent 自己的话）",
             "re-read its config" in r.text)
        show("遥控还是只有那一句实话", "规划中" in r.text)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
