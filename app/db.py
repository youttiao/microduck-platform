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
import time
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

-- Finished training runs.
--
-- The training box's status file holds ONE run at a time: the next run
-- overwrites it, and the clips it names are deleted from the Hub as new ones
-- are pushed. So a run that has ended is copied here before it disappears --
-- otherwise the last success goes with it and there is nothing left to look
-- back at.
--
-- `payload` is the status file's own run block, kept whole: the numbers, the
-- curve, the note. A field nobody thought of today is still in there
-- tomorrow.
CREATE TABLE IF NOT EXISTS training_run (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_key       TEXT NOT NULL UNIQUE,
    task_id       TEXT NOT NULL,
    label         TEXT,
    source        TEXT,
    iteration     INTEGER,
    total_iters   INTEGER,
    updated_at    TEXT,
    clip          TEXT,
    published_repo TEXT,
    payload       TEXT NOT NULL,
    archived_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS site_setting (
    key    TEXT PRIMARY KEY,
    value  TEXT
);

-- The motion library's votes. One row per motion with the running count,
-- one row per (motion, visitor) so the same person cannot push a motion up
-- twice. The visitor id is a signed cookie -- there is no account here and
-- no personal data: the id is random and is never tied to anything else.
CREATE TABLE IF NOT EXISTS motion_vote (
    slug       TEXT PRIMARY KEY,
    votes      INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS motion_voter (
    slug       TEXT NOT NULL,
    visitor    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (slug, visitor)
);

-- The robots that have an agent running on them. The token is stored hashed:
-- the site only ever hands it out once, at the moment it is minted.
CREATE TABLE IF NOT EXISTS robot (
    robot_id      TEXT PRIMARY KEY,
    agent_id      TEXT,
    name          TEXT,
    token_hash    TEXT NOT NULL,
    revoked       INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    last_seen     REAL,
    last_heartbeat REAL,
    health        TEXT,
    policies      TEXT,
    armed_until   REAL,
    state         TEXT,
    note          TEXT
);

-- The queue. A command is one-shot: it carries a nonce that is never reused,
-- and it stays in this table after it is delivered so the nonce stays spent.
CREATE TABLE IF NOT EXISTS command (
    command_id  TEXT PRIMARY KEY,
    robot_id    TEXT NOT NULL,
    op          TEXT NOT NULL,
    args        TEXT NOT NULL,
    nonce       TEXT NOT NULL UNIQUE,
    tier        TEXT NOT NULL,
    status      TEXT NOT NULL,
    issued_at   REAL NOT NULL,
    expires_at  REAL NOT NULL,
    created_at  REAL NOT NULL,
    sent_at     REAL,
    result      TEXT,
    note        TEXT
);

CREATE INDEX IF NOT EXISTS command_queue ON command (robot_id, status, created_at);
CREATE INDEX IF NOT EXISTS command_recent ON command (robot_id, created_at);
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
    # The schema is applied on every connection, not only at startup. It is a
    # handful of CREATE TABLE IF NOT EXISTS statements -- microseconds -- and
    # it means a table added to SCHEMA exists the moment the code that wants
    # it runs, whatever opened the database: the app, the CLI, a test.
    conn.executescript(SCHEMA)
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


# --------------------------------------------------------------------------- finished training runs


_TRAINING_RUN_FIELDS = (
    "task_id",
    "label",
    "source",
    "iteration",
    "total_iters",
    "updated_at",
    "clip",
    "published_repo",
)


def training_run_put(run_key: str, **fields: Any) -> dict:
    """Write one finished run. Only the fields given are changed.

    The payload is the status file's own run block, kept as JSON: it is the
    run as it stood when it ended, and it is the only copy that will exist
    once the training box overwrites the file it came from.
    """
    payload = fields.get("payload")
    if payload is not None and not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False)
    clean = {k: v for k, v in fields.items() if k in _TRAINING_RUN_FIELDS and v is not None}
    stamp = now()

    with db() as conn:
        row = conn.execute("SELECT * FROM training_run WHERE run_key = ?", (run_key,)).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO training_run (run_key, task_id, label, source, iteration, total_iters,
                                          updated_at, clip, published_repo, payload, archived_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_key,
                    clean.get("task_id", ""),
                    clean.get("label"),
                    clean.get("source"),
                    clean.get("iteration"),
                    clean.get("total_iters"),
                    clean.get("updated_at"),
                    clean.get("clip"),
                    clean.get("published_repo"),
                    payload or "{}",
                    stamp,
                ),
            )
        else:
            current = dict(row)
            merged = {k: clean.get(k, current.get(k)) for k in _TRAINING_RUN_FIELDS}
            conn.execute(
                """
                UPDATE training_run SET task_id = ?, label = ?, source = ?, iteration = ?,
                       total_iters = ?, updated_at = ?, clip = ?, published_repo = ?, payload = ?
                WHERE run_key = ?
                """,
                (
                    merged["task_id"],
                    merged["label"],
                    merged["source"],
                    merged["iteration"],
                    merged["total_iters"],
                    merged["updated_at"],
                    merged["clip"],
                    merged["published_repo"],
                    payload or current.get("payload") or "{}",
                    run_key,
                ),
            )
        row = conn.execute("SELECT * FROM training_run WHERE run_key = ?", (run_key,)).fetchone()
    return dict(row)


def training_runs() -> list[dict]:
    """Every archived run, newest first. The payload comes back as a dict."""
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM training_run ORDER BY archived_at DESC, rowid DESC"
        ).fetchall()
    out = []
    for r in rows:
        row = dict(r)
        try:
            row["payload"] = json.loads(row.get("payload") or "{}")
        except (TypeError, ValueError):
            row["payload"] = {}
        out.append(row)
    return out


def training_run_get(run_key: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM training_run WHERE run_key = ?", (run_key,)).fetchone()
    if not row:
        return None
    out = dict(row)
    try:
        out["payload"] = json.loads(out.get("payload") or "{}")
    except (TypeError, ValueError):
        out["payload"] = {}
    return out


def training_run_by_id(row_id: int) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM training_run WHERE id = ?", (row_id,)).fetchone()
    return dict(row) if row else None


def training_run_delete(run_key: str) -> None:
    """Forget an archived run. Used when a run turns out to be still going."""
    with db() as conn:
        conn.execute("DELETE FROM training_run WHERE run_key = ?", (run_key,))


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


# --------------------------------------------------------------------------- robots


def robot_put(
    robot_id: str,
    token_hash: str,
    *,
    name: str | None = None,
    agent_id: str | None = None,
    note: str | None = None,
    revoked: bool = False,
) -> dict:
    """Create or update a robot row. The token hash never changes once set."""
    stamp = time.time()
    with db() as conn:
        conn.execute(
            """
            INSERT INTO robot (robot_id, token_hash, name, agent_id, note, revoked, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(robot_id) DO UPDATE SET
                name      = COALESCE(excluded.name, robot.name),
                agent_id  = COALESCE(excluded.agent_id, robot.agent_id),
                note      = COALESCE(excluded.note, robot.note),
                revoked   = excluded.revoked
            """,
            (robot_id, token_hash, name, agent_id, note, int(revoked), stamp),
        )
        row = conn.execute("SELECT * FROM robot WHERE robot_id = ?", (robot_id,)).fetchone()
    return dict(row)


def robot_get(robot_id: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM robot WHERE robot_id = ?", (robot_id,)).fetchone()
    return dict(row) if row else None


def robot_by_token_hash(token_hash: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM robot WHERE token_hash = ?", (token_hash,)).fetchone()
    return dict(row) if row else None


def robot_by_agent_id(agent_id: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM robot WHERE agent_id = ?", (agent_id,)).fetchone()
    return dict(row) if row else None


def robots() -> list[dict]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM robot ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


def robot_touch(robot_id: str, **fields: Any) -> None:
    """Update the volatile parts of a robot row (last seen, health, state)."""
    allowed = {"last_seen", "last_heartbeat", "health", "policies", "armed_until", "state", "agent_id"}
    clean = {k: v for k, v in fields.items() if k in allowed}
    if not clean:
        return
    assignments = ", ".join(f"{k} = ?" for k in clean)
    with db() as conn:
        conn.execute(f"UPDATE robot SET {assignments} WHERE robot_id = ?", (*clean.values(), robot_id))


def robot_revoke(robot_id: str, revoked: bool = True) -> None:
    with db() as conn:
        conn.execute("UPDATE robot SET revoked = ? WHERE robot_id = ?", (int(revoked), robot_id))


# --------------------------------------------------------------------------- commands


def command_insert(command: dict) -> dict:
    with db() as conn:
        conn.execute(
            """
            INSERT INTO command (command_id, robot_id, op, args, nonce, tier, status,
                                 issued_at, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                command["command_id"],
                command["robot_id"],
                command["op"],
                json.dumps(command["args"], ensure_ascii=False),
                command["nonce"],
                command["tier"],
                "queued",
                command["issued_at"],
                command["expires_at"],
                command["created_at"],
            ),
        )
        row = conn.execute(
            "SELECT * FROM command WHERE command_id = ?", (command["command_id"],)
        ).fetchone()
    return dict(row)


def command_get(command_id: str) -> dict | None:
    with db() as conn:
        row = conn.execute("SELECT * FROM command WHERE command_id = ?", (command_id,)).fetchone()
    return dict(row) if row else None


def command_take(robot_id: str, limit: int = 1) -> list[dict]:
    """The queued commands for a robot, marked as sent.

    One transaction, so two polls at once cannot hand out the same command
    twice -- the command envelope is one-shot.

    **Take exactly as many as you are going to hand over.** A command marked
    `sent` is never offered again -- not on the next poll, not ever. The poll
    handler hands over one command per poll, so this takes one.

    It used to take four. That was a silent loss: the handler marked all four
    `sent` and then sent only the first, so the other three sat in `sent`
    forever -- never delivered, never retried, and the owner's page showed
    them as sent with no result. Queue two commands and the second one
    vanished without a trace.
    """
    stamp = time.time()
    with db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM command
            WHERE robot_id = ? AND status = 'queued' AND expires_at > ?
            ORDER BY created_at
            LIMIT ?
            """,
            (robot_id, stamp, limit),
        ).fetchall()
        taken = [dict(r) for r in rows]
        for row in taken:
            conn.execute(
                "UPDATE command SET status = 'sent', sent_at = ? WHERE command_id = ?",
                (stamp, row["command_id"]),
            )
    for row in taken:
        try:
            row["args"] = json.loads(row["args"])
        except (TypeError, ValueError):
            row["args"] = {}
    return taken


def command_set_result(
    command_id: str,
    status: str,
    result: dict | None = None,
    note: str | None = None,
) -> None:
    with db() as conn:
        conn.execute(
            "UPDATE command SET status = ?, result = ?, note = ? WHERE command_id = ?",
            (
                status,
                json.dumps(result, ensure_ascii=False) if result is not None else None,
                note,
                command_id,
            ),
        )


def command_history(robot_id: str, limit: int = 20) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM command WHERE robot_id = ? ORDER BY created_at DESC LIMIT ?",
            (robot_id, limit),
        ).fetchall()
    out = []
    for r in rows:
        row = dict(r)
        for key in ("args", "result"):
            raw = row.get(key)
            try:
                row[key] = json.loads(raw) if raw else None
            except (TypeError, ValueError):
                row[key] = None
        out.append(row)
    return out


# --------------------------------------------------------------------------- motion votes


def motion_votes() -> dict[str, int]:
    """{slug: votes} for every motion that has been voted for."""
    with db() as conn:
        rows = conn.execute("SELECT slug, votes FROM motion_vote").fetchall()
    return {r["slug"]: int(r["votes"]) for r in rows}


def vote_motion(slug: str, visitor: str) -> tuple[int, bool]:
    """Count a vote for `slug` from `visitor`. Returns (votes, counted).

    The same visitor voting twice does not count twice: the vote is a
    signal about WHICH motion to train, not a popularity contest, so one
    vote per person per motion is the whole metric.
    """
    stamp = now()
    with db() as conn:
        row = conn.execute(
            "SELECT visitor FROM motion_voter WHERE slug = ? AND visitor = ?",
            (slug, visitor),
        ).fetchone()
        if row is not None:
            count = conn.execute(
                "SELECT votes FROM motion_vote WHERE slug = ?", (slug,)
            ).fetchone()
            return (int(count["votes"]) if count else 0, False)
        conn.execute(
            "INSERT INTO motion_voter (slug, visitor, created_at) VALUES (?, ?, ?)",
            (slug, visitor, stamp),
        )
        conn.execute(
            "INSERT INTO motion_vote (slug, votes, updated_at) VALUES (?, 1, ?) "
            "ON CONFLICT(slug) DO UPDATE SET votes = votes + 1, updated_at = excluded.updated_at",
            (slug, stamp),
        )
        count = conn.execute(
            "SELECT votes FROM motion_vote WHERE slug = ?", (slug,)
        ).fetchone()
    return (int(count["votes"]) if count else 1, True)


def motion_voted_by(slug: str, visitor: str) -> bool:
    """Has this visitor already voted for this motion?"""
    with db() as conn:
        row = conn.execute(
            "SELECT 1 FROM motion_voter WHERE slug = ? AND visitor = ?",
            (slug, visitor),
        ).fetchone()
    return row is not None
