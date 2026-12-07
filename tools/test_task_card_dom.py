#!/usr/bin/env python3
"""A published task card has to be one whole card.

The board used to open an `<a class="task task--published">` around a card and
then put another `<a>` inside it -- the "已上架" badge. That is invalid HTML.
The browser does not nest them: it closes the outer anchor where the inner one
starts, so the card was cut in half. What the browser showed was:

    SPAN.muted < DIV.task__meta < DIV.column__body      <- the loose half
    SPAN.muted < DIV.task__meta < DIV.task < ...        <- how a card should be

The loose half had no padding, no border and no hover, its text ran into the
edge of the column, and the cyan "this one is published" mark was a stub the
height of the id row instead of the height of the card.

What has to be true now:

  * no anchor is nested inside another anchor, anywhere on the board;
  * a published card carries all of its own parts -- id, class, the phase
    period and where that number came from, the training command, the badge;
  * an unpublished card says so on the inside, where the reader is looking.

The app runs in-process, so no server is needed:

    .venv/bin/python tools/test_task_card_dom.py
"""
from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import catalog  # noqa: E402
from app.main import app  # noqa: E402
from app.policy import manifest_period_text  # noqa: E402

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

failed = 0


def show(label: str, ok: bool, detail: str = "") -> None:
    global failed
    if not ok:
        failed += 1
    print(f"  {'✔' if ok else '✘'} {label}{('  ' + detail) if detail else ''}")


class Node:
    __slots__ = ("tag", "attrs", "children", "text")

    def __init__(self, tag: str, attrs: dict[str, str]):
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node] = []
        self.text: list[str] = []

    @property
    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def all_text(self) -> str:
        out = list(self.text)
        for child in self.children:
            out.append(child.all_text())
        return " ".join(out)

    def descendants(self):
        for child in self.children:
            yield child
            yield from child.descendants()


class Tree(HTMLParser):
    """A tiny DOM, with the one rule that matters here: anchors do not nest."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.root = Node("root", {})
        self.stack = [self.root]
        self.nested_anchors: list[tuple[int, str, int, str]] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag == "a":
            outer = next((s for s in reversed(self.stack) if s.tag == "a"), None)
            if outer is not None:
                self.nested_anchors.append(
                    (
                        self.getpos()[0],
                        (outer.attrs.get("class") or "")[:40],
                        self.getpos()[0],
                        (node.attrs.get("class") or "")[:40],
                    )
                )
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].text.append(data)


def find(node: Node, tag: str, cls: str) -> list[Node]:
    return [n for n in node.descendants() if n.tag == tag and cls in n.classes]


def main() -> int:
    with TestClient(app) as client:
        html = client.get("/tasks").text

    tree = Tree(html)

    print("1. 整页没有套在一起的 <a>")
    show(
        "没有嵌套的链接",
        not tree.nested_anchors,
        "; ".join(f"第 {a} 行 <a {b}> 里套了第 {c} 行 <a {d}>" for a, b, c, d in tree.nested_anchors),
    )

    print()
    print("2. 已发布的卡片是完整的一张")
    published = find(tree.root, "a", "task--published")
    show("有已发布的卡片", len(published) > 0, f"{len(published)} 张")
    for card in published:
        ident = next((c.all_text().strip() for c in card.descendants() if "task__id" in c.classes), "?")
        text = card.all_text()
        show(f"{ident[:40]:40} 卡片里有周期", "相位周期" in text)
        show(f"{ident[:40]:40} 周期说了是从哪儿来的", "原样抄" in text)
        show(f"{ident[:40]:40} 卡片里有训练命令", "train.ps1" in text)
        show(f"{ident[:40]:40} 卡片里有已上架角标", "已上架" in text)

    print()
    print("3. 没发布的卡片，估算说明也在卡片里面")
    plain = find(tree.root, "div", "task")
    show("有没发布的卡片", len(plain) > 0, f"{len(plain)} 张")
    with_period = [c for c in plain if "相位周期" in c.all_text()]
    show("没发布的卡片里有一批带周期", len(with_period) > 0, f"{len(with_period)} 张")
    with_estimate = [c for c in with_period if "估算" in c.all_text()]
    show(
        "每个带周期的都写了这是估算",
        len(with_estimate) == len(with_period),
        f"{len(with_estimate)}/{len(with_period)}",
    )

    print()
    print("4. 卡片里的周期数字，就是 manifest 里的那个")
    manifest_by_slug = {
        e.slug: manifest_period_text(e.manifest)
        for e in catalog.load_catalogue()
        if e.ours and e.manifest
    }
    for card in published:
        ident = next((c.all_text().strip() for c in card.descendants() if "task__id" in c.classes), "?")
        slug = (card.attrs.get("href") or "").rsplit("/", 1)[-1]
        want = manifest_by_slug.get(slug) or ""
        shown = ""
        for meta in card.descendants():
            if "task__meta" not in meta.classes:
                continue
            text = meta.all_text()
            if "相位周期" not in text:
                continue
            for piece in text.split():
                if piece.replace(".", "").isdigit():
                    shown = piece
                    break
            if shown:
                break
        show(f"{ident[:40]:40} 印的是 manifest 那个数", shown == want and bool(want), f"板上 {shown!r}，manifest {want!r}")

    print()
    print("失败", failed, "项" if failed else "项 —— 全过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
