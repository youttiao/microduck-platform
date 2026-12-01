"""Runtime configuration, all from the environment so nothing secret lives in the repo."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# The Hugging Face account whose tagged repos make up the catalogue.
HF_OWNER = os.environ.get("HF_OWNER", "youttiao")
# Repos must carry this tag to be listed as policies.
HF_TAG = os.environ.get("HF_TAG", "microduck")
# Optional. Only needed once private (paid) policies exist; public repos need nothing.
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

# The port the app binds. Loopback only; nginx fronts it.
PORT = int(os.environ.get("PORT", "8790"))
