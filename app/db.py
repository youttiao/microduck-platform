"""SQLite storage.

The target server has 1 vCPU and 1 GB of RAM, so this is deliberately a single
file with a handful of tables and no ORM. Everything the site owns is small:
the metadata we write about a policy, the state of the training task board, and
a cache of what the Hub currently holds.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .config import DB_PATH

_LOCAL = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_meta (
    repo_id      TEXT PRIMARY KEY,
    name         TEXT,
    zh           TEXT,
    behaviour    TEXT,
    walks        TEXT,
    falls        TEXT,
    spins        TEXT,
    licence      TEXT,
    preview_url  TEXT,
    notes        TEXT,
    period_s     REAL,
    install_class TEXT,
    published    INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_status (
    task_id    TEXT PRIMARY KEY,
    status     TEXT NOT NULL DEFAULT '待训',
    note       TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_cache (
    repo_id     TEXT PRIMARY KEY,
    manifest    TEXT,
    siblings    TEXT,
    fetched_at  TEXT NOT NULL,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS site_setting (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
"""

# The four states a training task can be in, in the order the board shows them.
TASK_STATUSES = ("待训", "训练中", "已发布", "已上架")


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """A connection, committed on success.

    One connection per thread: the app serves requests from a thread pool and
    sqlite3 connections are not safe to share across threads.
    """
    conn = getattr(_LOCAL, "conn", None)
    if conn is None:
        conn = _connect()
        _LOCAL.conn = conn
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init_db() -> None:
    with db() as conn:
        conn.executescript(SCHEMA)


# --------------------------------------------------------------------------- policy metadata


def set_policy_meta(repo_id: str, **fields: Any) -> dict:
    """Write the site's own notes about a policy. Unknown keys are ignored."""
    allowed = {
        "name",
        "zh",
        "behaviour",
        "walks",
        "falls",
        "spins",
        "licence",
        "preview_url",
        "notes",
        "period_s",
        "install_class",
        "published",
    }
    clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
    stamp = now()

    with db() as conn:
        row = conn.execute("SELECT * FROM policy_meta WHERE repo_id = ?", (repo_id,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO policy_meta (repo_id, created_at, updated_at) VALUES (?, ?, ?)",
                (repo_id, stamp, stamp),
            )
        if clean:
            assignments = ", ".join(f"{k} = ?" for k in clean)
            conn.execute(
                f"UPDATE policy_meta SET {assignments}, updated_at = ? WHERE repo_id = ?",
                (*clean.values(), stamp, repo_id),
            )
        out = conn.execute("SELECT * FROM policy_meta WHERE repo_id = ?", (repo_id,)).fetchone()
    return dict(out)


def get_policy_meta(repo_id: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM policy_meta WHERE repo_id = ?", (repo_id,)).fetchone()
    return dict(row) if row else None


def all_policy_meta() -> dict[str, dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM policy_meta").fetchall()
    return {r["repo_id"]: dict(r) for r in rows}


# --------------------------------------------------------------------------- task board


def set_task_status(task_id: str, status: str, note: str | None = None) -> None:
    if status not in TASK_STATUSES:
        raise ValueError(f"status must be one of {TASK_STATUSES}, not {status!r}")
    with db() as conn:
        conn.execute(
            """
            INSERT INTO task_status (task_id, status, note, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET status = excluded.status,
                                               note = excluded.note,
                                               updated_at = excluded.updated_at
            """,
            (task_id, status, note, now()),
        )


def task_statuses() -> dict[str, dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM task_status").fetchall()
    return {r["task_id"]: dict(r) for r in rows}


# --------------------------------------------------------------------------- catalogue cache


def cache_put(repo_id: str, manifest: dict | None, siblings: list | None, error: str | None = None) -> None:
    with db() as conn:
        conn.execute(
            """
            INSERT INTO catalog_cache (repo_id, manifest, siblings, fetched_at, error)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(repo_id) DO UPDATE SET manifest = excluded.manifest,
                                               siblings = excluded.siblings,
                                               fetched_at = excluded.fetched_at,
                                               error = excluded.error
            """,
            (
                repo_id,
                json.dumps(manifest, ensure_ascii=False) if manifest is not None else None,
                json.dumps(siblings) if siblings is not None else None,
                now(),
                error,
            ),
        )


def cache_all() -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM catalog_cache").fetchall()
    out = []
    for r in rows:
        entry = dict(r)
        for key in ("manifest", "siblings"):
            raw = entry.get(key)
            try:
                entry[key] = json.loads(raw) if raw else None
            except (TypeError, ValueError):
                entry[key] = None
        out.append(entry)
    return out


def cache_age_seconds() -> float | None:
    with db() as conn:
        row = conn.execute("SELECT MAX(fetched_at) AS t FROM catalog_cache").fetchone()
    if not row or not row["t"]:
        return None
    try:
        stamp = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - stamp).total_seconds()


# --------------------------------------------------------------------------- settings


def set_setting(key: str, value: str) -> None:
    with db() as conn:
        conn.execute(
            "INSERT INTO site_setting (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def get_setting(key: str, default: str | None = None) -> str | None:
    with db() as conn:
        row = conn.execute("SELECT value FROM site_setting WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default
