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

# How long a catalogue listing stays fresh before we ask the Hub again.
CATALOG_TTL_S = int(os.environ.get("CATALOG_TTL_S", "900"))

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

# The port the app binds. Loopback only; nginx fronts it.
PORT = int(os.environ.get("PORT", "8790"))
