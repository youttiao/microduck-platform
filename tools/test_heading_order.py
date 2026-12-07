#!/usr/bin/env python3
"""The document outline has to be an outline.

Headings are not decoration. A screen reader announces them as a hierarchy
and a crawler reads them as one, so the tag says what a heading *is*: an h1
is the page, an h2 is a section of it, an h3 is a part of that section.

The site's outline was not like that. The 404 page's only heading was an h3,
so the page had no outline at all. The install page went from its h1
("怎么装") straight to an h3 for every step, saying "this is a subsection"
about things that are really the top level of the page. Same on the policy
page and the task board.

The tags carry the meaning; the stylesheet carries the look -- every heading
that changed tag also got the size it had before, and this script checks
both halves.

    .venv/bin/python tools/test_heading_order.py
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "app" / "static" / "style.css"

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


class Outline(HTMLParser):
    """The headings of a document, in order, with their level."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.levels: list[int] = []
        self.texts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.stack.append(tag)
            self.levels.append(int(tag[1]))
            self.texts.append("")

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()

    def handle_data(self, data):
        if self.stack and self.texts:
            self.texts[-1] += data


def outline_of(html: str) -> Outline:
    p = Outline()
    p.feed(html)
    return p


def test_the_outline(client) -> None:
    print("1. 每页都要有一份连续的大纲")
    cat = client.get("/api/catalogue?limit=1")
    slug = cat.json()["policies"][0]["slug"] if cat.status_code == 200 else None

    pages = [
        ("/", "目录"),
        ("/tasks", "训练任务板"),
        ("/install", "怎么装"),
        (f"/p/{slug}" if slug else "/p/dfreq-tug", "策略页"),
        ("/p/definitely-not-a-policy-xyz", "404（策略不存在）"),
        ("/definitely-not-a-page-xyz", "404（路径不存在）"),
        ("/owner/login", "车主入口"),
    ]
    for path, label in pages:
        r = client.get(path)
        o = outline_of(r.text)
        show(f"{label} 有标题", bool(o.levels), path)
        if not o.levels:
            continue
        show(f"{label} 的大纲从 h1 开始", o.levels[0] == 1,
             f"首个是 h{o.levels[0]}「{o.texts[0].strip()[:20]}」")
        jumps = [
            (o.levels[i - 1], o.levels[i], o.texts[i].strip()[:18])
            for i in range(1, len(o.levels))
            if o.levels[i] - o.levels[i - 1] > 1
        ]
        show(f"{label} 的层级是连续的", not jumps,
             "; ".join(f"h{a}→h{b}「{t}」" for a, b, t in jumps[:3]))


def _rules_for(css: str, selector: str) -> list[str]:
    """Every rule body that applies to this selector.

    A selector can appear in more than one rule -- `.empty h1` is in the
    shared `.empty h1, .empty h3` rule and again in its own rule, and the
    size is in the second one.
    """
    out = []
    i = 0
    n = len(css)
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        k = css.find("}", j)
        if k < 0:
            break
        # Everything between the last rule and this one is the selector,
        # comments included -- a comment before a rule belongs to nobody, and
        # it would otherwise glue itself to the selector next to it (a
        # comment and a selector with no comma between them are one chunk
        # once you split on commas).
        sel = re.sub(r"/\*.*?\*/", "", css[i:j], flags=re.S)
        parts = [p.strip() for p in sel.split(",")]
        if selector in parts:
            out.append(css[j + 1:k])
        i = k + 1
    return out


def test_the_new_headings_keep_their_size() -> None:
    """A heading that changed tag must not change size.

    h1 is a display size (clamp(2.8rem, 8vw, 5.5rem)) and h2 is nearly as
    big. The headings that changed tag are all sentence-sized, so each one
    got an explicit size -- without that, the 404 page's title would suddenly
    be five times the size of the text around it.
    """
    print("2. 改了标签的标题，字号得跟上")
    css = CSS.read_text(encoding="utf-8")
    for selector, size in (
        (".empty h1", "1.25rem"),
        (".panel h2", "1.25rem"),
        (".guide__step h2", "1.15rem"),
        (".column__head h2", "1rem"),
        (".replay__head h2", "1.6rem"),
    ):
        bodies = _rules_for(css, selector)
        show(f"{selector} 有规则", bool(bodies))
        if bodies:
            show(f"{selector} 的字号是 {size}",
                 any(size in b for b in bodies),
                 " | ".join(b.strip().replace("\n", " ")[:50] for b in bodies))


def main() -> int:
    client = TestClient(app)
    test_the_outline(client)
    test_the_new_headings_keep_their_size()

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
