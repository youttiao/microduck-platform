#!/usr/bin/env python3
"""A template must not print markdown asterisks at the reader.

The prose that comes from `app/policy.py` goes through the `markup` filter, so
`**bold**` becomes `<strong>bold</strong>`. But a template's *own* text is
template text: it is printed exactly as written. So a `**` written in a
template is not bold -- it is two asterisks, on the page, in front of the
reader.

Three of them were:

  * the red "这个 manifest 真机会读丢" box on the policy page -- on every
    policy whose manifest the daemon would read as empty (99 of them);
  * the "装到我的鸭子" step, on our own policies;
  * the owner's own page.

The convention in the templates is `<strong>`; `**` is for the prose that
comes out of policy.py. So the test is the convention:

  * no `**` in template text (a `{{ ... }}` expression is fine -- that is
    where the filter lives; so is a `<code>` block, where showing markdown
    is the point);
  * and, when the catalogue has a policy with a broken manifest, the page
    that comes out has no asterisks in it either.

    .venv/bin/python tools/test_template_markup.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog, db  # noqa: E402
from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "app" / "templates"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


def blank_out(text: str, pattern: str) -> str:
    """Replace every match with spaces, so the offsets still line up."""
    return re.sub(pattern, lambda m: " " * len(m.group(0)), text, flags=re.S)


def literal_stars(text: str) -> list[int]:
    """Where `**` sits in template text -- not in an expression, not in code."""
    # `<code>` and `<pre>` show markdown on purpose; a Jinja expression is
    # where the filter lives.
    masked = blank_out(text, r"<(code|pre)\b.*?</\1>")
    masked = blank_out(masked, r"\{\{.*?\}\}")
    masked = blank_out(masked, r"\{%.*?%\}")
    return [m.start() for m in re.finditer(r"\*\*", masked)]


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def test_templates() -> None:
    print("1. 模板正文里没有会原样印出来的 **")
    files = sorted(TEMPLATES.glob("*.html"))
    show("模板文件都在", bool(files), f"{len(files)} 个")

    offenders = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pos in literal_stars(text):
            offenders.append(f"{path.name}:{line_of(text, pos)}")
    show("没有一处 ** 落在模板正文里", not offenders, "; ".join(offenders[:6]))

    # The other half of the convention: the prose that comes out of policy.py
    # is allowed to be markdown, because it goes through the filter.
    policy_py = (ROOT / "app" / "policy.py").read_text(encoding="utf-8")
    show("policy.py 里的文案仍然是 markdown（走 markup 过滤器）",
         "**" in policy_py)


def test_rendered_page() -> None:
    print("2. 渲染出来的页面上也没有 **")
    entries = catalog.load_catalogue()
    broken = [e for e in entries if e.problems]
    if not broken:
        show("本地目录里没有 manifest 有问题的策略（跳过渲染检查）", True, "skipped")
        return

    entry = broken[0]
    with TestClient(app) as client:
        r = client.get(f"/p/{entry.slug}")
    show(f"{entry.slug} -> 200", r.status_code == 200, f"got {r.status_code}")

    html = r.text
    masked = blank_out(html, r"<(code|pre|script|style)\b.*?</\1>")
    left = re.findall(r"\*\*", masked)
    show("页面里没有原样的 **", not left, f"{len(left)} 处")

    # And the sentence that used to carry them is now bold.
    show("那句「整个 manifest 当成空的」现在是加粗的",
         "<strong>整个 manifest 当成空的</strong>" in html)
    show("页面上不再有裸的 **",
         "**整个 manifest 当成空的**" not in html)


def main() -> int:
    db.init_db()
    test_templates()
    test_rendered_page()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
