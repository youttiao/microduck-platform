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

Two things the simulator refuses to do are answers, not failures: on a machine
that does not render on demand, /render answers 503 for a policy with no
published clip, and /live answers 503 outright. The site has to ask before it
puts a player on the page -- a <video> pointing at a 503 is a black box that
says nothing at all.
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

# The simulator's answer about a policy, cached for a minute. The page asks
# on every render -- is there a clip to serve? -- and the answer only changes
# when the simulator syncs new work off the Hub.
_meta_cache: dict = {}
_meta_lock = threading.Lock()
META_TTL_S = 60.0

# How long a page will wait for the simulator. Short on purpose: it is on the
# render path now, and a simulator that has wedged must not hold a page open.
META_TIMEOUT_S = float(os.environ.get("SIM_META_TIMEOUT_S", "5"))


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


def slow_url(name: str, repo: str) -> str | None:
    """The published clip, re-encoded so the motion is readable.

    The live stream is rendered as it is sent: on a one-core software
    renderer that is a sixth of a frame per second, and a visitor watching
    it costs ten minutes of CPU. This is the same published clip at a third
    of the speed -- nothing is rendered, it is only re-encoded, and then it
    is cached on disk.

    Like every other address the BROWSER fetches, this is the public one.
    """
    if not SIM_URL:
        return None
    return f"{SIM_URL}/slow/{quote(policy_id(name, repo))}.mp4"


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

    It is on the page-render path now -- the simulator is also the one that
    knows whether there is a clip to serve -- so it gets a short timeout and a
    short cache. A simulator that is wedged must not hold a page open.
    """
    if not SIM_URL and not SIM_INTERNAL_URL:
        return None
    base = SIM_INTERNAL_URL or SIM_URL
    pid = policy_id(name, repo)

    with _meta_lock:
        hit = _meta_cache.get(pid)
        if hit is not None and time.monotonic() - hit[0] < META_TTL_S:
            return hit[1]

    url = f"{base}/meta/{quote(pid)}.json"
    data: dict | None = None
    try:
        resp = httpx.get(url, timeout=min(SIM_TIMEOUT_S, META_TIMEOUT_S))
        if resp.status_code < 400:
            try:
                parsed = resp.json()
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                data = parsed
    except Exception as exc:
        log.info("simulator did not answer: %s", exc)

    with _meta_lock:
        _meta_cache[pid] = (time.monotonic(), data)
    return data


def notes_of(meta: dict | None) -> list[str]:
    """The simulator's own notes, as a list.

    It is a list, not a string: the renderer merges the spec's notes with the
    run's own. The one that matters most -- 动作会被掐断 -- is in there, so it
    has to survive the trip.

    The notes are written by the renderer, which is a different program from
    this site, and the older ones say 「相位」 where the site says 「进度」. It
    is the same number in the same place -- the progress the robot drives the
    action through -- so the word is swapped on the way out. Nothing else in
    the note is touched, and the numbers stay exactly as they were.
    """
    if not meta:
        return []
    notes = meta.get("notes")
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list):
        return []
    return [_plain_phase(note) for note in notes if str(note).strip()]


def _plain_phase(note: str) -> str:
    """One renderer note, with 「相位」 renamed to 「进度」."""
    return str(note).strip().replace("相位", "进度")


def verdict(meta: dict | None) -> str | None:
    """The headline, when there is one thing to say.

    A fall is the headline. The simulator's own notes are shown next to it as
    a list, so they do not need repeating here.

    `fell_over` is the trunk's ORIENTATION, not its height: a duck that sits
    down on purpose has a low trunk and is not fallen over. So the word here
    is 翻 (toppled), not 摔 (fell) -- 摔 leaves room for "it got low", which
    is exactly the reading the old height-based number invited.
    """
    if not meta:
        return None
    if meta.get("fell_over"):
        return "这条策略目前站不住 —— 模拟里它翻了（躯干倒了）。"
    return None


def preview_state(meta: dict | None, live_meta: dict | None = None) -> dict:
    """Is there a clip the browser can actually play -- and where is it from?

    The simulator answers /meta with two facts about its own stock:

        preview_available   true / false
        preview_source      "published"  the clip that shipped with the policy
                           "rendered"   this machine rendered it just now
                           "none"       there is nothing to serve

    On a machine that does not render on demand, a policy with no published
    clip has no video at all -- /render answers 503 with a JSON body, and in a
    <video> tag that is a black box with no explanation. So the site asks
    first, and says something honest when the answer is no.
    """
    available: bool | None = None
    source: str | None = None
    for candidate in (live_meta, meta):
        if not candidate:
            continue
        raw = candidate.get("preview_available")
        if raw is not None and available is None:
            available = bool(raw)
        origin = candidate.get("preview_source")
        if origin and source is None:
            source = str(origin)

    if available is True:
        if source == "published":
            text = (
                "这段预览是发布的时候在训练机器上渲好、跟着策略一起发上来的，"
                "**不是真机**。"
            )
        elif source == "rendered":
            text = "这段预览是这台服务器现在渲的，**不是真机**。"
        else:
            text = ""
    elif available is False:
        text = (
            "这段预览还没有发布 —— 预览是在训练机器上渲好、跟着策略一起发布的；"
            "这台服务器不现场渲染（现场渲一条要好几分钟、600 MB 内存）。"
        )
    else:
        text = ""

    return {"available": available, "source": source, "text": text}


def truncated_state(meta: dict | None) -> dict | None:
    """Was the preview cut short by the renderer's time limit?

    That is a fact about the machine, not about the policy: a slow box ran out
    of time. It matters for what the preview PROVES -- a cut-short run that
    did not topple proves nothing, because the duck may never have reached
    the step where it would have gone over. So the page says so out loud
    instead of letting a green "it did not fall" stand on its own.
    """
    if not meta or not meta.get("truncated"):
        return None
    text = "这段预览**被时间上限截断了** —— 是这台机器慢，不是策略的问题。"
    if not meta.get("fell_over"):
        text += (
            "而且它没倒**说明不了策略站得住** —— "
            "鸭子可能根本没走到会倒的那一步。"
        )
    return {"truncated": True, "text": text}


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
            f"动作要到进度 {format_number(completes)} 才播完，"
            f"而真机在 {format_number(end)} 就交还控制权 —— **动作会被掐断。**"
        )
        fits = False
    elif completes < end:
        text = (
            f"动作在进度 {format_number(completes)} 就播完了，"
            f"真机 {format_number(end)} 才交还控制权 —— 对得上。"
        )
        fits = True
    else:
        text = (
            f"动作正好在进度 {format_number(completes)} 播完，"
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


def policy_ids(timeout: float | None = None) -> list[str]:
    """The policies the simulator has, by its own ids.

    Used to pick something to measure the live stream against -- the site's own
    catalogue may be empty while the simulator already has policies on disk.

    `timeout` is here because this list is fetched from two places with two
    different appetites: the background thread that measures the live stream
    can wait, and the page-render path cannot.
    """
    base = SIM_INTERNAL_URL or SIM_URL
    if not base:
        return []
    try:
        resp = httpx.get(
            f"{base}/policies.json",
            timeout=SIM_TIMEOUT_S if timeout is None else timeout,
        )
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


# --------------------------------------------------------------------------- what the simulator has
#
# The task board used to print a link to a render for every task that had no
# published policy yet, on the assumption that the simulator would have one.
# It does not: the simulator serves the policies that have been published, and
# a training task id is not one of those. Every one of those links was a 404 --
# a JSON error page where the visitor expected a video.
#
# So the board asks the simulator what it has before it prints a link. The
# simulator is the only one that knows: it may have synced a policy the site
# has not catalogued yet, and it may not have synced one the site has.
#
# The answer is cached. It only changes when the simulator syncs new work off
# the Hub, and the board is a public page that crawlers hit.

_known_cache: dict = {"at": 0.0, "ids": frozenset()}
_known_lock = threading.Lock()
KNOWN_TTL_S = 60.0
# A short one, on purpose: this is on the page-render path, and a simulator
# that has wedged must not hold the board open.
KNOWN_TIMEOUT_S = float(os.environ.get("SIM_KNOWN_TIMEOUT_S", "5"))


def known_ids() -> frozenset[str]:
    """The ids the simulator actually has, as it last told us.

    An empty set means "we do not know" -- the simulator is down, or it did not
    answer in time. It is not the same as "it has nothing", but the two lead
    to the same thing on the page: no link.
    """
    now = time.monotonic()
    with _known_lock:
        hit = _known_cache.get("ids")
        if hit is not None and now - _known_cache["at"] < KNOWN_TTL_S:
            return hit

    ids = frozenset(policy_ids(timeout=KNOWN_TIMEOUT_S))

    with _known_lock:
        _known_cache["ids"] = ids
        _known_cache["at"] = time.monotonic()
    return ids


def knows(policy_id_value: str) -> bool:
    """Whether the simulator has this id -- and so whether a link to it opens."""
    if not policy_id_value:
        return False
    return policy_id_value in known_ids()


def forget_known() -> None:
    """Drop the cached answer, so the next question goes to the simulator again."""
    with _known_lock:
        _known_cache["ids"] = frozenset()
        _known_cache["at"] = 0.0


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
#
# The measurement also answers a second question: whether the simulator will
# serve the stream AT ALL. On a machine that does not render on demand it
# refuses with 503 -- and a link to a 503 is a link to a JSON error page. So
# the state is remembered alongside the rate, and the page only offers the
# live view when there is one to have.

_live_rate_cache: dict = {"at": 0.0, "fps": None, "state": "unknown"}
_live_lock = threading.Lock()
LIVE_RATE_TTL_S = 600.0


def live_rate() -> float | None:
    """How many frames a second the live stream is really delivering."""
    with _live_lock:
        return _live_rate_cache["fps"]


def live_state() -> str:
    """Whether the live stream is there at all.

    "unknown"     nobody has measured it yet
    "ok"          it works, and `live_rate()` says how fast
    "unavailable" the simulator refused to serve it
    """
    with _live_lock:
        return _live_rate_cache["state"]


def live_available() -> bool:
    """Whether the page may offer the live view."""
    return live_state() == "ok"


def measure_live_rate(policy_id_value: str, window_s: float = 12.0) -> float | None:
    """Count the frames the live stream delivers in a window, and remember it.

    Returns the rate in frames per second, or None if the stream did not
    answer. The first frame can take a while (the simulator has to start
    rendering), so the window is generous and the count is what it is.

    A refusal (503) is recorded as "unavailable" rather than as "unknown": the
    simulator answered, and the answer was no. That is what keeps a dead link
    off the page.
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
                _set_live_state(state="unavailable", fps=None)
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
        # We could not find out. Say so, rather than claiming the stream is
        # fine -- the page hides the link either way.
        _set_live_state(state="unknown", fps=None)
        return None

    elapsed = time.monotonic() - started
    if frames <= 0 or elapsed <= 0:
        rate = None
        _set_live_state(state="unknown", fps=None)
    else:
        rate = frames / elapsed
        _set_live_state(state="ok", fps=rate)
    return rate


def _set_live_state(state: str, fps: float | None) -> None:
    with _live_lock:
        _live_rate_cache["at"] = time.monotonic()
        _live_rate_cache["fps"] = fps
        _live_rate_cache["state"] = state


def live_rate_text() -> str:
    """A sentence about how fast the live stream is, for the page."""
    state = live_state()
    if state == "unavailable":
        return "这台服务器不提供实时流。"
    if state == "unknown":
        return "实时流还没量过。"
    rate = live_rate()
    if rate is None:
        return "这台服务器是软件渲染的，实时流很慢。"
    if rate >= 1.0:
        return f"这台服务器是软件渲染的，实时流大约每秒 {rate:.1f} 帧。"
    return f"这台服务器只有一个核、还是软件渲染，实时流大约每秒 {rate:.2f} 帧。"


# --------------------------------------------------------------------------- the slow clip
#
# The live stream is rendered on the fly, so on a one-core machine it is a
# slow-motion crawl that burns CPU for every visitor. The slow clip is the
# published preview re-encoded to 8 fps -- a third of the speed, so the
# motion is readable, and it costs the server nothing to serve.
#
# It still has to be checked rather than assumed: a simulator that does not
# have the endpoint answers 404, and a link to a 404 is worse than no link.

_slow_cache: dict = {"at": 0.0, "state": "unknown"}
_slow_lock = threading.Lock()
SLOW_PROBE_TIMEOUT_S = float(os.environ.get("SIM_SLOW_PROBE_TIMEOUT_S", "30"))


def slow_state() -> str:
    """Whether the slow clip can be served: "unknown", "ok" or "unavailable"."""
    with _slow_lock:
        return _slow_cache["state"]


def slow_available() -> bool:
    return slow_state() == "ok"


def _set_slow_state(state: str) -> None:
    with _slow_lock:
        _slow_cache["at"] = time.monotonic()
        _slow_cache["state"] = state


def probe_slow(policy_id_value: str) -> bool:
    """Is there a /slow/<id>.mp4 the browser can actually play?

    A HEAD is the cheap way to ask: the status code and the length, no body.
    The simulator answers it now -- but it did not always, and a simulator
    that says "405"/"501" to a HEAD is not broken, it just does not do that
    method -- so the GET fallback is still there: a GET that stops at the
    first chunk.
    """
    base = SIM_INTERNAL_URL or SIM_URL
    if not base or not policy_id_value:
        return False
    url = f"{base}/slow/{quote(policy_id_value)}.mp4"
    try:
        response = httpx.head(url, timeout=SLOW_PROBE_TIMEOUT_S)
        if response.status_code in (405, 501):
            # This server does not do HEAD. Ask with a GET that stops at the
            # first chunk -- enough to know the answer without pulling the
            # whole file down.
            with httpx.stream("GET", url, timeout=SLOW_PROBE_TIMEOUT_S) as streamed:
                if streamed.status_code >= 400:
                    _set_slow_state("unavailable")
                    return False
                for _ in streamed.iter_bytes():
                    break
        elif response.status_code >= 400:
            _set_slow_state("unavailable")
            return False
    except Exception as exc:
        log.info("could not probe the slow clip: %s", exc)
        _set_slow_state("unknown")
        return False
    _set_slow_state("ok")
    return True
