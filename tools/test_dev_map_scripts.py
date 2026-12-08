#!/usr/bin/env python3
"""The developer prompt's map of the self-checks must not drift.

`/prompts/dev.md` has a table: "you touched X -> look at these scripts". It
is the map a colleague reads before touching a file, so a script that is not
in that table is a script nobody runs.

The table had drifted for several rounds: every round added a script, and
none of them were added to the table. Twelve of thirty-four were unlisted --
including every template check, so a colleague editing a template was pointed
at nothing that would have caught them.

So: every script in `tools/` has to be named in that table, and the table
must not name a script that does not exist (that one rots the other way --
a script gets renamed and the map keeps pointing at a ghost).

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_dev_map_scripts.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def table_rows(prompt: str) -> list[str]:
    """The rows of the "you touched X -> look at these" table."""
    return [ln for ln in prompt.splitlines() if ln.startswith("| ") and "test_" in ln]


def main() -> int:
    scripts = sorted(p.name for p in TOOLS.glob("test_*.py"))

    with TestClient(app) as client:
        r = client.get("/prompts/dev.md")
        show("/prompts/dev.md -> 200", r.status_code == 200, f"got {r.status_code}")
        prompt = r.text

        print()
        print("1. 表里不许漏脚本")
        rows = table_rows(prompt)
        show("表在", bool(rows), f"{len(rows)} 行")
        mentioned = set(re.findall(r"test_[a-z0-9_]+\.py", prompt))
        missing = [s for s in scripts if s not in mentioned]
        show(f"{len(scripts)} 个脚本都在表里", not missing, " ".join(missing[:4]))

        print()
        print("2. 表里不许指着不存在的脚本")
        ghosts = sorted(s for s in mentioned if not (TOOLS / s).exists())
        show("没有幽灵脚本", not ghosts, " ".join(ghosts[:4]))

        print()
        print("3. 表得覆盖到模板")
        show("有一行是讲模板的",
             any("模板" in row for row in rows),
             " ".join(row[:40] for row in rows if "模板" in row))
        template_checks = [
            "test_heading_order.py", "test_nav_current.py",
            "test_template_markup.py", "test_policy_table_a11y.py",
        ]
        for name in template_checks:
            show(f"{name:<30} 在表里", name in mentioned)

        print()
        print("4. 表得说清楚新脚本要往里加")
        show("说了新加脚本就加一行", "加一行" in prompt)

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
