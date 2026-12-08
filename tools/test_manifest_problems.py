#!/usr/bin/env python3
"""A manifest the robot cannot read has to be said out loud, before installing.

About a hundred policies in the catalogue have a manifest the daemon reads as
blank: a `command.encoding` that is not one of the three it knows, an
`entry_pose` that is not standing or seated, a `command.idle` that is not
exactly three numbers, a `model_api` that is not 1. The robot does not refuse
those -- it reads the whole file as empty and runs the policy with every field
of it silently gone.

The policy page says so in a red box, and `install.json` carries the list.
But the two ways a policy actually gets installed did not: the command block
`/api/policy` (the shape i.sh reads) had no such field at all, and `i.sh`
never said a word.

So the command block carries `manifest_problems` now, and i.sh says what is
wrong and where to read the details -- before it installs anything.

    .venv/bin/python tools/test_manifest_problems.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
I_SH = ROOT / "app" / "static" / "i.sh"

# The marker on a catalogue card. Matched as a whole class name, not as a
# substring -- "card__warn--gone" must not pass for it.
CLASS_WARN = 'class="card__warn"'

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


# --------------------------------------------------------------------------- the API


def test_command_block_carries_the_problems(entries, client) -> None:
    print("1. 命令块（/api/policy）得说 manifest 有问题")
    broken = [e for e in entries if e.problems]
    show("目录里确实有 manifest 有问题的策略", bool(broken), f"{len(broken)} 条")

    if not broken:
        return

    entry = broken[0]
    r = client.get("/api/policy", params={"policy": entry.slug})
    show("按 slug 查得到 -> 200", r.status_code == 200, f"got {r.status_code}")
    payload = r.json()
    problems = payload.get("manifest_problems")
    show("命令块里有 manifest_problems", isinstance(problems, list), str(type(problems)))
    show("列出来的就是站点算出来的那几条",
         list(problems or []) == list(entry.problems),
         f"{len(problems or [])} vs {len(entry.problems)}")
    show("class_mismatch 也在", isinstance(payload.get("class_mismatch"), bool),
         str(type(payload.get("class_mismatch"))))

    # The path form answers the same thing.
    r2 = client.get(f"/api/policy/{entry.slug}")
    show("路径形式也带 manifest_problems",
         r2.status_code == 200 and r2.json().get("manifest_problems") == list(entry.problems))

    # The installer reads the answer by taking the first "repo" and the first
    # "slug" in it. So the top-level ones have to come before the ones inside
    # `same_name` -- adding a field must not push them out of the way.
    text = r.text
    for key in ("repo", "slug"):
        value = payload.get(key)
        at = text.find(f'"{key}":')
        want = text.find(f'"{key}":"{value}"')
        show(f'答案里第一个 "{key}" 还是顶层那个', at >= 0 and at == want,
             f"第一个在 {at}，顶层那个在 {want}")

    # `same_name` stays the last key: the installer counts the other policies
    # that go by this name by taking the tail of the answer from that key on.
    show("same_name 还是最后一个键",
         list(payload.keys())[-1] == "same_name", str(list(payload.keys())[-3:]))


def test_the_prompt_says_so(client) -> None:
    print("2. 安装说明书（/prompts/install.md）得说这件事")
    text = client.get("/prompts/install.md").text
    show("字段表里有 manifest_problems", "manifest_problems" in text)
    show("说了非空就别装", "别装" in text)
    show("说了真机会把 manifest 读成空的",
         "读成空的" in text or "当成空的" in text)


def test_the_catalogue_says_it_on_the_card(entries, client) -> None:
    """The catalogue has to say it too, not only the policy page.

    Ninety-nine of the policies in the catalogue have a manifest the robot
    reads as blank. The policy page says so in a red box -- but the card in
    the catalogue is what the reader chooses from, and a card that looks fine
    gets installed.
    """
    print("3. 目录卡片上得标出来")
    r = client.get("/")
    show("目录页 -> 200", r.status_code == 200, f"got {r.status_code}")
    html = r.text

    # Each card is an <a class="card ..." href="/p/<slug>"> ... </a>. The card
    # carries a second class as well -- the shape of its media box -- so the
    # match has to allow for it.
    parts = re.split(r'<a class="card[^"]*" href="/p/([^"]+)"', html)
    pairs = list(zip(parts[1::2], parts[2::2]))
    show("目录页上有卡片", bool(pairs), f"{len(pairs)} 张")

    by_slug = {e.slug: e for e in entries}
    mismatched = []
    for slug, body in pairs:
        entry = by_slug.get(slug)
        if entry is None:
            continue
        flagged = CLASS_WARN in body
        if flagged != bool(entry.problems):
            mismatched.append(
                f"{slug}: 标了={flagged}，实际有问题={bool(entry.problems)}"
            )
    show("每张卡片的标记跟策略自己的 manifest 对得上", not mismatched,
         "; ".join(mismatched[:3]))

    flagged_count = sum(1 for _, body in pairs if CLASS_WARN in body)
    show("页面上确实标出了有问题的那些", flagged_count > 0, f"{flagged_count} 张")
    show("标记上写的是人话，不是代码",
         "manifest 真机读不出来" in html)


# --------------------------------------------------------------------------- i.sh


class StubSite(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # What the site says about this policy's manifest. The test flips it.
    problems: list[str] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        payload = {
            "class": "B",
            "label": "步态",
            "name": "Amour Impossible",
            "repo": "apirrone/microduck-amour-impossible",
            "slot": "walk",
            "duration_s": None,
            "period_text": None,
            "trained_period_s": None,
            "end_phase": 0.7,
            "trigger": "（不用按钮 —— 用手柄推杆走）",
            "bind": "",
            "slug": "amour-impossible",
            "steps": [],
            "notes": [],
            "warnings": [],
            "block": "",
            "site": "https://microduck.20231114.xyz",
            "manifest_problems": list(self.problems),
            "class_mismatch": False,
            "same_name": [],
        }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _find_sh() -> str | None:
    """A POSIX shell to run the installer with.

    On Linux and macOS `sh` is simply there. On Windows it lives in Git's
    bin directory, which is not on PATH.
    """
    import shutil

    found = shutil.which("sh")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Git\bin\sh.exe",
        r"C:\Program Files (x86)\Git\bin\sh.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def _run_installer(shell: str, tmp: str, port: int) -> tuple[str, int]:
    """Run i.sh against the stub site, with a robotctl that always succeeds."""
    bindir = Path(tmp) / "bin"
    bindir.mkdir(exist_ok=True)
    fake = bindir / "robotctl"
    fake.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  health) echo 'ok' ;;\n"
        "  policy) echo '' ;;\n"
        "  configure) echo '' ;;\n"
        "  *) echo '' ;;\n"
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
        newline="\n",
    )
    fake.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["MICRODUCK_SITE"] = f"http://127.0.0.1:{port}"
    env["MICRODUCK_ROBOTD_SOCK"] = str(Path(tmp) / "robotd.sock")

    proc = subprocess.run(
        [shell, str(I_SH), "Amour Impossible", "--dry-run"],
        capture_output=True, text=True, env=env, cwd=tmp,
        # The installer writes Chinese; the shell does not care what the
        # machine's console encoding is.
        encoding="utf-8", errors="replace",
    )
    return proc.stdout + proc.stderr, proc.returncode


def test_the_installer_says_it_out_loud() -> None:
    print("4. i.sh 装之前得说 manifest 有问题")
    text = I_SH.read_text(encoding="utf-8")
    show("i.sh 读的是 manifest_problems 这个字段", "manifest_problems" in text)
    show("i.sh 里有 manifest_broken 这个判断", "manifest_broken" in text)

    shell = _find_sh()
    if not shell:
        show("找得到 sh（这台机器上没有，跳过端到端）", True, "skipped")
        return

    StubSite.problems = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubSite)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            clean, clean_rc = _run_installer(shell, tmp, port)
            StubSite.problems = [
                "`command.encoding` 写的是 `timeline` —— 真机只认 constant / phase / posture_flag。"
            ]
            dirty, dirty_rc = _run_installer(shell, tmp, port)
    finally:
        server.shutdown()

    show("两次都跑完了", clean_rc == 0 and dirty_rc == 0,
         f"exit {clean_rc} / {dirty_rc}")
    show("manifest 没问题的时候脚本不出声", "真机读不出来" not in clean,
         clean.strip().splitlines()[-1][:80] if clean.strip() else "")
    show("manifest 有问题的时候脚本说了", "真机读不出来" in dirty)
    show("说了装上去的可能不是想要的那个东西", "不是你想装的那个东西" in dirty)
    show("说了建议先别装", "先别装" in dirty)
    show("指了策略页（哪几处不对在那儿）", "/p/amour-impossible" in dirty)


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的（本地没有缓存），这轮测不了。先跑一次 refresh-catalog。")
        return 1

    client = TestClient(app)
    test_command_block_carries_the_problems(entries, client)
    test_the_prompt_says_so(client)
    test_the_catalogue_says_it_on_the_card(entries, client)
    test_the_installer_says_it_out_loud()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
