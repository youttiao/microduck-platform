"""The simulator, and the one place we know about it.

`microduck-sim` is a separate service that renders a policy ONNX to video
server-side, so the catalogue can show what a policy does before anybody has
uploaded a preview clip. It is optional: the site works with no simulator at
all, which is how it launches.

Everything that knows the simulator exists lives in this file. When the other
session settles how a `<policy_id>` resolves, change `SIM_ID_TEMPLATE` here and
nowhere else.

Its API, as documented by the other session:

    GET /render/<policy_id>.mp4    preview clip, rendered on demand, cached
    GET /live/<policy_id>.mjpg     live multipart/x-mixed-replace stream
    GET /meta/<policy_id>.json     {duration_s, frames, fps, realtime_factor,
                                    fell_over, final_trunk_z, notes}
    GET /healthz
"""

from __future__ import annotations

import logging
import os
from urllib.parse import quote

import httpx

from .config import SIM_TIMEOUT_S, SIM_URL

log = logging.getLogger("sim")

# How a policy is named to the simulator. `{name}` is the policy's name as the
# robot knows it, `{repo}` the full Hugging Face repo id.
SIM_ID_TEMPLATE = os.environ.get("SIM_ID_TEMPLATE", "{name}")


def enabled() -> bool:
    return bool(SIM_URL)


def policy_id(name: str, repo: str) -> str:
    """The id the simulator knows this policy by."""
    return SIM_ID_TEMPLATE.format(name=name, repo=repo)


def render_url(name: str, repo: str) -> str | None:
    if not SIM_URL:
        return None
    return f"{SIM_URL}/render/{quote(policy_id(name, repo))}.mp4"


def live_url(name: str, repo: str) -> str | None:
    if not SIM_URL:
        return None
    return f"{SIM_URL}/live/{quote(policy_id(name, repo))}.mjpg"


def task_url(task_id: str) -> str | None:
    """A render for a training task that has no published policy yet.

    The simulator decides whether it can serve one -- it may need a checkpoint
    rather than an ONNX. If it cannot, the row just says 尚无预览.
    """
    if not SIM_URL:
        return None
    return f"{SIM_URL}/render/{quote(task_id)}.mp4"


def meta_for(name: str, repo: str) -> dict | None:
    """What the simulator says about this policy, or None if it cannot say.

    A missing simulator is not an error -- it just means there is nothing to
    show, and the page says so plainly.
    """
    if not SIM_URL:
        return None
    url = f"{SIM_URL}/meta/{quote(policy_id(name, repo))}.json"
    try:
        resp = httpx.get(url, timeout=SIM_TIMEOUT_S)
    except Exception as exc:
        log.info("simulator did not answer: %s", exc)
        return None
    if resp.status_code >= 400:
        return None
    try:
        data = resp.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def verdict(meta: dict | None) -> str | None:
    """One honest line about what the simulation actually showed.

    Upstream's own rule: a sim metric passing does not mean the move is good --
    "sim 指标过了但视频过不了人眼是常事". So the numbers go next to the video
    even when they are unflattering.
    """
    if not meta:
        return None
    if meta.get("fell_over"):
        return "这个策略目前站不住 —— 模拟里它摔了。"
    notes = meta.get("notes")
    if isinstance(notes, str) and notes.strip():
        return notes.strip()
    return None
