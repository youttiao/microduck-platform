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
    GET /healthz                   {renderer_version, renderer_commit, ...}
"""

from __future__ import annotations

import logging
import os
import threading
import time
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


# --------------------------------------------------------------------------- the renderer version
#
# A report in the manifest is a SNAPSHOT: it was written when the policy was
# published, and it does not refresh itself when the renderer is fixed. The
# renderer says which version it is (`renderer_version` in its /healthz), so the
# site can say whether the snapshot on the page came from the renderer that is
# running now.
#
# Three answers, and the middle one matters:
#
#   same     the snapshot is from the current renderer -- say nothing
#   different  it is an old snapshot -- say so
#   unknown  the snapshot has no version in it (it predates the key) -- that is
#            NOT the same as "fresh", and it must not be shown as fresh

_health_cache: dict = {"at": 0.0, "data": None}
_health_lock = threading.Lock()
HEALTH_TTL_S = 60.0


def health(force: bool = False) -> dict | None:
    """The simulator's own health: which renderer version it is running.

    Cached, because it is one network call and the answer changes only when
    the simulator is redeployed.
    """
    base = SIM_INTERNAL_URL or SIM_URL
    if not base:
        return None
    now = time.monotonic()
    with _health_lock:
        if not force and _health_cache["data"] is not None and now - _health_cache["at"] < HEALTH_TTL_S:
            return _health_cache["data"]
    try:
        resp = httpx.get(f"{base}/healthz", timeout=SIM_TIMEOUT_S)
        data = resp.json() if resp.status_code < 400 else None
    except Exception as exc:
        log.info("simulator health did not answer: %s", exc)
        data = None
    if not isinstance(data, dict):
        return None
    with _health_lock:
        _health_cache["at"] = now
        _health_cache["data"] = data
    return data


def renderer_version() -> str | None:
    """The version of the renderer that is running right now."""
    data = health()
    if not data:
        return None
    value = data.get("renderer_version")
    return str(value) if value not in (None, "") else None


def freshness(report: dict | None) -> dict | None:
    """Is this report from the renderer that is running now?

    `report` is the render report (the manifest's `eval.render`, or the
    simulator's own answer). Returns None when there is nothing to say -- the
    report is current, or there is no simulator to compare against.
    """
    if not report:
        return None
    current = renderer_version()
    if current is None:
        return None

    stamped = report.get("renderer_version")
    if stamped in (None, ""):
        # No version in the snapshot. That is UNKNOWN, not fresh: a report
        # published before the renderer was versioned says nothing about which
        # renderer wrote it.
        return {
            "state": "unknown",
            "text": (
                "这份报告里没有标渲染器版本（早于这个键发布的），"
                "所以不知道它是不是现在这版渲染器出的。"
            ),
        }

    stamped = str(stamped)
    if stamped == current:
        return {"state": "current", "text": "", "current": current, "stamped": stamped}

    return {
        "state": "stale",
        "current": current,
        "stamped": stamped,
        "text": (
            f"这份预览是旧版渲染器出的（报告里写的是 {stamped}，"
            f"现在跑的是 {current}）—— 重渲一遍会不一样。"
        ),
    }


def policy_ids() -> list[str]:
    """The policies the simulator has, by its own ids.

    Used to pick something to measure the live stream against -- the site's own
    catalogue may be empty while the simulator already has policies on disk.
    """
    base = SIM_INTERNAL_URL or SIM_URL
    if not base:
        return []
    try:
        resp = httpx.get(f"{base}/policies.json", timeout=SIM_TIMEOUT_S)
        data = resp.json() if resp.status_code < 400 else None
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    ids = []
    for item in data:
        if isinstance(item, dict) and item.get("policy_id"):
            ids.append(str(item["policy_id"]))
    return ids


# --------------------------------------------------------------------------- the live stream
#
# The live MJPEG stream is rendered as it is sent, so how fast it moves depends
# entirely on the machine. On a server with one core and no GPU it is a
# slow-motion view, not a live one -- and calling that "实时" would be a lie.
#
# So the site measures it instead of guessing: count the JPEG frames that
# actually arrive in a short window. The measurement runs off the request path
# (a background thread), because a page render must not wait five seconds to
# learn how slow the server is.

_live_rate_cache: dict = {"at": 0.0, "fps": None}
_live_lock = threading.Lock()
LIVE_RATE_TTL_S = 600.0


def live_rate() -> float | None:
    """How many frames a second the live stream is really delivering."""
    with _live_lock:
        return _live_rate_cache["fps"]


def measure_live_rate(policy_id_value: str, window_s: float = 12.0) -> float | None:
    """Count the frames the live stream delivers in a window, and remember it.

    Returns the rate in frames per second, or None if the stream did not
    answer. The first frame can take a while (the simulator has to start
    rendering), so the window is generous and the count is what it is.
    """
    base = SIM_INTERNAL_URL or SIM_URL
    if not base or not policy_id_value:
        return None
    url = f"{base}/live/{quote(policy_id_value)}.mjpg"
    started = time.monotonic()
    frames = 0
    try:
        with httpx.stream("GET", url, timeout=window_s + 10.0) as response:
            if response.status_code >= 400:
                return None
            buffer = b""
            for chunk in response.iter_bytes():
                buffer += chunk
                # Each part of a multipart/x-mixed-replace stream is a whole
                # JPEG; every one starts with the SOI marker.
                frames = buffer.count(b"\xff\xd8\xff")
                if time.monotonic() - started >= window_s:
                    break
    except Exception as exc:
        log.info("could not measure the live stream: %s", exc)
        return None

    elapsed = time.monotonic() - started
    if frames <= 0 or elapsed <= 0:
        rate = None
    else:
        rate = frames / elapsed
    with _live_lock:
        _live_rate_cache["at"] = time.monotonic()
        _live_rate_cache["fps"] = rate
    return rate


def live_rate_text() -> str:
    """A sentence about how fast the live stream is, for the page."""
    rate = live_rate()
    if rate is None:
        return "这台服务器是软件渲染的，实时流很慢。"
    if rate >= 1.0:
        return f"这台服务器是软件渲染的，实时流大约每秒 {rate:.1f} 帧。"
    return f"这台服务器只有一个核、还是软件渲染，实时流大约每秒 {rate:.2f} 帧。"
