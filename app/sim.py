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

from .config import SIM_INTERNAL_URL, SIM_TIMEOUT_S, SIM_URL
from .policy import format_number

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

    This is the one simulator call the SERVER makes, so it uses the internal
    address when there is one: SIM_URL has to be the public one (the browser
    fetches the video), and going out to Cloudflare and back to ask ourselves
    for the report is a detour we do not need to make.
    """
    if not SIM_URL and not SIM_INTERNAL_URL:
        return None
    base = SIM_INTERNAL_URL or SIM_URL
    url = f"{base}/meta/{quote(policy_id(name, repo))}.json"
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


def notes_of(meta: dict | None) -> list[str]:
    """The simulator's own notes, as a list.

    It is a list, not a string: the renderer merges the spec's notes with the
    run's own. The one that matters most -- 动作会被掐断 -- is in there, so it
    has to survive the trip.
    """
    if not meta:
        return []
    notes = meta.get("notes")
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list):
        return []
    return [str(note).strip() for note in notes if str(note).strip()]


def verdict(meta: dict | None) -> str | None:
    """The headline, when there is one thing to say.

    A fall is the headline. The simulator's own notes are shown next to it as
    a list, so they do not need repeating here.
    """
    if not meta:
        return None
    if meta.get("fell_over"):
        return "这个策略目前站不住 —— 模拟里它摔了。"
    return None


def phase_check(meta: dict | None) -> dict | None:
    """Does the move finish before the robot takes the control back?

    The daemon hands the policy back at phi = 0.7 -- always, there is no config
    key for it. What the simulator reports is where the move *finishes*, as a
    fraction of the phase, so:

        above 0.7  the robot takes the control back while the move is still
                   running -- the move gets cut off
        below 0.7  the move finishes first -- it fits
        exactly    it finishes right on the hand-back

    A badge that points the wrong way is worse than no badge, so the direction
    is the simulator's rule, not ours, and the end point is read out of the
    report rather than assumed.
    """
    if not meta:
        return None
    completes = meta.get("motion_completes_at_phi")
    if not isinstance(completes, (int, float)) or isinstance(completes, bool):
        return None

    end = meta.get("end_phase")
    end = float(end) if isinstance(end, (int, float)) and not isinstance(end, bool) else 0.7

    completes = float(completes)
    if completes > end:
        text = (
            f"动作要到相位 {format_number(completes)} 才播完，"
            f"而真机在 {format_number(end)} 就交还控制权 —— **动作会被掐断。**"
        )
        fits = False
    elif completes < end:
        text = (
            f"动作在相位 {format_number(completes)} 就播完了，"
            f"真机 {format_number(end)} 才交还控制权 —— 对得上。"
        )
        fits = True
    else:
        text = (
            f"动作正好在相位 {format_number(completes)} 播完，"
            "真机在这时候交还控制权 —— 正好卡在交还点上。"
        )
        fits = True

    return {
        "completes": completes,
        "completes_text": format_number(completes),
        # Where to put the marker on the phase bar. Clamped, because a phase
        # over 1 is still "past the hand-back" and the bar only goes to 1.
        "completes_pct": max(0.0, min(100.0, completes * 100.0)),
        "completes_pct_text": f"{max(0.0, min(100.0, completes * 100.0)):.2f}".rstrip("0").rstrip("."),
        "end_phase": end,
        "fits": fits,
        "text": text,
    }


def periods(meta: dict | None) -> dict | None:
    """The two periods, when the simulator reports both.

    They are different numbers and the difference is the point: the robot is
    configured with one of them, the policy was trained at the other. When they
    agree there is nothing to say.
    """
    if not meta:
        return None
    trained = meta.get("period_trained_s")
    used = meta.get("period_used_s")
    if not isinstance(trained, (int, float)) or isinstance(trained, bool):
        return None
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        return None
    trained = float(trained)
    used = float(used)
    return {
        "trained": trained,
        "trained_text": format_number(trained),
        "used": used,
        "used_text": format_number(used),
        "differs": trained != used,
    }
