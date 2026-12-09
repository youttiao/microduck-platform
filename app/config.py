"""Runtime configuration, all from the environment so nothing secret lives in the repo."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# The Hugging Face account whose repos make up the catalogue. Every repo id we
# show or hand to `robotctl` is built from this one constant.
HF_OWNER = os.environ.get("HF_OWNER", "youttiao")
# The tag our publisher puts on a policy repo. Whether a repo counts as a
# policy is decided by its files, not by this tag -- but the tag is what makes a
# policy findable from the Hub itself, and `microduck-slot:<slot>` says which
# robot slot a slot policy belongs to.
HF_TAG = os.environ.get("HF_TAG", "microduck")
# Optional. Only needed once private (paid) policies exist; public repos need
# nothing -- but the Hub rate-limits anonymous API callers by IP, so without a
# token the catalogue stays empty.
HF_TOKEN = os.environ.get("HF_TOKEN", "") or None

HF_API = "https://huggingface.co"

# ── serving the Hub's preview clips through this site ───────────────────────────
#
# The catalogue's preview videos live on the Hub, and the template pointed the
# visitor's browser straight at them. That request never touches this server,
# so nothing on our side -- an edge cache, a warm disk, an origin whose route
# to the Hub is fast -- can help a visitor whose own route to the Hub is slow.
# Fetching the clip here and serving it back puts the slow leg on our side.
#
# Where the cached copies live. On the server this is under the app's own
# writable directory (the systemd unit's ReadWritePaths).
HF_CACHE_DIR = Path(os.environ.get("HF_CACHE_DIR", str(BASE_DIR / "data" / "hub-cache")))
# How much disk the cache may use. The whole catalogue's previews are about a
# gigabyte, so this holds all of them; past it, the oldest files go first.
HF_CACHE_MAX_BYTES = int(os.environ.get("HF_CACHE_MAX_BYTES", str(2 * 1024 * 1024 * 1024)))
# How long we wait for the Hub. Our route to it is fast; a slow one is the
# Hub's problem, not the visitor's.
HF_TIMEOUT_S = float(os.environ.get("HF_TIMEOUT_S", "60"))

# The tags we scan the whole Hub for. The catalogue used to be "whatever is
# under our own account", which is empty: nobody had published under it, so
# the site showed nothing while over a thousand community policies sat on the
# Hub already tagged for exactly this.
#
# This is a *discovery* scope, not an admission rule. A repo still counts only
# when it carries both `policy.onnx` and `manifest.json`. The tags are how a
# stranger says "this is a MicroDuck policy" without an account on our side.
#
# Comma-separated. Set it to empty to scan our own account only.
HF_DISCOVER_TAGS = tuple(
    t.strip() for t in os.environ.get("HF_DISCOVER_TAGS", "microduck,microduck-policy").split(",") if t.strip()
)

# How many repos one refresh may pull in. The Hub has a few thousand tagged
# repos; the cap keeps a first cold refresh from taking the 1 GB server down
# with it. Over the cap we keep the alphabetically-first ones and say so.
HF_DISCOVER_LIMIT = int(os.environ.get("HF_DISCOVER_LIMIT", "2000"))

# How many manifests one refresh fetches at once. The Hub is happy with a
# dozen; going much wider earns 429s faster than it saves seconds.
HF_FETCH_WORKERS = int(os.environ.get("HF_FETCH_WORKERS", "8"))

# How long a catalogue listing stays fresh before we ask the Hub again.
CATALOG_TTL_S = int(os.environ.get("CATALOG_TTL_S", "900"))

# ── the archive of finished training runs ─────────────────────────────────────
#
# The training box writes one run at a time into one repository: the next run
# overwrites `status.json`, and the clips that file names are deleted from the
# Hub as new ones are pushed. A run that has ended is therefore copied here
# before it disappears -- otherwise the last success goes with it and there is
# nothing left to look back at.
#
# NOT the Hub cache above: that one is emptied when it grows, and an archived
# clip is supposed to stay.
TRAINING_CLIP_DIR = Path(
    os.environ.get("TRAINING_CLIP_DIR", str(BASE_DIR / "data" / "training-clips"))
)

# How often the site checks whether the run it is showing has ended. The check
# is a small JSON read, and it is what copies a finished run into the archive
# -- without it, the copy only happens when somebody happens to look.
TRAINING_WATCH_S = float(os.environ.get("TRAINING_WATCH_S", "300"))

# How long the training box may go without writing before the panel stops
# calling the run "in progress". The box writes every half hour, so a gap of
# this many hours means it is gone -- asleep, shut down, off the network --
# and nothing is being trained, whatever the file still claims.
TRAINING_FRESH_MAX_S = float(os.environ.get("TRAINING_FRESH_MAX_S", str(3 * 3600)))

# The site reads the training-task board from this file. It is produced by
# tools/introspect_tasks.py in the parent workspace. On the server it is
# installed next to the app, so look there first and fall back to the
# workspace layout.
_TASKS_CANDIDATES = (
    BASE_DIR / "TASKS.json",
    BASE_DIR.parent / "TASKS.json",
)
TASKS_FILE = Path(
    os.environ.get("TASKS_FILE")
    or next((p for p in _TASKS_CANDIDATES if p.exists()), _TASKS_CANDIDATES[0])
)

DB_PATH = Path(os.environ.get("DB_PATH", BASE_DIR / "data" / "platform.db"))

# Where the site is served from, used to build the i.sh one-liner.
SITE_ORIGIN = os.environ.get("SITE_ORIGIN", "https://microduck.20231114.xyz")

# The simulator service (a separate repo, microduck-sim). It renders a policy
# ONNX to video server-side, so the catalogue can show what a policy does even
# before anybody uploads a preview clip. Optional -- the site works with no
# simulator at all, which is how it launches.
SIM_URL = os.environ.get("SIM_URL", "").rstrip("/")
# How long we wait for the simulator to answer before giving up on it.
SIM_TIMEOUT_S = float(os.environ.get("SIM_TIMEOUT_S", "25"))

# The simulator's address for OUR OWN fetches -- the render report, which the
# server reads rather than the browser. It may be the loopback address, which
# is what you want on the server: SIM_URL has to be the public one (the
# browser fetches the video), so going out to Cloudflare and back to ask
# ourselves for the report is a detour we do not need to make.
#
# Empty means "use SIM_URL".
SIM_INTERNAL_URL = os.environ.get("SIM_INTERNAL_URL", "").rstrip("/")

# The port the app binds. Loopback only; nginx fronts it.
PORT = int(os.environ.get("PORT", "8790"))

# ── the robot agent ────────────────────────────────────────────────────────────
#
# The agent runs ON the robot and dials out to this site. This site never holds
# a machine credential -- only a bearer token that reaches one robot.
#
# The owner's secret for the private pages (the ducks, the queued commands).
# Empty means those pages do not exist at all: there is no half-open door.
OWNER_TOKEN = os.environ.get("OWNER_TOKEN", "") or None

# How long the agent may hold a poll open before we answer with an empty list.
# This is what makes it a long-poll instead of a busy loop.
AGENT_POLL_HOLD_S = float(os.environ.get("AGENT_POLL_HOLD_S", "25"))
# How long a command stays valid.
AGENT_COMMAND_TTL_S = int(os.environ.get("AGENT_COMMAND_TTL_S", "60"))
# How old a command's issued_at may be before the agent refuses it.
AGENT_COMMAND_MAX_SKEW_S = int(os.environ.get("AGENT_COMMAND_MAX_SKEW_S", "60"))
# A duck is "offline" when no heartbeat has landed for this long -- NOT when a
# poll fails. The agent polls constantly; heartbeats are what say the robot is
# alive and well.
AGENT_HEARTBEAT_TIMEOUT_S = float(os.environ.get("AGENT_HEARTBEAT_TIMEOUT_S", "120"))
# How often the agent should send a heartbeat.
AGENT_HEARTBEAT_INTERVAL_S = int(os.environ.get("AGENT_HEARTBEAT_INTERVAL_S", "30"))
