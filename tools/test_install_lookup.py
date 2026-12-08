#!/usr/bin/env python3
"""How a policy is looked up by name, and how the installer asks for it.

The catalogue has policy *names* that are not safe to put in a URL: spaces
("Amour Impossible"), parentheses ("Kick (right foot)"), Chinese characters.
Fifty-five of the 1305 policies have a name like that. curl refuses such a
URL outright --

    curl: (3) URL rejected: Malformed input to a URL function

-- so `i.sh -- "Amour Impossible"` never reached the catalogue at all. The
name now goes in a query parameter, which the client encodes for free.

Three things have to hold at once:

  * the site answers a name in a query parameter, and answers it with the same
    plan the path form gives;
  * a name nobody claims is still a 404, in the query form too;
  * i.sh really asks that way, end to end -- against a stub site, with a
    policy whose name has a space and parentheses in it.

And the plan an agent is told to execute -- `install.json`, the one with the
argv arrays -- needs a query form of its own, because that is the one the map
for agents points at.

The app runs in-process and the stub site is a thread, so no server is
needed:

    .venv/bin/python tools/test_install_lookup.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
I_SH = ROOT / "app" / "static" / "i.sh"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


# --------------------------------------------------------------------------- api


def test_query_form(entries, client) -> None:
    print("1. 查询参数形式的 /api/policy")
    spaced = [e for e in entries if e.name != e.slug and re.search(r"[^A-Za-z0-9._-]", e.name)]
    show("目录里确实有名字带空格/括号的策略", bool(spaced), f"{len(spaced)} 条")

    wrong = []
    for entry in spaced[:20]:
        r = client.get("/api/policy", params={"policy": entry.name})
        if r.status_code != 200:
            wrong.append(f"{entry.slug}: HTTP {r.status_code}")
            continue
        # The path form answers with the plan itself; `repo` sits at the top
        # level, not under a "policy" key (that is the install.json shape).
        got = r.json().get("repo")
        if got != entry.repo_id:
            wrong.append(f"{entry.slug}: 拿到了 {got}")
    show(f"抽查 {len(spaced[:20])} 条带空格的名字，仓库都对得上", not wrong,
         "; ".join(wrong[:3]))

    r = client.get("/api/policy", params={"policy": "definitely-not-a-policy-xyz"})
    show("查不到的名字 -> 404", r.status_code == 404, f"got {r.status_code}")
    r = client.get("/api/policy")
    show("不带参数 -> 404", r.status_code == 404, f"got {r.status_code}")

    if entries:
        entry = entries[0]
        a = client.get("/api/policy", params={"policy": entry.slug})
        b = client.get(f"/api/policy/{entry.slug}")
        show("按 slug 查，两种形式答案一样",
             a.status_code == 200 and a.json() == b.json())


# --------------------------------------------------------------------------- install.json


def test_install_json_query_form(entries, client) -> None:
    """The install plan needs the query form too.

    The path form (`/api/policy/<name>/install.json`) works when the client
    percent-encodes the name, but the map for agents points at it in a form
    that gets pasted raw: a name with a space in it is not a path segment, and
    curl refuses the URL outright. So the plan an agent is told to fetch needs
    a query form of its own -- the one this file's first section added for the
    plan itself.
    """
    print("4. 安装计划的查询参数形式")
    spaced = [e for e in entries if e.name != e.slug and re.search(r"[^A-Za-z0-9._-]", e.name)]
    show("目录里确实有名字带空格/括号的策略", bool(spaced), f"{len(spaced)} 条")

    wrong = []
    for entry in spaced[:20]:
        r = client.get("/api/policy/install.json", params={"policy": entry.name})
        if r.status_code != 200:
            wrong.append(f"{entry.slug}: HTTP {r.status_code}")
            continue
        got = (r.json().get("policy") or {}).get("repo")
        if got != entry.repo_id:
            wrong.append(f"{entry.slug}: 拿到了 {got}")
    show(f"抽查 {len(spaced[:20])} 条带空格的名字，安装计划都对得上", not wrong,
         "; ".join(wrong[:3]))

    if entries:
        entry = entries[0]
        a = client.get("/api/policy/install.json", params={"policy": entry.slug})
        b = client.get(f"/api/policy/{entry.slug}/install.json")
        show("按 slug 查，两种形式答案一样",
             a.status_code == 200 and a.json() == b.json())

    r = client.get("/api/policy/install.json", params={"policy": "definitely-not-a-policy-xyz"})
    show("查不到的名字 -> 404", r.status_code == 404, f"got {r.status_code}")
    r = client.get("/api/policy/install.json")
    show("不带参数 -> 404，而且说清楚要什么",
         r.status_code == 404 and "policy" in r.text, f"got {r.status_code}")

    map_text = client.get("/llms.txt").text
    show("地图指向查询参数形式", "/api/policy/install.json?policy=" in map_text)
    show("地图不再指向把名字拼进路径的形式",
         "/api/policy/<策略名>/install.json" not in map_text)


# --------------------------------------------------------------------------- i.sh


def test_installer_source() -> None:
    print("2. i.sh 得用查询参数，而不是把名字塞进路径")
    text = I_SH.read_text(encoding="utf-8")
    show("i.sh 里有 --data-urlencode", "--data-urlencode" in text)
    show("i.sh 不再把名字直接拼进路径",
         "$SITE/api/policy/$POLICY_NAME" not in text)
    show("i.sh 指向 /api/policy", '"$SITE/api/policy"' in text)


# --------------------------------------------------------------------------- end to end

REQUESTS: list[str] = []

PLAN = {
    "policy": {
        "name": "Amour Impossible",
        "repo": "apirrone/microduck-amour-impossible",
        "install_class": "B",
        "slot": "walk",
        "duration_s": None,
        "period_s": None,
        "period_text": None,
        "trained_period_s": None,
        "end_phase": 0.7,
        "trigger": "（不用按钮 —— 用手柄推杆走）",
        "bind": "",
        "slug": "amour-impossible",
    },
    "steps": [],
    "verify": [],
    "warnings": [],
    "manifest_problems": [],
    "class_mismatch": False,
    "safety": "",
    "notes": [],
    "block": "",
    "site": "https://microduck.20231114.xyz",
}


class StubSite(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        REQUESTS.append(self.path)
        # The plan the API would answer with, flattened the way the older
        # /api/policy/<name> form answers it: class and slot at the top.
        payload = {
            "class": "B",
            "label": "走路的动作",
            "name": "Amour Impossible",
            "repo": "apirrone/microduck-amour-impossible",
            "slot": "walk",
            "duration_s": None,
            "period_s": None,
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
            # The other policies that go by this name -- last, the way the site
            # sends it. Every one of them has a name, a slug and a repo of its
            # own, and those keys are the ones the installer reads.
            "same_name": [
                {
                    "name": "Amour Impossible",
                    "slug": "amour-impossible-final",
                    "repo": "someone-else/microduck-amour-impossible",
                    "owner": "someone-else",
                    "url": "https://microduck.20231114.xyz/p/amour-impossible-final",
                },
            ],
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


def test_installer_end_to_end() -> None:
    print("3. i.sh 端到端：带空格和括号的策略名")
    shell = _find_sh()
    if not shell:
        show("找得到 sh（这台机器上没有，跳过端到端）", True, "skipped")
        return

    server = ThreadingHTTPServer(("127.0.0.1", 0), StubSite)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        bindir = Path(tmp) / "bin"
        bindir.mkdir()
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

        name = "Kick (right foot)"
        proc = subprocess.run(
            [shell, str(I_SH), name, "--dry-run"],
            capture_output=True, text=True, env=env, cwd=tmp,
            # The installer writes Chinese; the shell does not care what the
            # machine's console encoding is.
            encoding="utf-8", errors="replace",
        )
        out = proc.stdout + proc.stderr

    server.shutdown()

    show("i.sh 跑完了，没有报错", proc.returncode == 0,
         (out.strip().splitlines() or [""])[-1][:120])
    show("i.sh 问站点用的是查询参数",
         any("policy=" in r for r in REQUESTS), " / ".join(REQUESTS[:3]))
    asked = [urllib.parse.parse_qs(urllib.parse.urlparse(r).query).get("policy", [""])[0]
             for r in REQUESTS if "policy=" in r]
    show("站点收到的是完整的策略名", name in asked, str(asked[:3]))
    show("输出里有正确的仓库", "apirrone/microduck-amour-impossible" in out)
    show("输出里有正确的类别", "走路的动作" in out or "类别：B" in out)
    show("最后那个链接用的是 slug，不是带空格的名字",
         "/p/amour-impossible" in out and "/p/Kick (right foot)" not in out,
         out.strip().splitlines()[-1][:120] if out.strip() else "")

    # The name is shared with somebody else's policy, and the plan says so in
    # `same_name` -- a list of objects that carry a slug and a repo of their
    # own. The installer reads the plan with sed, and sed used to be greedy:
    # it took the LAST "repo" in the document, which is the other person's.
    # The robot then loaded a stranger's policy, and the script never said so.
    show("装的是站点的那个仓库，不是同名的别人的",
         "someone-else/microduck-amour-impossible" not in out,
         "装成了别人家的仓库" if "someone-else/microduck-amour-impossible" in out else "")
    show("最后那个链接不是同名的别人的",
         "/p/amour-impossible-final" not in out)

    # The name is shared, and the plan says so in `same_name`. The policy
    # page says so too, and the prompt tells an agent to ask the user which
    # one they meant -- but a person running the script is nobody to ask. The
    # script has to say it out loud, or it installs the first one in the
    # catalogue and says nothing about the other three.
    show("脚本说了这个名字不唯一", "名字不唯一" in out)
    show("说了还有几条同名", "还有 1 条策略也叫" in out)
    show("说了这次装的是哪一个", "apirrone/microduck-amour-impossible" in out)
    show("给了换一条的办法", "--repo" in out)
    show("指了策略页（那几条在页上列着）", "/p/amour-impossible" in out)


def test_the_plan_says_who_else_shares_the_name(entries, client) -> None:
    """A plan fetched by name has to say that the name was ambiguous.

    Thirty-odd names in this catalogue belong to more than one repository.
    The agent that asked for one of them gets one repository's plan and no
    hint that there were others -- so the plan says it, and names them.
    """
    print("5. 同名的策略，计划里得说清楚还有谁")
    by_name: dict[str, list] = {}
    for entry in entries:
        by_name.setdefault(entry.name, []).append(entry)
    shared = [group for group in by_name.values() if len(group) > 1]
    show("目录里确实有重名的策略", bool(shared), f"{len(shared)} 组")

    if shared:
        group = shared[0]
        r = client.get("/api/policy", params={"policy": group[0].name})
        show("按名字查得到", r.status_code == 200, f"got {r.status_code}")
        same = r.json().get("same_name")
        show("计划里有 same_name", isinstance(same, list), str(type(same)))
        # The name may resolve to a policy whose *slug* is that name (the slug
        # wins over the name -- it is the unique address), so compare against
        # the policy that was actually resolved, not against the first entry
        # that happens to carry the name.
        resolved_slug = r.json().get("slug")
        resolved = next((e for e in entries if e.slug == resolved_slug), None)
        listed = {other.get("slug") for other in (same or [])}
        expected = {
            other.slug
            for other in entries
            if resolved is not None
            and other.name == resolved.name
            and other.slug != resolved.slug
        }
        show("列出来的正是同名的其它几条", listed == expected,
             f"{sorted(listed)} vs {sorted(expected)}")
        show("每一条都带自己的地址和仓库",
             all(other.get("url") and other.get("repo") for other in (same or [])))

        # The installer reads this answer with sed, and sed matches from the
        # left. So the top-level "repo" and "slug" have to come BEFORE the
        # ones inside `same_name` -- otherwise "take the first match" reads
        # somebody else's policy. The plan puts them last, on purpose.
        text = r.text
        for key in ("repo", "slug"):
            value = r.json().get(key)
            at = text.find(f'"{key}":')
            want = text.find(f'"{key}":"{value}"')
            show(f'答案里第一个 "{key}" 就是顶层那个',
                 at >= 0 and at == want,
                 f"第一个在 {at}，顶层那个在 {want}")

    if entries:
        r = client.get(f"/api/policy/{entries[0].slug}/install.json")
        show("install.json 那份也有 same_name", "same_name" in r.json())


def main() -> int:
    db.init_db()
    entries = catalog.load_catalogue()
    if not entries:
        print("目录是空的（本地没有缓存），这轮测不了。先跑一次 refresh-catalog。")
        return 1

    test_query_form(entries, TestClient(app))
    test_install_json_query_form(entries, TestClient(app))
    test_the_plan_says_who_else_shares_the_name(entries, TestClient(app))
    test_installer_source()
    test_installer_end_to_end()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
