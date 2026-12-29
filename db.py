"""
db.py — SQLite Schema, Versioned Migrations & Query Helpers
===========================================================
Single source of truth for the database.
Supports:
  - Versioned schema migrations (PRAGMA user_version)
  - WAL mode configured once at initialization
  - Case-insensitive normalized app matching (app_id)
  - Atomic alert deduplication via UNIQUE(app_id, date, level)
  - Cross-process event bus (events table) for SSE alerts
  - Tracker heartbeat & pause state (runtime_state table)
  - Per-app settings (enforcement mode, category, snooze, override)
  - Goals, focus sessions, privacy deletion, backup, and integrity checks
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from config import (
    DEFAULT_ALIASES,
    display_app_name,
    load_config,
    normalize_app_id,
    resolve_db_path,
    suggest_category,
)

# ── Paths & Config ────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent
DB_PATH: Path = resolve_db_path()
LATEST_SCHEMA_VERSION = 9
_shared_connection: ContextVar[sqlite3.Connection | None] = ContextVar("shared_connection", default=None)


def set_db_path(path: Path | str) -> None:
    """Override the database path (used by tests and CLI flags)."""
    global DB_PATH
    DB_PATH = Path(path).resolve()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _local_now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ── Connection factory ────────────────────────────────────────────────────────


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """
    Yield a SQLite connection with row access, busy timeout, and foreign keys.
    Commits on clean exit, rolls back on exception, and always closes handle.
    """
    shared = _shared_connection.get()
    if shared is not None:
        yield shared
        return
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


@contextmanager
def policy_transaction() -> Iterator[sqlite3.Connection]:
    """Serialize policy checks and changes with tracker counter writes."""
    with get_connection() as con:
        if _shared_connection.get() is not None:
            yield con
            return
        con.execute("BEGIN IMMEDIATE")
        token = _shared_connection.set(con)
        try:
            yield con
        finally:
            _shared_connection.reset(token)


# ── Schema Migrations ─────────────────────────────────────────────────────────


def _table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    rows = con.execute(f"PRAGMA table_info({table})").fetchall()
    return {r["name"] for r in rows}


def _migrate_v1(con: sqlite3.Connection) -> None:
    """Base schema, alert deduplication, and core indexes."""
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS usage (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            app_name  TEXT    NOT NULL,
            date      TEXT    NOT NULL,
            seconds   INTEGER NOT NULL DEFAULT 0,
            last_seen TEXT,
            UNIQUE(app_name, date)
        );

        CREATE TABLE IF NOT EXISTS usage_hourly (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            app_name  TEXT    NOT NULL,
            date      TEXT    NOT NULL,
            hour      INTEGER NOT NULL,
            seconds   INTEGER NOT NULL DEFAULT 0,
            UNIQUE(app_name, date, hour)
        );

        CREATE TABLE IF NOT EXISTS limits (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            app_name    TEXT    NOT NULL UNIQUE,
            limit_mins  INTEGER NOT NULL DEFAULT 60,
            enabled     INTEGER NOT NULL DEFAULT 1,
            updated_at  TEXT
        );

        CREATE TABLE IF NOT EXISTS alerts (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            app_name  TEXT    NOT NULL,
            date      TEXT    NOT NULL,
            level     TEXT    NOT NULL,
            fired_at  TEXT    NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_usage_date ON usage(date);
        CREATE INDEX IF NOT EXISTS idx_usage_hourly_date_hour ON usage_hourly(date, hour);
        CREATE INDEX IF NOT EXISTS idx_alerts_date ON alerts(date);
        """
    )

    # Deduplicate legacy alerts (case-insensitive) keeping the earliest entry
    alert_cols = _table_columns(con, "alerts")
    if "app_id" not in alert_cols:
        con.execute("ALTER TABLE alerts ADD COLUMN app_id TEXT")
    rows = con.execute("SELECT id, app_name, date, level FROM alerts ORDER BY id ASC").fetchall()
    seen: set[tuple[str, str, str]] = set()
    to_delete: list[int] = []
    to_update: list[tuple[str, int]] = []
    for row in rows:
        app_id = normalize_app_id(row["app_name"])
        key = (app_id, row["date"], row["level"])
        if key in seen:
            to_delete.append(row["id"])
        else:
            seen.add(key)
            to_update.append((app_id, row["id"]))
    if to_delete:
        con.executemany("DELETE FROM alerts WHERE id = ?", [(i,) for i in to_delete])
    if to_update:
        con.executemany("UPDATE alerts SET app_id = ? WHERE id = ?", to_update)

    con.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_unique ON alerts(app_id, date, level)"
    )


def _migrate_v2(con: sqlite3.Connection) -> None:
    """
    Production tables: runtime_state, cross-process events bus,
    per-app settings, goals, focus sessions, and extended alert/limit columns.
    """
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS runtime_state (
            key        TEXT PRIMARY KEY,
            value      TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS events (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type   TEXT NOT NULL,
            app_name     TEXT,
            level        TEXT,
            title        TEXT,
            body         TEXT,
            payload_json TEXT,
            created_at   TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_id ON events(id);

        CREATE TABLE IF NOT EXISTS app_settings (
            app_id            TEXT PRIMARY KEY,
            display_name      TEXT,
            category          TEXT,
            enforcement_mode  TEXT NOT NULL DEFAULT 'notify',
            excluded          INTEGER NOT NULL DEFAULT 0,
            snooze_count_date TEXT,
            snooze_count      INTEGER NOT NULL DEFAULT 0,
            snoozed_until     TEXT,
            override_until    TEXT,
            temp_limit_mins   INTEGER,
            temp_limit_date   TEXT,
            updated_at        TEXT
        );

        CREATE TABLE IF NOT EXISTS goals (
            key        TEXT PRIMARY KEY,
            value_mins INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS focus_sessions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            mode          TEXT NOT NULL DEFAULT 'pomodoro',
            label         TEXT,
            duration_mins INTEGER NOT NULL,
            started_at    TEXT NOT NULL,
            ended_at      TEXT,
            completed     INTEGER NOT NULL DEFAULT 0,
            notes         TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_focus_started_at ON focus_sessions(started_at);

        CREATE TABLE IF NOT EXISTS settings (
            key        TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    # Extend alerts table safely
    alert_cols = _table_columns(con, "alerts")
    for col, col_type in (
        ("title", "TEXT"),
        ("body", "TEXT"),
        ("created_at_utc", "TEXT"),
    ):
        if col not in alert_cols:
            con.execute(f"ALTER TABLE alerts ADD COLUMN {col} {col_type}")

    # Extend limits table safely
    limit_cols = _table_columns(con, "limits")
    for col, col_def in (
        ("app_id", "TEXT"),
        ("enforcement_mode", "TEXT NOT NULL DEFAULT 'notify'"),
        ("category", "TEXT"),
    ):
        if col not in limit_cols:
            con.execute(f"ALTER TABLE limits ADD COLUMN {col} {col_def}")

    # Backfill app_id for limits and merge case-insensitive duplicates cleanly
    lim_rows = con.execute(
        "SELECT id, app_name, limit_mins, enabled, updated_at FROM limits ORDER BY id ASC"
    ).fetchall()
    by_app_id: dict[str, int] = {}
    for row in lim_rows:
        app_id = normalize_app_id(row["app_name"])
        if app_id in by_app_id:
            # Keep newest updated row
            prev_id = by_app_id[app_id]
            con.execute("DELETE FROM limits WHERE id = ?", (prev_id,))
        by_app_id[app_id] = row["id"]
        con.execute(
            "UPDATE limits SET app_id = ? WHERE id = ?",
            (app_id, row["id"]),
        )
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_limits_app_id ON limits(app_id)")

    # Ensure sensible default daily goal exists
    now = _utc_now_iso()
    con.execute(
        "INSERT OR IGNORE INTO goals (key, value_mins, updated_at) VALUES (?, ?, ?)",
        ("daily_screen_time", 300, now),
    )
    con.execute(
        "INSERT OR IGNORE INTO goals (key, value_mins, updated_at) VALUES (?, ?, ?)",
        ("daily_focus_time", 120, now),
    )
    con.execute(
        "INSERT OR IGNORE INTO goals (key, value_mins, updated_at) VALUES (?, ?, ?)",
        ("daily_entertainment_time", 60, now),
    )


def _migrate_v3(con: sqlite3.Connection) -> None:
    """
    Phase 7–9 tables: schedules (focus/break/wind-down/weekday & weekend limits),
    category_limits, and custom category_rules.
    """
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS schedules (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT    NOT NULL,
            schedule_type TEXT    NOT NULL DEFAULT 'custom',
            days_of_week  TEXT    NOT NULL DEFAULT 'mon,tue,wed,thu,fri',
            start_time    TEXT    NOT NULL DEFAULT '09:00',
            end_time      TEXT    NOT NULL DEFAULT '17:00',
            app_id        TEXT,
            limit_mins    INTEGER,
            enabled       INTEGER NOT NULL DEFAULT 1,
            created_at    TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_schedules_type ON schedules(schedule_type);

        CREATE TABLE IF NOT EXISTS category_limits (
            category   TEXT    PRIMARY KEY,
            limit_mins INTEGER NOT NULL DEFAULT 0,
            enabled    INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS category_rules (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern    TEXT    NOT NULL UNIQUE,
            category   TEXT    NOT NULL,
            is_focus   INTEGER NOT NULL DEFAULT 0,
            created_at TEXT    NOT NULL
        );
        """
    )

    now = _utc_now_iso()
    existing_sched = con.execute("SELECT COUNT(*) FROM schedules").fetchone()[0]
    if existing_sched == 0:
        con.executemany(
            """
            INSERT INTO schedules (name, schedule_type, days_of_week, start_time, end_time, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("Morning Work Focus", "work_focus", "mon,tue,wed,thu,fri", "09:00", "12:00", 0, now),
                ("Lunch Break", "break", "mon,tue,wed,thu,fri", "12:00", "13:00", 0, now),
                ("Afternoon Work Focus", "work_focus", "mon,tue,wed,thu,fri", "13:00", "17:00", 0, now),
                ("Wind-down Quiet Hours", "wind_down", "mon,tue,wed,thu,fri,sat,sun", "22:30", "07:00", 1, now),
            ],
        )


def _migrate_v5(con: sqlite3.Connection) -> None:
    """Quiz Gate table for 10-MCQ extensions (current affairs online / BODMAS offline)."""
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS quiz_attempts (
            id                   INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id               TEXT    NOT NULL,
            app_name             TEXT    NOT NULL,
            mode                 TEXT    NOT NULL,
            topic                TEXT    NOT NULL,
            difficulty           TEXT    NOT NULL DEFAULT 'medium',
            requested_extra_mins INTEGER NOT NULL DEFAULT 15,
            questions_json       TEXT    NOT NULL,
            answers_json         TEXT,
            score                INTEGER,
            total_questions      INTEGER NOT NULL DEFAULT 10,
            pass_threshold       INTEGER NOT NULL DEFAULT 7,
            passed               INTEGER NOT NULL DEFAULT 0,
            grant_token          TEXT,
            grant_used           INTEGER NOT NULL DEFAULT 0,
            grant_expires_at     TEXT,
            created_at           TEXT    NOT NULL,
            submitted_at         TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_quiz_app_created ON quiz_attempts(app_id, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_quiz_grant_token
            ON quiz_attempts(grant_token) WHERE grant_token IS NOT NULL;
        """
    )


def _migrate_v6(con: sqlite3.Connection) -> None:
    """Store only daily totals and decisions needed to enforce limits."""
    for statement in (
        ("CREATE TABLE IF NOT EXISTS limit_daily (day TEXT NOT NULL, app_id TEXT NOT NULL, "
        "category TEXT NOT NULL, seconds INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, app_id))"),
        ("CREATE TABLE IF NOT EXISTS limit_locks (day TEXT NOT NULL, scope TEXT NOT NULL, "
        "target TEXT NOT NULL, minutes INTEGER NOT NULL, level TEXT NOT NULL, "
        "close_opt_in INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, scope, target))"),
        ("CREATE TABLE IF NOT EXISTS limit_waits (day TEXT NOT NULL, scope TEXT NOT NULL, "
        "target TEXT NOT NULL, started_at REAL NOT NULL, last_tick REAL NOT NULL, "
        "progress REAL NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY(day, scope, target))"),
        ("CREATE TABLE IF NOT EXISTS limit_emergencies (token TEXT PRIMARY KEY, day TEXT NOT NULL, "
        "scope TEXT NOT NULL, target TEXT NOT NULL, started_at REAL NOT NULL, last_tick REAL NOT NULL, "
        "progress REAL NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0)"),
        ("CREATE TABLE IF NOT EXISTS limit_grants (day TEXT NOT NULL, scope TEXT NOT NULL, "
        "target TEXT NOT NULL, expires_at REAL NOT NULL, PRIMARY KEY(day, scope, target))"),
        ("CREATE TABLE IF NOT EXISTS limit_audit (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, "
        "action TEXT NOT NULL, scope TEXT NOT NULL, target TEXT NOT NULL)"),
    ):
        con.execute(statement)
    cols = _table_columns(con, "limits")
    if "close_opt_in" not in cols:
        con.execute("ALTER TABLE limits ADD COLUMN close_opt_in INTEGER NOT NULL DEFAULT 0")
    if "level" not in _table_columns(con, "category_limits"):
        con.execute("ALTER TABLE category_limits ADD COLUMN level TEXT NOT NULL DEFAULT 'notify'")
    if "level" not in _table_columns(con, "schedules"):
        con.execute("ALTER TABLE schedules ADD COLUMN level TEXT NOT NULL DEFAULT 'notify'")
        con.execute("UPDATE schedules SET level=COALESCE("
                    "(SELECT enforcement_mode FROM app_settings WHERE app_id=schedules.app_id),"
                    "(SELECT enforcement_mode FROM limits WHERE app_id=schedules.app_id),'notify')")
    con.execute("UPDATE limits SET close_opt_in=1 WHERE enforcement_mode='graceful_close'")
    for old, new in (("gentle_reminder", "notify"), ("snooze", "wait"),
                     ("focus_restriction", "notify"), ("graceful_close", "block")):
        con.execute("UPDATE limits SET enforcement_mode=? WHERE enforcement_mode=?", (new, old))
        con.execute("UPDATE app_settings SET enforcement_mode=? WHERE enforcement_mode=?", (new, old))
        con.execute("UPDATE schedules SET level=? WHERE level=?", (new, old))
    day = date.today().isoformat()
    rows = con.execute("SELECT app_name, SUM(seconds) AS seconds FROM usage WHERE date=? GROUP BY app_name", (day,))
    for row in rows.fetchall():
        app_id = normalize_app_id(row["app_name"])
        category = _limit_category(con, app_id)
        con.execute("INSERT INTO limit_daily(day,app_id,category,seconds) VALUES(?,?,?,?) "
                    "ON CONFLICT(day,app_id) DO UPDATE SET seconds=seconds+excluded.seconds",
                    (day, app_id, category, int(row["seconds"] or 0)))


def _limit_category(con: sqlite3.Connection, app_id: str) -> str:
    setting = con.execute("SELECT category FROM app_settings WHERE app_id=?", (app_id,)).fetchone()
    limit = con.execute("SELECT category FROM limits WHERE app_id=?", (app_id,)).fetchone()
    rules = [dict(r) for r in con.execute("SELECT pattern,category FROM category_rules ORDER BY LENGTH(pattern) DESC,id")]
    return _category_from_sources(app_id, dict(setting) if setting else {}, dict(limit) if limit else {}, rules)


def _migrate_v7(con: sqlite3.Connection) -> None:
    """Normalize any remaining legacy focus modes in existing v6 databases."""
    for table, column in (("limits", "enforcement_mode"), ("app_settings", "enforcement_mode"),
                          ("schedules", "level"), ("category_limits", "level"), ("limit_locks", "level")):
        con.execute(f"UPDATE {table} SET {column}='notify' WHERE {column}='focus_restriction'")


def _migrate_v8(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS limit_extensions (
        day TEXT NOT NULL, scope TEXT NOT NULL, target TEXT NOT NULL,
        allowed_seconds INTEGER NOT NULL, PRIMARY KEY(day,scope,target))""")
    con.execute("""CREATE TABLE IF NOT EXISTS limit_quiz_attempts (
        id INTEGER PRIMARY KEY, day TEXT NOT NULL, created_at TEXT NOT NULL,
        app_id TEXT NOT NULL, scope TEXT NOT NULL, target TEXT NOT NULL,
        minutes INTEGER NOT NULL, questions_json TEXT NOT NULL, answers_json TEXT NOT NULL,
        submitted INTEGER NOT NULL DEFAULT 0)""")
    for row in con.execute("SELECT day,app_id,category FROM limit_daily").fetchall():
        con.execute("UPDATE limit_daily SET category=? WHERE day=? AND app_id=?",
                    (row["category"].casefold(), row["day"], row["app_id"]))


def _migrate_v9(con: sqlite3.Connection) -> None:
    import hashlib
    import uuid

    if "grant_id" not in _table_columns(con, "limit_quiz_attempts"):
        con.execute("ALTER TABLE limit_quiz_attempts ADD COLUMN grant_id TEXT")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS quiz_attempt_grant_id ON limit_quiz_attempts(grant_id)")
    for sql in (
        """CREATE TABLE IF NOT EXISTS quiz_grants (
            grant_id TEXT PRIMARY KEY, day TEXT NOT NULL, scope TEXT NOT NULL,
            target TEXT NOT NULL, minutes INTEGER NOT NULL CHECK(minutes > 0))""",
        """CREATE TABLE IF NOT EXISTS quiz_seen (
            fingerprint TEXT PRIMARY KEY, day TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS quiz_reports (
            fingerprint TEXT PRIMARY KEY, reason TEXT NOT NULL, day TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS quiz_interests (
            topic TEXT PRIMARY KEY, selected INTEGER NOT NULL DEFAULT 0,
            positive INTEGER NOT NULL DEFAULT 0, negative INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS quiz_pack_cache (
            id INTEGER PRIMARY KEY CHECK(id=1), payload BLOB NOT NULL, signature BLOB NOT NULL,
            fetched_at REAL NOT NULL, version INTEGER NOT NULL, published_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS quiz_pack_questions (
            id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, topic TEXT NOT NULL,
            question TEXT NOT NULL, options_json TEXT NOT NULL, correct_index INTEGER NOT NULL,
            explanation TEXT NOT NULL, source TEXT NOT NULL, date TEXT NOT NULL)""",
    ):
        con.execute(sql)
    for row in con.execute("SELECT * FROM limit_quiz_attempts").fetchall():
        identity = hashlib.sha256((str(row["id"]) + row["created_at"] + row["app_id"]
                                   + row["questions_json"]).encode()).hexdigest()
        grant_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "wellbeing-v8:" + identity))
        con.execute("UPDATE limit_quiz_attempts SET grant_id=? WHERE id=?", (grant_id, row["id"]))
        for question in json.loads(row["questions_json"]):
            fingerprint = hashlib.sha256(" ".join(question["question"].casefold().split()).encode()).hexdigest()
            con.execute("INSERT OR IGNORE INTO quiz_seen VALUES(?,?)", (fingerprint, row["day"]))
        if row["submitted"]:
            questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
            if sum(a == q["correct_index"] for a, q in zip(answers, questions, strict=True)) >= 6:
                con.execute("INSERT OR IGNORE INTO quiz_grants VALUES(?,?,?,?,?)",
                            (grant_id, row["day"], row["scope"], row["target"], row["minutes"]))


def init_db() -> None:
    """Create/upgrade tables safely and configure WAL mode once."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    existed = DB_PATH.exists() and DB_PATH.stat().st_size > 0
    if existed:
        with get_connection() as check:
            old_version = int(check.execute("PRAGMA user_version").fetchone()[0])
        if old_version < LATEST_SCHEMA_VERSION:
            _backup_before_migration()
    with get_connection() as con:
        con.execute("PRAGMA journal_mode=WAL")
        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        if version < 1:
            _migrate_v1(con)
            con.execute("PRAGMA user_version = 1")
            version = 1
        if version < 2:
            _migrate_v2(con)
            con.execute("PRAGMA user_version = 2")
            version = 2
        if version < 3:
            _migrate_v3(con)
            con.execute("PRAGMA user_version = 3")
            version = 3
        if version < 4:
            cols = _table_columns(con, "focus_sessions")
            if "paused_at" not in cols:
                con.execute("ALTER TABLE focus_sessions ADD COLUMN paused_at TEXT")
            if "paused_seconds" not in cols:
                con.execute("ALTER TABLE focus_sessions ADD COLUMN paused_seconds INTEGER NOT NULL DEFAULT 0")
            con.execute("PRAGMA user_version = 4")
            version = 4
        if version < 5:
            _migrate_v5(con)
            con.execute("PRAGMA user_version = 5")
            version = 5
        if version < 6:
            if not con.in_transaction:
                con.execute("BEGIN IMMEDIATE")
            version = int(con.execute("PRAGMA user_version").fetchone()[0])
            if version < 6:
                _migrate_v6(con)
                con.execute("PRAGMA user_version = 6")
                version = 6
        if version < 7:
            if not con.in_transaction:
                con.execute("BEGIN IMMEDIATE")
            _migrate_v7(con)
            con.execute("PRAGMA user_version = 7")
            version = 7
        if version < 8:
            if not con.in_transaction:
                con.execute("BEGIN IMMEDIATE")
            version = int(con.execute("PRAGMA user_version").fetchone()[0])
            if version < 8:
                _migrate_v8(con)
                con.execute("PRAGMA user_version = 8")
                version = 8
        if version < 9:
            if not con.in_transaction:
                con.execute("BEGIN IMMEDIATE")
            version = int(con.execute("PRAGMA user_version").fetchone()[0])
            if version < 9:
                _migrate_v9(con)
                con.execute("PRAGMA user_version = 9")
                version = 9
    print(f"[db] Initialised (schema v{version}) -> {DB_PATH}")


def _backup_before_migration() -> Path:
    """Verify a consistent copy before changing an existing database."""
    from uuid import uuid4

    folder = DB_PATH.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"wellbeing-backup-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex}.db"
    temporary = dest.with_suffix(".tmp")
    try:
        with get_connection() as source:
            target = sqlite3.connect(temporary)
            try:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Migration backup failed integrity check")
            finally:
                target.close()
        temporary.replace(dest)
        return dest
    finally:
        temporary.unlink(missing_ok=True)


def get_schema_version() -> int:
    with get_connection() as con:
        return int(con.execute("PRAGMA user_version").fetchone()[0])


# ── Runtime state, pause & heartbeat helpers ──────────────────────────────────


def set_runtime_state(key: str, value: Any) -> None:
    now = _utc_now_iso()
    serialized = None if value is None else str(value)
    with get_connection() as con:
        con.execute(
            """
            INSERT INTO runtime_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, serialized, now),
        )


def get_runtime_state(key: str, default: str | None = None) -> str | None:
    with get_connection() as con:
        row = con.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
    if row is None or row["value"] is None:
        return default
    return row["value"]


def claim_schedule_notice(schedule_id: int, occurrence: str) -> bool:
    """Claim one notification per schedule window, including across restarts."""
    with get_connection() as con:
        cur = con.execute(
            """INSERT INTO runtime_state (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            WHERE runtime_state.value IS NULL OR runtime_state.value != excluded.value""",
            (f"schedule_notice:{schedule_id}", occurrence, _utc_now_iso()),
        )
        return cur.rowcount > 0


def record_heartbeat(status: str = "active", pid: int | None = None, last_flush_at: str | None = None) -> None:
    now = _utc_now_iso()
    with get_connection() as con:
        items = [
            ("tracker_heartbeat", now, now),
            ("tracker_status", status, now),
        ]
        if pid is not None:
            items.append(("tracker_pid", str(pid), now))
        if last_flush_at is not None:
            items.append(("last_flush_at", last_flush_at, now))
        con.executemany(
            """
            INSERT INTO runtime_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            items,
        )


def set_pause_until(iso_utc: str | None) -> None:
    set_runtime_state("paused_until", iso_utc)


def get_pause_state() -> dict[str, Any]:
    paused_until = get_runtime_state("paused_until")
    if not paused_until:
        return {"paused": False, "paused_until": None}
    try:
        target = datetime.fromisoformat(paused_until)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        if target > now:
            return {"paused": True, "paused_until": target.isoformat(timespec="seconds").replace("+00:00", "Z")}
    except ValueError:
        pass
    return {"paused": False, "paused_until": None}


def get_tracker_health(stale_seconds: int = 20) -> dict[str, Any]:
    """Compute honest tracker liveness and tracking status from SQLite heartbeat."""
    with get_connection() as con:
        rows = con.execute("SELECT key, value FROM runtime_state").fetchall()
    state = {r["key"]: r["value"] for r in rows}
    heartbeat = state.get("tracker_heartbeat")
    raw_status = state.get("tracker_status") or "stopped"
    pause_state = get_pause_state()

    tracker_state = "unavailable"
    tracking_state = "unavailable"
    age_seconds: float | None = None

    if heartbeat:
        try:
            hb_dt = datetime.fromisoformat(heartbeat)
            if hb_dt.tzinfo is None:
                hb_dt = hb_dt.replace(tzinfo=UTC)
            age_seconds = max(0.0, (datetime.now(UTC) - hb_dt).total_seconds())
            if raw_status == "stopped":
                tracker_state = "stopped"
                tracking_state = "unavailable"
            elif age_seconds <= stale_seconds:
                tracker_state = "running"
                if pause_state["paused"] or raw_status == "paused":
                    tracking_state = "paused"
                elif raw_status in {"idle", "locked"}:
                    tracking_state = raw_status
                else:
                    tracking_state = "active"
            elif age_seconds <= stale_seconds * 3:
                tracker_state = "reconnecting"
                tracking_state = "reconnecting"
            else:
                tracker_state = "unavailable"
                tracking_state = "unavailable"
        except ValueError:
            pass

    return {
        "tracker": tracker_state,
        "tracking": tracking_state,
        "last_heartbeat": heartbeat,
        "heartbeat_age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
        "last_flush_at": state.get("last_flush_at"),
        "paused": pause_state["paused"],
        "paused_until": pause_state["paused_until"],
    }


# ── Cross-process Event Bus (SSE Alerts) ──────────────────────────────────────


def publish_event(
    event_type: str,
    app_name: str = "",
    level: str = "",
    title: str = "",
    body: str = "",
    payload: dict[str, Any] | None = None,
) -> int:
    now = _utc_now_iso()
    payload_json = json.dumps(payload or {})
    with get_connection() as con:
        cur = con.execute(
            """
            INSERT INTO events (event_type, app_name, level, title, body, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (event_type, app_name, level, title, body, payload_json, now),
        )
        return int(cur.lastrowid)


def get_latest_event_id() -> int:
    with get_connection() as con:
        row = con.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM events").fetchone()
    return int(row["max_id"]) if row else 0


def get_events_since(last_id: int, limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT id, event_type, app_name, level, title, body, payload_json, created_at
            FROM events
            WHERE id > ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (int(last_id), int(limit)),
        ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        try:
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
        except json.JSONDecodeError:
            item["payload"] = {}
        result.append(item)
    return result


# ── Usage Query & Write Helpers ───────────────────────────────────────────────


def _get_aliases_map() -> dict[str, str]:
    try:
        cfg = load_config()
        aliases = dict(cfg.tracking.aliases)
    except (OSError, TypeError, ValueError):
        aliases = dict(DEFAULT_ALIASES)
    custom = get_user_setting("aliases", {})
    if isinstance(custom, dict):
        for k, v in custom.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                aliases[normalize_app_id(k)] = v.strip()
    return aliases


def get_app_settings_map() -> dict[str, dict[str, Any]]:
    with get_connection() as con:
        rows = con.execute("SELECT * FROM app_settings").fetchall()
    return {r["app_id"]: dict(r) for r in rows}


def _effective_limit_row(limit_row: dict[str, Any] | None, settings_row: dict[str, Any] | None, today_str: str) -> dict[str, Any]:
    if limit_row is None:
        return {
            "limit_mins": None,
            "enabled": False,
            "enforcement_mode": (settings_row or {}).get("enforcement_mode") or "notify",
            "category": (settings_row or {}).get("category"),
        }
    temp_mins = None
    if settings_row and settings_row.get("temp_limit_date") == today_str and settings_row.get("temp_limit_mins"):
        temp_mins = int(settings_row["temp_limit_mins"])
    return {
        "limit_mins": temp_mins if temp_mins is not None else limit_row.get("limit_mins"),
        "enabled": bool(limit_row.get("enabled")),
        "enforcement_mode": (settings_row or {}).get("enforcement_mode")
        or limit_row.get("enforcement_mode")
        or "notify",
        "category": (settings_row or {}).get("category") or limit_row.get("category"),
    }


def _category_from_sources(app_id: str, settings: dict[str, Any], limit: dict[str, Any],
                           rules: list[dict[str, Any]]) -> str:
    """Prefer explicit app categories, then the longest matching rule, then defaults."""
    explicit = settings.get("category") or limit.get("category")
    if explicit:
        return explicit
    for rule in rules:
        if rule["pattern"] and rule["pattern"] in app_id:
            return rule["category"]
    return suggest_category(app_id)


def get_today_usage(target_date: str | None = None) -> list[dict[str, Any]]:
    """
    Return aggregated per-app usage for a given day (default: today),
    normalized case-insensitively so 'Code' and 'code.exe' combine cleanly.
    """
    day = target_date or date.today().isoformat()
    aliases = _get_aliases_map()
    with get_connection() as con:
        usage_rows = con.execute(
            "SELECT app_name, seconds, last_seen FROM usage WHERE date = ?",
            (day,),
        ).fetchall()
        limit_rows = con.execute(
            "SELECT app_id, app_name, limit_mins, enabled, enforcement_mode, category FROM limits"
        ).fetchall()
        setting_rows = con.execute("SELECT * FROM app_settings").fetchall()
        rules = [dict(r) for r in con.execute(
            "SELECT pattern, category FROM category_rules ORDER BY LENGTH(pattern) DESC, id ASC"
        ).fetchall()]

    limits_by_id = {
        (r["app_id"] or normalize_app_id(r["app_name"])): dict(r) for r in limit_rows
    }
    settings_by_id = {r["app_id"]: dict(r) for r in setting_rows}

    merged: dict[str, dict[str, Any]] = {}
    for row in usage_rows:
        app_id = normalize_app_id(row["app_name"])
        if app_id not in merged:
            st = settings_by_id.get(app_id)
            disp = (st and st.get("display_name")) or display_app_name(row["app_name"], aliases)
            merged[app_id] = {
                "app_id": app_id,
                "app_name": disp,
                "raw_name": row["app_name"],
                "seconds": 0,
                "last_seen": row["last_seen"],
            }
        merged[app_id]["seconds"] += int(row["seconds"] or 0)
        if row["last_seen"] and (
            not merged[app_id]["last_seen"] or row["last_seen"] > merged[app_id]["last_seen"]
        ):
            merged[app_id]["last_seen"] = row["last_seen"]

    result: list[dict[str, Any]] = []
    for app_id, entry in merged.items():
        lim_info = _effective_limit_row(limits_by_id.get(app_id), settings_by_id.get(app_id), day)
        st = settings_by_id.get(app_id) or {}
        cat = _category_from_sources(app_id, st, limits_by_id.get(app_id) or {}, rules)
        result.append(
            {
                "app_id": app_id,
                "app_name": entry["app_name"],
                "raw_name": entry["raw_name"],
                "seconds": entry["seconds"],
                "minutes": round(entry["seconds"] / 60.0, 1),
                "last_seen": entry["last_seen"],
                "limit_mins": lim_info["limit_mins"],
                "enabled": lim_info["enabled"],
                "enforcement_mode": lim_info["enforcement_mode"],
                "category": cat,
                "snoozed_until": st.get("snoozed_until"),
                "override_until": st.get("override_until"),
            }
        )

    result.sort(key=lambda r: r["seconds"], reverse=True)
    return result


def get_usage_range(start_date: str, end_date: str) -> list[dict[str, Any]]:
    """Return normalized per-app-per-day usage within [start_date, end_date]."""
    aliases = _get_aliases_map()
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT app_name, date, seconds
            FROM usage
            WHERE date >= ? AND date <= ?
            ORDER BY date, seconds DESC
            """,
            (start_date, end_date),
        ).fetchall()
        setting_rows = con.execute("SELECT app_id, display_name, category FROM app_settings").fetchall()
        limits = {r["app_id"]: dict(r) for r in con.execute("SELECT app_id, category FROM limits").fetchall()}
        rules = [dict(r) for r in con.execute(
            "SELECT pattern, category FROM category_rules ORDER BY LENGTH(pattern) DESC, id ASC"
        ).fetchall()]
    settings_by_id = {r["app_id"]: dict(r) for r in setting_rows}

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        app_id = normalize_app_id(row["app_name"])
        key = (app_id, row["date"])
        if key not in merged:
            st = settings_by_id.get(app_id) or {}
            disp = st.get("display_name") or display_app_name(row["app_name"], aliases)
            cat = _category_from_sources(app_id, st, limits.get(app_id) or {}, rules)
            merged[key] = {
                "app_id": app_id,
                "app_name": disp,
                "category": cat,
                "date": row["date"],
                "seconds": 0,
            }
        merged[key]["seconds"] += int(row["seconds"] or 0)

    out = []
    for entry in merged.values():
        entry["minutes"] = round(entry["seconds"] / 60.0, 1)
        out.append(entry)
    out.sort(key=lambda r: (r["date"], -r["seconds"]))
    return out


def get_weekly_usage(days: int = 7) -> list[dict[str, Any]]:
    end = date.today().isoformat()
    start = (date.today() - timedelta(days=days - 1)).isoformat()
    return get_usage_range(start, end)


def get_daily_totals(days: int = 7, start_date: str | None = None, end_date: str | None = None) -> list[dict[str, Any]]:
    if start_date is None or end_date is None:
        end_date = date.today().isoformat()
        start_date = (date.today() - timedelta(days=days - 1)).isoformat()
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT
                date,
                SUM(seconds)                AS total_seconds,
                ROUND(SUM(seconds)/60.0, 1) AS total_minutes
            FROM usage
            WHERE date >= ? AND date <= ?
            GROUP BY date
            ORDER BY date
            """,
            (start_date, end_date),
        ).fetchall()
    return [dict(r) for r in rows]


def get_hourly_usage(target_date: str | None = None) -> list[dict[str, Any]]:
    if target_date is None:
        target_date = date.today().isoformat()
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT hour, SUM(seconds) AS seconds
            FROM usage_hourly
            WHERE date = ?
            GROUP BY hour
            ORDER BY hour
            """,
            (target_date,),
        ).fetchall()
    by_hour = {int(r["hour"]): int(r["seconds"]) for r in rows}
    return [
        {
            "hour": h,
            "seconds": by_hour.get(h, 0),
            "minutes": round(by_hour.get(h, 0) / 60.0, 1),
        }
        for h in range(24)
    ]


def get_heatmap_usage(days: int = 7, *, start_date: str | None = None,
                      end_date: str | None = None) -> list[dict[str, Any]]:
    """Return real per-hour usage grid from usage_hourly (no synthetic approximation)."""
    end_day = date.fromisoformat(end_date) if end_date else date.today()
    start_day = date.fromisoformat(start_date) if start_date else end_day - timedelta(days=days - 1)
    start, end = start_day.isoformat(), end_day.isoformat()
    days = (end_day - start_day).days + 1
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT date, hour, SUM(seconds) AS seconds
            FROM usage_hourly
            WHERE date >= ? AND date <= ?
            GROUP BY date, hour
            ORDER BY date, hour
            """,
            (start, end),
        ).fetchall()

    lookup: dict[tuple[str, int], int] = {
        (r["date"], int(r["hour"])): int(r["seconds"] or 0) for r in rows
    }
    grid: list[dict[str, Any]] = []
    for offset in range(days):
        day_str = (start_day + timedelta(days=offset)).isoformat()
        for hour in range(24):
            secs = lookup.get((day_str, hour), 0)
            grid.append(
                {
                    "date": day_str,
                    "hour": hour,
                    "seconds": secs,
                    "minutes": round(secs / 60.0, 1),
                }
            )
    return grid


# ── Limits & Per-App Settings Helpers ─────────────────────────────────────────


def get_all_limits() -> list[dict[str, Any]]:
    aliases = _get_aliases_map()
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT l.app_id, l.app_name, l.limit_mins, l.enabled, l.enforcement_mode, l.close_opt_in,
                   l.category, l.updated_at,
                   s.display_name, s.category AS setting_category,
                   s.enforcement_mode AS setting_mode,
                   s.snooze_count, s.snooze_count_date, s.snoozed_until, s.override_until
            FROM limits l
            LEFT JOIN app_settings s ON s.app_id = l.app_id
            ORDER BY LOWER(l.app_name)
            """
        ).fetchall()
        rules = [dict(r) for r in con.execute(
            "SELECT pattern, category FROM category_rules ORDER BY LENGTH(pattern) DESC, id ASC"
        ).fetchall()]
    out = []
    for r in rows:
        app_id = r["app_id"] or normalize_app_id(r["app_name"])
        disp = r["display_name"] or display_app_name(r["app_name"], aliases)
        out.append(
            {
                "app_id": app_id,
                "app_name": disp,
                "limit_mins": int(r["limit_mins"]),
                "enabled": bool(r["enabled"]),
                "enforcement_mode": r["setting_mode"] or r["enforcement_mode"] or "notify",
                "close_opt_in": bool(r["close_opt_in"]),
                "category": _category_from_sources(app_id, {"category": r["setting_category"]}, dict(r), rules),
                "updated_at": r["updated_at"],
                "snooze_count": int(r["snooze_count"] or 0),
                "snooze_count_date": r["snooze_count_date"],
                "snoozed_until": r["snoozed_until"],
                "override_until": r["override_until"],
            }
        )
    return out


def get_limit_status(app_name: str, target_date: str | None = None) -> dict[str, Any]:
    """Case-insensitive normalized lookup for today's usage + limit + enforcement state."""
    day = target_date or date.today().isoformat()
    app_id = normalize_app_id(app_name)

    with get_connection() as con:
        lim_row = con.execute(
            """
            SELECT app_id, app_name, limit_mins, enabled, enforcement_mode, category
            FROM limits
            WHERE app_id = ? OR LOWER(REPLACE(app_name, '.exe', '')) = ?
            LIMIT 1
            """,
            (app_id, app_id),
        ).fetchone()
        usage_rows = con.execute(
            "SELECT app_name, seconds FROM usage WHERE date = ?",
            (day,),
        ).fetchall()
        st_row = con.execute(
            "SELECT * FROM app_settings WHERE app_id = ?",
            (app_id,),
        ).fetchone()

    used_seconds = sum(
        int(r["seconds"] or 0)
        for r in usage_rows
        if normalize_app_id(r["app_name"]) == app_id
    )
    st = dict(st_row) if st_row else {}
    lim = dict(lim_row) if lim_row else None
    eff = _effective_limit_row(lim, st if st else None, day)

    return {
        "app_id": app_id,
        "seconds": used_seconds,
        "limit_mins": eff["limit_mins"],
        "enabled": eff["enabled"],
        "enforcement_mode": eff["enforcement_mode"],
        "category": eff["category"] or resolve_category(app_name),
        "snoozed_until": st.get("snoozed_until"),
        "override_until": st.get("override_until"),
        "temp_limit_mins": st.get("temp_limit_mins") if st.get("temp_limit_date") == day else None,
        "snooze_count": int(st.get("snooze_count") or 0) if st.get("snooze_count_date") == day else 0,
    }


def upsert_limit(
    app_name: str,
    limit_mins: int,
    enabled: bool,
    enforcement_mode: str = "notify",
    category: str | None = None,
    close_opt_in: bool | None = None,
) -> None:
    """Insert or update a normalized limit row and matching app_settings."""
    now = _local_now_iso()
    app_id = normalize_app_id(app_name)
    cat = category or None
    with get_connection() as con:
        con.execute(
            """
            INSERT INTO limits (app_id, app_name, limit_mins, enabled, enforcement_mode, category, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                app_name         = excluded.app_name,
                limit_mins       = excluded.limit_mins,
                enabled          = excluded.enabled,
                enforcement_mode = excluded.enforcement_mode,
                category         = COALESCE(excluded.category, limits.category),
                updated_at       = excluded.updated_at
            """,
            (app_id, app_name.strip(), int(limit_mins), int(enabled), enforcement_mode, cat, now),
        )
        con.execute(
            """
            INSERT INTO app_settings (app_id, display_name, category, enforcement_mode, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                display_name     = COALESCE(app_settings.display_name, excluded.display_name),
                category         = COALESCE(excluded.category, app_settings.category),
                enforcement_mode = excluded.enforcement_mode,
                updated_at       = excluded.updated_at
            """,
            (app_id, app_name.strip(), cat, enforcement_mode, now),
        )
        if close_opt_in is not None:
            con.execute("UPDATE limits SET close_opt_in=? WHERE app_id=?", (int(close_opt_in), app_id))


def delete_limit(app_name: str) -> bool:
    app_id = normalize_app_id(app_name)
    with get_connection() as con:
        cur = con.execute("DELETE FROM limits WHERE app_id = ?", (app_id,))
        return cur.rowcount > 0


def snooze_app(app_name: str, minutes: int, daily_limit: int = 3) -> dict[str, Any]:
    """Grant a temporary snooze window subject to the daily snooze budget."""
    app_id = normalize_app_id(app_name)
    today_str = date.today().isoformat()
    now_utc = datetime.now(UTC)
    snoozed_until = (now_utc + timedelta(minutes=minutes)).isoformat(timespec="seconds").replace("+00:00", "Z")

    with get_connection() as con:
        row = con.execute(
            "SELECT snooze_count, snooze_count_date FROM app_settings WHERE app_id = ?",
            (app_id,),
        ).fetchone()
        current = int(row["snooze_count"] or 0) if (row and row["snooze_count_date"] == today_str) else 0
        if current >= daily_limit:
            return {"allowed": False, "snooze_count": current, "daily_limit": daily_limit}
        new_count = current + 1
        con.execute(
            """
            INSERT INTO app_settings (app_id, snooze_count_date, snooze_count, snoozed_until, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                snooze_count_date = excluded.snooze_count_date,
                snooze_count      = excluded.snooze_count,
                snoozed_until     = excluded.snoozed_until,
                updated_at        = excluded.updated_at
            """,
            (app_id, today_str, new_count, snoozed_until, _utc_now_iso()),
        )
    return {
        "allowed": True,
        "snoozed_until": snoozed_until,
        "snooze_count": new_count,
        "daily_limit": daily_limit,
    }


def set_app_override(app_name: str, minutes: int = 30) -> str:
    app_id = normalize_app_id(app_name)
    until = (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat(timespec="seconds").replace("+00:00", "Z")
    with get_connection() as con:
        con.execute(
            """
            INSERT INTO app_settings (app_id, override_until, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                override_until = excluded.override_until,
                updated_at     = excluded.updated_at
            """,
            (app_id, until, _utc_now_iso()),
        )
    return until


# ── Alerts Helpers ────────────────────────────────────────────────────────────


def get_today_alerts(target_date: str | None = None) -> list[dict[str, Any]]:
    day = target_date or date.today().isoformat()
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT app_id, app_name, level, title, body, fired_at, created_at_utc
            FROM alerts
            WHERE date = ?
            ORDER BY id DESC
            """,
            (day,),
        ).fetchall()
    return [dict(r) for r in rows]


def already_alerted(app_name: str, level: str, target_date: str | None = None) -> bool:
    day = target_date or date.today().isoformat()
    app_id = normalize_app_id(app_name)
    with get_connection() as con:
        row = con.execute(
            """
            SELECT 1 FROM alerts
            WHERE app_id = ? AND date = ? AND level = ?
            LIMIT 1
            """,
            (app_id, day, level),
        ).fetchone()
    return row is not None


def log_alert(
    app_name: str,
    level: str,
    title: str = "",
    body: str = "",
    target_date: str | None = None,
) -> bool:
    """
    Atomically insert an alert row if (app_id, date, level) has not fired yet.
    Returns True if newly inserted, False if it was already recorded.
    """
    day = target_date or date.today().isoformat()
    app_id = normalize_app_id(app_name)
    fired_at = _local_now_iso()
    created_utc = _utc_now_iso()
    with get_connection() as con:
        cur = con.execute(
            """
            INSERT OR IGNORE INTO alerts (app_id, app_name, date, level, title, body, fired_at, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (app_id, app_name, day, level, title, body, fired_at, created_utc),
        )
        return cur.rowcount > 0


# ── Goals, Focus Sessions & User Settings ─────────────────────────────────────


def get_goals() -> dict[str, int]:
    with get_connection() as con:
        rows = con.execute("SELECT key, value_mins FROM goals").fetchall()
    return {r["key"]: int(r["value_mins"]) for r in rows}


def set_goal(key: str, value_mins: int) -> None:
    with get_connection() as con:
        con.execute(
            """
            INSERT INTO goals (key, value_mins, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_mins = excluded.value_mins,
                updated_at = excluded.updated_at
            """,
            (key, int(value_mins), _utc_now_iso()),
        )


def start_focus_session(duration_mins: int, mode: str = "pomodoro", label: str = "") -> dict[str, Any]:
    refresh_focus_sessions()
    started_at = _utc_now_iso()
    with get_connection() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM focus_sessions WHERE ended_at IS NULL LIMIT 1").fetchone():
            raise ValueError("A focus session is already open")
        cur = con.execute(
            """
            INSERT INTO focus_sessions (mode, label, duration_mins, started_at, completed)
            VALUES (?, ?, ?, ?, 0)
            """,
            (mode, label.strip(), int(duration_mins), started_at),
        )
        session_id = int(cur.lastrowid)
    return {
        "id": session_id,
        "mode": mode,
        "label": label.strip(),
        "duration_mins": int(duration_mins),
        "started_at": started_at,
        "ended_at": None,
        "completed": False,
    }


def complete_focus_session(session_id: int, completed: bool = True, notes: str = "") -> bool:
    ended_at = _utc_now_iso()
    with get_connection() as con:
        cur = con.execute(
            """
            UPDATE focus_sessions
            SET ended_at = ?, completed = ?, notes = ?
            WHERE id = ? AND ended_at IS NULL
            """,
            (ended_at, int(completed), notes.strip()[:500], int(session_id)),
        )
        return cur.rowcount > 0


def get_focus_sessions(limit: int = 20) -> list[dict[str, Any]]:
    refresh_focus_sessions()
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT id, mode, label, duration_mins, started_at, ended_at, completed, notes
            FROM focus_sessions
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [
        {**dict(r), "completed": bool(r["completed"])}
        for r in rows
    ]


def get_today_focus_minutes() -> int:
    refresh_focus_sessions()
    today_local = date.today()
    with get_connection() as con:
        rows = con.execute(
            "SELECT duration_mins, started_at FROM focus_sessions WHERE completed = 1 "
            "AND mode IN ('pomodoro', 'deep_work', 'custom')",
        ).fetchall()
    total = 0
    for r in rows:
        raw = r["started_at"] or ""
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            if dt.astimezone().date() == today_local:
                total += int(r["duration_mins"] or 0)
        except ValueError:
            if raw.startswith(today_local.isoformat()):
                total += int(r["duration_mins"] or 0)
    return total


def set_user_setting(key: str, value: Any) -> None:
    with get_connection() as con:
        con.execute(
            """
            INSERT INTO settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value), _utc_now_iso()),
        )


def get_user_setting(key: str, default: Any = None) -> Any:
    try:
        with get_connection() as con:
            row = con.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return default
    if row is None:
        return default
    try:
        return json.loads(row["value_json"])
    except json.JSONDecodeError:
        return default


# ── Privacy, Retention, Backup & Integrity ────────────────────────────────────


def get_history_generation() -> int:
    """Return the deletion generation used to invalidate pending tracker writes."""
    return int(get_runtime_state("history_generation") or 0)


def _advance_history_generation(con: sqlite3.Connection) -> None:
    con.execute(
        """INSERT INTO runtime_state (key, value, updated_at) VALUES ('history_generation', '1', ?)
        ON CONFLICT(key) DO UPDATE SET value = CAST(COALESCE(value, '0') AS INTEGER) + 1,
        updated_at = excluded.updated_at""",
        (_utc_now_iso(),),
    )


def delete_usage_range(start_date: str, end_date: str) -> dict[str, int]:
    with get_connection() as con:
        _advance_history_generation(con)
        u = con.execute("DELETE FROM usage WHERE date >= ? AND date <= ?", (start_date, end_date)).rowcount
        h = con.execute("DELETE FROM usage_hourly WHERE date >= ? AND date <= ?", (start_date, end_date)).rowcount
        a = con.execute("DELETE FROM alerts WHERE date >= ? AND date <= ?", (start_date, end_date)).rowcount
        e = con.execute("DELETE FROM events WHERE date(created_at, 'localtime') BETWEEN ? AND ?",
                        (start_date, end_date)).rowcount
        f = con.execute("DELETE FROM focus_sessions WHERE date(started_at, 'localtime') BETWEEN ? AND ?",
                        (start_date, end_date)).rowcount
        q = con.execute("DELETE FROM quiz_attempts WHERE date(created_at, 'localtime') BETWEEN ? AND ?",
                        (start_date, end_date)).rowcount
        q += con.execute("DELETE FROM limit_quiz_attempts WHERE day BETWEEN ? AND ?",
                         (start_date, end_date)).rowcount
        con.execute("DELETE FROM quiz_seen WHERE day BETWEEN ? AND ? AND day != ?",
                    (start_date, end_date, date.today().isoformat()))
        con.execute("DELETE FROM quiz_reports WHERE day BETWEEN ? AND ?", (start_date, end_date))
        con.execute("DELETE FROM quiz_grants WHERE day BETWEEN ? AND ? AND day != ?",
                    (start_date, end_date, date.today().isoformat()))
    return {
        "usage_deleted": u,
        "hourly_deleted": h,
        "alerts_deleted": a,
        "events_deleted": e,
        "focus_deleted": f,
        "quiz_deleted": q,
    }


def delete_all_history() -> dict[str, int]:
    with get_connection() as con:
        _advance_history_generation(con)
        u = con.execute("DELETE FROM usage").rowcount
        h = con.execute("DELETE FROM usage_hourly").rowcount
        a = con.execute("DELETE FROM alerts").rowcount
        e = con.execute("DELETE FROM events").rowcount
        f = con.execute("DELETE FROM focus_sessions").rowcount
        q = con.execute("DELETE FROM quiz_attempts").rowcount
        q += con.execute("DELETE FROM limit_quiz_attempts").rowcount
        today = date.today().isoformat()
        con.execute("DELETE FROM quiz_seen")
        con.execute("DELETE FROM quiz_reports")
        con.execute("DELETE FROM quiz_grants WHERE day != ?", (today,))
    # Reclaim freed SQLite pages so erased records do not linger in free lists on disk.
    if _shared_connection.get() is None:
        vac_con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        try:
            vac_con.execute("VACUUM")
        finally:
            vac_con.close()
    return {
        "usage_deleted": u,
        "hourly_deleted": h,
        "alerts_deleted": a,
        "events_deleted": e,
        "focus_deleted": f,
        "quiz_deleted": q,
    }


def prune_old_data(retention_days: int) -> dict[str, int]:
    if retention_days <= 0:
        return {
            "usage_deleted": 0,
            "hourly_deleted": 0,
            "alerts_deleted": 0,
            "events_deleted": 0,
            "focus_deleted": 0,
            "quiz_deleted": 0,
        }
    cutoff = (date.today() - timedelta(days=retention_days - 1)).isoformat()
    with get_connection() as con:
        u = con.execute("DELETE FROM usage WHERE date < ?", (cutoff,)).rowcount
        h = con.execute("DELETE FROM usage_hourly WHERE date < ?", (cutoff,)).rowcount
        a = con.execute("DELETE FROM alerts WHERE date < ?", (cutoff,)).rowcount
        e = con.execute("DELETE FROM events WHERE date(created_at, 'localtime') < ?", (cutoff,)).rowcount
        f = con.execute("DELETE FROM focus_sessions WHERE date(started_at, 'localtime') < ?", (cutoff,)).rowcount
        q = con.execute("DELETE FROM quiz_attempts WHERE date(created_at, 'localtime') < ?", (cutoff,)).rowcount
        q += con.execute("DELETE FROM limit_quiz_attempts WHERE day < ?", (cutoff,)).rowcount
        for table in ("quiz_seen", "quiz_reports", "quiz_grants"):
            con.execute(f"DELETE FROM {table} WHERE day < ?", (cutoff,))
    return {
        "usage_deleted": u,
        "hourly_deleted": h,
        "alerts_deleted": a,
        "events_deleted": e,
        "focus_deleted": f,
        "quiz_deleted": q,
    }


def export_all_user_data() -> dict[str, Any]:
    """Return a full structured portability export of user-owned records (GDPR Art. 15 & 20)."""
    with get_connection() as con:
        tables = (
            "usage",
            "usage_hourly",
            "limits",
            "alerts",
            "focus_sessions",
            "goals",
            "settings",
            "app_settings",
            "schedules",
            "category_limits",
            "category_rules",
        )
        data: dict[str, Any] = {}
        for table in tables:
            rows = con.execute(f"SELECT * FROM {table}").fetchall()
            data[table] = [dict(r) for r in rows]

        quiz_rows = con.execute(
            """SELECT id, app_id, app_name, mode, topic, difficulty, requested_extra_mins,
                      questions_json, answers_json, score, total_questions, pass_threshold,
                      passed, grant_used, grant_expires_at, created_at, submitted_at
               FROM quiz_attempts ORDER BY id ASC"""
        ).fetchall()
        data["quiz_attempts"] = [dict(r) for r in quiz_rows]
        attempts = [dict(r) for r in con.execute("SELECT * FROM limit_quiz_attempts ORDER BY id")]
        for attempt in attempts:
            if not attempt["submitted"]:
                questions = json.loads(attempt["questions_json"])
                attempt["questions_json"] = json.dumps(
                    [{"question": q["question"], "options": q["options"]} for q in questions])
        data["limit_quiz_attempts"] = attempts
        for table in ("quiz_grants", "quiz_seen", "quiz_reports", "quiz_interests"):
            data[table] = [dict(r) for r in con.execute(f"SELECT * FROM {table}")]

    return {
        "export_version": 1,
        "schema_version": LATEST_SCHEMA_VERSION,
        "exported_at": _utc_now_iso(),
        "data": data,
    }


def backup_database(dest_path: Path) -> Path:
    """Publish a verified SQLite backup atomically after the online copy succeeds."""
    dest_path = dest_path.resolve()
    if dest_path == DB_PATH.resolve():
        raise ValueError("Backup destination must differ from the live database")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".backup-", suffix=".tmp", dir=dest_path.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with get_connection() as src:
            dst = sqlite3.connect(temporary)
            try:
                src.backup(dst)
            finally:
                dst.close()
        validate_backup(temporary)
        temporary.replace(dest_path)
    finally:
        temporary.unlink(missing_ok=True)
    return dest_path


def validate_backup(path: Path) -> dict[str, int]:
    """Check a backup read-only before it is offered for recovery."""
    path = path.resolve()
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup failed its integrity check")
        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        required = {"usage", "usage_hourly", "alerts", "events", "focus_sessions", "app_settings", "runtime_state"}
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if version not in (5, 6, 7, 8, LATEST_SCHEMA_VERSION) or not required.issubset(tables):
            raise ValueError("Backup has an unsupported or incomplete schema")
        return {"schema_version": version}
    finally:
        con.close()


def _today_limit_state() -> dict[str, list[dict]]:
    """Capture live daily enforcement state before an offline restore."""
    with get_connection() as con:
        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        if version < 6:
            return {}
        day = date.today().isoformat()
        state = {table: [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE day=?", (day,))]
                 for table in ("limit_daily", "limit_locks", "limit_waits", "limit_grants")}
        state["limit_audit"] = [dict(r) for r in con.execute(
            "SELECT created_at,action,scope,target FROM limit_audit WHERE date(created_at,'localtime')=?", (day,))]
        state["limit_extensions"] = ([dict(r) for r in con.execute(
            "SELECT * FROM limit_extensions WHERE day=?", (day,))] if version >= 8 else [])
        state["quiz_grants"] = ([dict(r) for r in con.execute(
            "SELECT * FROM quiz_grants WHERE day=?", (day,))] if version >= 9 else [])
        return state


def _merge_today_limit_state(state: dict[str, list[dict]]) -> None:
    """Keep the stronger live decisions and higher daily totals after restore."""
    if not state:
        return
    day = date.today().isoformat()
    rank = {"notify": 0, "wait": 1, "block": 2}
    with policy_transaction() as con:
        for r in state["limit_daily"]:
            con.execute("INSERT INTO limit_daily(day,app_id,category,seconds) VALUES(?,?,?,?) "
                        "ON CONFLICT(day,app_id) DO UPDATE SET seconds=max(seconds,excluded.seconds), "
                        "category=excluded.category", (day, r["app_id"], r["category"], r["seconds"]))
        for r in state["limit_locks"]:
            old = con.execute("SELECT * FROM limit_locks WHERE day=? AND scope=? AND target=?",
                              (day, r["scope"], r["target"])).fetchone()
            mode = r["level"] if not old or rank[r["level"]] >= rank[old["level"]] else old["level"]
            minutes = min(r["minutes"], old["minutes"]) if old else r["minutes"]
            con.execute("INSERT OR REPLACE INTO limit_locks(day,scope,target,minutes,level,close_opt_in) "
                        "VALUES(?,?,?,?,?,?)", (day, r["scope"], r["target"], minutes, mode, r["close_opt_in"]))
        for r in state["limit_extensions"]:
            con.execute("INSERT INTO limit_extensions(day,scope,target,allowed_seconds) VALUES(?,?,?,?) "
                        "ON CONFLICT(day,scope,target) DO UPDATE SET "
                        "allowed_seconds=max(allowed_seconds,excluded.allowed_seconds)",
                        (day, r["scope"], r["target"], r["allowed_seconds"]))
        for r in state.get("quiz_grants", []):
            con.execute("INSERT OR IGNORE INTO quiz_grants VALUES(?,?,?,?,?)",
                        (r["grant_id"], day, r["scope"], r["target"], r["minutes"]))
        # The live session is authoritative for active grants and countdowns.
        for table in ("limit_waits", "limit_grants"):
            con.execute(f"DELETE FROM {table} WHERE day=?", (day,))
            for r in state[table]:
                columns = list(r)
                con.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                            tuple(r[c] for c in columns))
        con.execute("DELETE FROM limit_audit WHERE date(created_at,'localtime')=?", (day,))
        con.executemany("INSERT INTO limit_audit(created_at,action,scope,target) VALUES(?,?,?,?)",
                        [(r["created_at"], r["action"], r["scope"], r["target"]) for r in state["limit_audit"]])


def restore_database(source: Path, backup_dir: Path, *, rollback_to_v5: bool = False) -> Path | None:
    """Restore offline, preserving today's limits unless explicitly rolling back to v5."""
    source = source.resolve()
    if source == DB_PATH.resolve():
        raise ValueError("Source must differ from the live database")
    source_version = validate_backup(source)["schema_version"]
    if rollback_to_v5 and source_version != 5:
        raise ValueError("Rollback requires a schema v5 backup")
    live_state = _today_limit_state() if DB_PATH.exists() and not rollback_to_v5 else {}
    with tempfile.TemporaryDirectory(prefix="wellbeing-restore-") as staging_dir:
        staged = Path(staging_dir) / "staged.db"
        src = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(staged)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        validate_backup(staged)
        safety = None
        if DB_PATH.exists():
            from uuid import uuid4

            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            safety = backup_database(backup_dir / f"wellbeing-backup-{stamp}-{uuid4().hex}.db")
        src = sqlite3.connect(staged.as_uri() + "?mode=ro", uri=True)
        try:
            with get_connection() as dst:
                src.backup(dst)
        finally:
            src.close()
        if not rollback_to_v5:
            init_db()
            _merge_today_limit_state(live_state)
            # A restored pending quiz must never be reusable for another grant.
            with get_connection() as con:
                con.execute("DELETE FROM limit_quiz_attempts WHERE submitted=0")
    return safety


def check_integrity(*, quick: bool = False) -> dict[str, Any]:
    try:
        with get_connection() as con:
            row = con.execute("PRAGMA quick_check(1)" if quick else "PRAGMA integrity_check").fetchone()
        status = row[0] if row else "unknown"
    except sqlite3.Error:
        status = "unavailable"
    return {"ok": status == "ok", "result": status}


def get_database_size() -> int:
    """Report the live database and SQLite sidecars, excluding separate backups."""
    total = 0
    for path in (DB_PATH, Path(str(DB_PATH) + "-wal"), Path(str(DB_PATH) + "-shm")):
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


# ── Schedules, Category Limits, Category Rules & App Drill-Down ───────────────


def get_schedules() -> list[dict[str, Any]]:
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT id, name, schedule_type, days_of_week, start_time, end_time,
                   app_id, limit_mins, enabled, created_at, level
            FROM schedules
            ORDER BY id ASC
            """
        ).fetchall()
    return [
        {**dict(r), "enabled": bool(r["enabled"])}
        for r in rows
    ]


def create_schedule(
    name: str,
    schedule_type: str,
    days_of_week: str,
    start_time: str,
    end_time: str,
    app_name: str | None = None,
    limit_mins: int | None = None,
    enabled: bool = True,
    level: str = "notify",
) -> dict[str, Any]:
    app_id = normalize_app_id(app_name) if app_name else None
    now = _utc_now_iso()
    with get_connection() as con:
        cur = con.execute(
            """
            INSERT INTO schedules
                (name, schedule_type, days_of_week, start_time, end_time, app_id, limit_mins, enabled, created_at, level)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (name.strip(), schedule_type, days_of_week, start_time, end_time, app_id, limit_mins, int(enabled), now, level),
        )
        sid = int(cur.lastrowid)
    return {
        "id": sid,
        "name": name.strip(),
        "schedule_type": schedule_type,
        "days_of_week": days_of_week,
        "start_time": start_time,
        "end_time": end_time,
        "app_id": app_id,
        "limit_mins": limit_mins,
        "enabled": enabled,
        "level": level,
        "created_at": now,
    }


def toggle_schedule(schedule_id: int, enabled: bool) -> bool:
    with get_connection() as con:
        cur = con.execute(
            "UPDATE schedules SET enabled = ? WHERE id = ?",
            (int(enabled), int(schedule_id)),
        )
        return cur.rowcount > 0


def update_schedule(
    schedule_id: int,
    *,
    enabled: bool | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    days_of_week: str | None = None,
) -> dict[str, Any] | None:
    with get_connection() as con:
        row = con.execute("SELECT * FROM schedules WHERE id = ?", (int(schedule_id),)).fetchone()
        if row is None:
            return None
        next_enabled = int(bool(enabled)) if enabled is not None else int(row["enabled"])
        next_start = start_time if start_time is not None else row["start_time"]
        next_end = end_time if end_time is not None else row["end_time"]
        next_days = days_of_week if days_of_week is not None else row["days_of_week"]
        con.execute(
            "UPDATE schedules SET enabled = ?, start_time = ?, end_time = ?, days_of_week = ? WHERE id = ?",
            (next_enabled, next_start, next_end, next_days, int(schedule_id)),
        )
        updated = con.execute("SELECT * FROM schedules WHERE id = ?", (int(schedule_id),)).fetchone()
    return {**dict(updated), "enabled": bool(updated["enabled"])} if updated else None


def delete_schedule(schedule_id: int) -> bool:
    with get_connection() as con:
        cur = con.execute("DELETE FROM schedules WHERE id = ?", (int(schedule_id),))
        return cur.rowcount > 0


def get_category_limits() -> list[dict[str, Any]]:
    with get_connection() as con:
        rows = con.execute(
            "SELECT category, limit_mins, enabled, updated_at, level FROM category_limits ORDER BY LOWER(category)"
        ).fetchall()
    return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]


def upsert_category_limit(category: str, limit_mins: int, enabled: bool = True, level: str = "notify") -> None:
    now = _utc_now_iso()
    with get_connection() as con:
        existing = con.execute("SELECT category FROM category_limits WHERE LOWER(category) = LOWER(?)",
                               (category.strip(),)).fetchone()
        if existing:
            category = existing["category"]
        con.execute(
            """
            INSERT INTO category_limits (category, limit_mins, enabled, updated_at, level)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(category) DO UPDATE SET
                limit_mins = excluded.limit_mins,
                enabled    = excluded.enabled,
                updated_at = excluded.updated_at,
                level = excluded.level
            """,
            (category.strip(), int(limit_mins), int(enabled), now, level),
        )


def delete_category_limit(category: str) -> bool:
    with get_connection() as con:
        cur = con.execute("DELETE FROM category_limits WHERE LOWER(category) = LOWER(?)", (category.strip(),))
        return cur.rowcount > 0


def get_category_rules() -> list[dict[str, Any]]:
    with get_connection() as con:
        rows = con.execute(
            "SELECT id, pattern, category, is_focus, created_at FROM category_rules ORDER BY pattern"
        ).fetchall()
    return [{**dict(r), "is_focus": bool(r["is_focus"])} for r in rows]


def upsert_category_rule(pattern: str, category: str, is_focus: bool = False) -> None:
    norm = normalize_app_id(pattern)
    now = _utc_now_iso()
    with get_connection() as con:
        con.execute(
            """
            INSERT INTO category_rules (pattern, category, is_focus, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(pattern) DO UPDATE SET
                category = excluded.category,
                is_focus = excluded.is_focus
            """,
            (norm, category.strip(), int(is_focus), now),
        )


def delete_category_rule(rule_id: int) -> bool:
    with get_connection() as con:
        cur = con.execute("DELETE FROM category_rules WHERE id = ?", (int(rule_id),))
        return cur.rowcount > 0


def update_app_metadata(
    app_name: str,
    *,
    display_name: str | None = None,
    category: str | None = None,
    enforcement_mode: str | None = None,
) -> dict[str, Any]:
    """Update user-defined alias, category, or enforcement mode for an app."""
    app_id = normalize_app_id(app_name)
    now = _utc_now_iso()
    with get_connection() as con:
        existing = con.execute("SELECT * FROM app_settings WHERE app_id = ?", (app_id,)).fetchone()
        cur_disp = existing["display_name"] if existing else display_app_name(app_name, _get_aliases_map())
        cur_cat = existing["category"] if existing else None
        cur_mode = existing["enforcement_mode"] if existing else "notify"

        new_disp = display_name.strip() if display_name is not None and display_name.strip() else cur_disp
        new_cat = category.strip() if category is not None and category.strip() else cur_cat
        new_mode = enforcement_mode.strip() if enforcement_mode else cur_mode

        con.execute(
            """
            INSERT INTO app_settings (app_id, display_name, category, enforcement_mode, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                display_name     = excluded.display_name,
                category         = excluded.category,
                enforcement_mode = excluded.enforcement_mode,
                updated_at       = excluded.updated_at
            """,
            (app_id, new_disp, new_cat, new_mode, now),
        )
        con.execute(
            "UPDATE limits SET category = ?, enforcement_mode = ? WHERE app_id = ?",
            (new_cat, new_mode, app_id),
        )
    return {"app_id": app_id, "display_name": new_disp, "category": new_cat, "enforcement_mode": new_mode}


def get_app_detail(app_name: str, days: int = 14) -> dict[str, Any]:
    """Return drill-down history, hourly pattern, limit status, and alerts for one app."""
    app_id = normalize_app_id(app_name)
    today = date.today()
    start = (today - timedelta(days=days - 1)).isoformat()
    aliases = _get_aliases_map()

    with get_connection() as con:
        u_rows = con.execute(
            "SELECT app_name, date, seconds FROM usage WHERE date >= ? ORDER BY date",
            (start,),
        ).fetchall()
        h_rows = con.execute(
            "SELECT app_name, hour, seconds FROM usage_hourly WHERE date >= ?",
            (start,),
        ).fetchall()
        a_rows = con.execute(
            "SELECT app_id, app_name, date, level, title, fired_at FROM alerts WHERE app_id = ? ORDER BY id DESC LIMIT 15",
            (app_id,),
        ).fetchall()
        st_row = con.execute("SELECT * FROM app_settings WHERE app_id = ?", (app_id,)).fetchone()

    daily_map: dict[str, int] = {}
    display = aliases.get(app_id) or display_app_name(app_name, aliases)
    for r in u_rows:
        if normalize_app_id(r["app_name"]) == app_id:
            daily_map[r["date"]] = daily_map.get(r["date"], 0) + int(r["seconds"] or 0)
            if not st_row:
                display = display_app_name(r["app_name"], aliases)

    hour_map: dict[int, int] = {h: 0 for h in range(24)}
    for r in h_rows:
        if normalize_app_id(r["app_name"]) == app_id:
            hour_map[int(r["hour"])] += int(r["seconds"] or 0)

    if st_row and st_row["display_name"]:
        display = st_row["display_name"]
    lim = get_limit_status(app_name)

    daily = [
        {"date": d, "seconds": s, "minutes": round(s / 60.0, 1)}
        for d, s in sorted(daily_map.items())
    ]
    hourly = [
        {"hour": h, "seconds": s, "minutes": round(s / 60.0, 1)}
        for h, s in sorted(hour_map.items())
    ]
    peak_hour = max(hourly, key=lambda x: x["seconds"])["hour"] if any(x["seconds"] > 0 for x in hourly) else None

    return {
        "app_id": app_id,
        "app_name": display,
        "category": lim["category"],
        "enforcement_mode": lim["enforcement_mode"],
        "limit_mins": lim["limit_mins"],
        "enabled": lim["enabled"],
        "today_seconds": lim["seconds"],
        "peak_hour": peak_hour,
        "total_seconds": sum(daily_map.values()),
        "daily": daily,
        "hourly": hourly,
        "alerts": [dict(a) for a in a_rows],
    }


def _focus_datetime(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _focus_deadline(row: sqlite3.Row) -> datetime:
    return _focus_datetime(row["started_at"]) + timedelta(
        seconds=int(row["duration_mins"]) * 60 + int(row["paused_seconds"] or 0)
    )


def refresh_focus_sessions() -> None:
    """Complete elapsed sessions even if the dashboard was closed."""
    now = datetime.now(UTC)
    with get_connection() as con:
        con.execute("BEGIN IMMEDIATE")
        rows = con.execute("SELECT * FROM focus_sessions WHERE ended_at IS NULL AND paused_at IS NULL").fetchall()
        for row in rows:
            deadline = _focus_deadline(row)
            if deadline <= now:
                ended = deadline.isoformat(timespec="seconds").replace("+00:00", "Z")
                con.execute("UPDATE focus_sessions SET ended_at = ?, completed = 1 WHERE id = ?", (ended, row["id"]))


def set_focus_paused(session_id: int, paused: bool) -> dict[str, Any] | None:
    refresh_focus_sessions()
    now = datetime.now(UTC).replace(microsecond=0)
    with get_connection() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM focus_sessions WHERE id = ? AND ended_at IS NULL", (session_id,)).fetchone()
        if row is None:
            return None
        if paused and not row["paused_at"]:
            con.execute("UPDATE focus_sessions SET paused_at = ? WHERE id = ?", (now.isoformat(), session_id))
        elif not paused and row["paused_at"]:
            seconds = max(0, int((now - _focus_datetime(row["paused_at"])).total_seconds()))
            con.execute("UPDATE focus_sessions SET paused_at = NULL, paused_seconds = paused_seconds + ? WHERE id = ?", (seconds, session_id))
    return get_active_focus_session()


def get_active_focus_session() -> dict[str, Any] | None:
    """Return the current session and its server-calculated remaining time."""
    refresh_focus_sessions()
    with get_connection() as con:
        row = con.execute(
            """
            SELECT id, mode, label, duration_mins, started_at, ended_at, completed, notes, paused_at, paused_seconds
            FROM focus_sessions
            WHERE ended_at IS NULL AND completed = 0
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    if row is None:
        return None
    reference = _focus_datetime(row["paused_at"]) if row["paused_at"] else datetime.now(UTC)
    remaining = max(0, int((_focus_deadline(row) - reference).total_seconds() + 0.999))
    return {**dict(row), "completed": bool(row["completed"]), "remaining_seconds": remaining}


def get_recent_events(limit: int = 20) -> list[dict[str, Any]]:
    with get_connection() as con:
        rows = con.execute(
            """
            SELECT id, event_type, app_name, level, title, body, created_at
            FROM events
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


def resolve_category(app_name: str) -> str:
    """Resolve category checking user app_settings, custom category_rules, then smart defaults."""
    app_id = normalize_app_id(app_name)
    with get_connection() as con:
        st = con.execute("SELECT category FROM app_settings WHERE app_id = ?", (app_id,)).fetchone()
        lim = con.execute("SELECT category FROM limits WHERE app_id = ?", (app_id,)).fetchone()
        rules = [dict(r) for r in con.execute(
            "SELECT pattern, category FROM category_rules ORDER BY LENGTH(pattern) DESC, id ASC"
        ).fetchall()]
    return _category_from_sources(app_id, dict(st) if st else {}, dict(lim) if lim else {}, rules)


# ── Quiz Gate Helpers (Current Affairs Online / BODMAS Offline) ───────────────


def is_app_limit_reached(app_name: str, target_date: str | None = None) -> dict[str, Any]:
    """Check whether an app's effective daily limit is active and reached today."""
    status = get_limit_status(app_name, target_date=target_date)
    limit_mins = status.get("limit_mins")
    enabled = bool(status.get("enabled"))
    used_seconds = int(status.get("seconds") or 0)
    reached = bool(enabled and limit_mins and int(limit_mins) > 0 and used_seconds >= int(limit_mins) * 60)
    return {
        "reached": reached,
        "app_id": status["app_id"],
        "enabled": enabled,
        "limit_mins": int(limit_mins) if limit_mins is not None else None,
        "temp_limit_mins": status.get("temp_limit_mins"),
        "used_seconds": used_seconds,
    }


def create_quiz_attempt(
    app_name: str,
    *,
    mode: str,
    topic: str,
    difficulty: str,
    requested_extra_mins: int,
    questions: list[dict[str, Any]],
    pass_threshold: int,
) -> dict[str, Any]:
    """Store a full quiz attempt server-side and return public questions without answers."""
    app_id = normalize_app_id(app_name)
    created_at = _utc_now_iso()
    with get_connection() as con:
        cur = con.execute(
            """
            INSERT INTO quiz_attempts
                (app_id, app_name, mode, topic, difficulty, requested_extra_mins,
                 questions_json, total_questions, pass_threshold, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                app_id,
                app_name.strip(),
                mode,
                topic,
                difficulty,
                int(requested_extra_mins),
                json.dumps(questions),
                len(questions),
                int(pass_threshold),
                created_at,
            ),
        )
        attempt_id = int(cur.lastrowid)

    public_questions = [
        {
            "index": i,
            "question": q["question"],
            "options": q["options"],
            **({"source_hint": q["source_hint"]} if q.get("source_hint") else {}),
            **({"kind": q["kind"]} if q.get("kind") else {}),
        }
        for i, q in enumerate(questions)
    ]
    return {
        "attempt_id": attempt_id,
        "app_id": app_id,
        "app_name": app_name.strip(),
        "mode": mode,
        "topic": topic,
        "difficulty": difficulty,
        "requested_extra_mins": int(requested_extra_mins),
        "total_questions": len(questions),
        "pass_threshold": int(pass_threshold),
        "created_at": created_at,
        "questions": public_questions,
    }


def get_quiz_attempt(attempt_id: int) -> dict[str, Any] | None:
    with get_connection() as con:
        row = con.execute("SELECT * FROM quiz_attempts WHERE id = ?", (int(attempt_id),)).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["questions"] = json.loads(item["questions_json"])
    item["answers"] = json.loads(item["answers_json"]) if item["answers_json"] else None
    item["passed"] = bool(item["passed"])
    item["grant_used"] = bool(item["grant_used"])
    return item


def finalize_quiz_attempt(
    attempt_id: int,
    *,
    answers: list[int],
    score: int,
    passed: bool,
    grant_token: str | None,
    grant_expires_at: str | None,
) -> bool:
    """Persist quiz grading atomically; prevents re-submitting an already graded attempt."""
    now = _utc_now_iso()
    with get_connection() as con:
        cur = con.execute(
            """
            UPDATE quiz_attempts
            SET answers_json = ?,
                score = ?,
                passed = ?,
                grant_token = ?,
                grant_expires_at = ?,
                submitted_at = ?
            WHERE id = ? AND submitted_at IS NULL
            """,
            (json.dumps(answers), int(score), int(passed), grant_token, grant_expires_at, now, int(attempt_id)),
        )
        return cur.rowcount > 0


def consume_quiz_grant(app_name: str, grant_token: str | None) -> bool:
    """Atomically verify and consume a single-use grant token for the target app."""
    if not grant_token or not isinstance(grant_token, str):
        return False
    app_id = normalize_app_id(app_name)
    now_iso = _utc_now_iso()
    with get_connection() as con:
        cur = con.execute(
            """
            UPDATE quiz_attempts
            SET grant_used = 1
            WHERE grant_token = ?
              AND app_id = ?
              AND passed = 1
              AND grant_used = 0
              AND grant_expires_at > ?
            """,
            (grant_token.strip(), app_id, now_iso),
        )
        return cur.rowcount > 0


def extend_today_temp_limit(app_name: str, extra_mins: int, target_date: str | None = None) -> int:
    """
    Add extra_mins to today's effective temporary limit (never mutates permanent daily cap).
    Bases extension on max(used_mins_ceil, current_effective_limit) so the user always gets
    the full extra_mins starting from now.
    """
    day = target_date or date.today().isoformat()
    app_id = normalize_app_id(app_name)
    status = get_limit_status(app_name, target_date=day)
    used_mins = int((int(status["seconds"]) + 59) // 60)
    cur_limit = int(status["limit_mins"] or 0)
    new_limit = min(1440, max(used_mins, cur_limit) + max(1, int(extra_mins)))

    with get_connection() as con:
        con.execute(
            """
            INSERT INTO app_settings (app_id, temp_limit_mins, temp_limit_date, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(app_id) DO UPDATE SET
                temp_limit_mins = excluded.temp_limit_mins,
                temp_limit_date = excluded.temp_limit_date,
                updated_at      = excluded.updated_at
            """,
            (app_id, new_limit, day, _utc_now_iso()),
        )
    return new_limit


def get_quiz_stats(limit: int = 15) -> dict[str, Any]:
    with get_connection() as con:
        summary = con.execute(
            """
            SELECT
                COUNT(*) AS total_attempts,
                SUM(CASE WHEN submitted_at IS NOT NULL THEN 1 ELSE 0 END) AS completed_attempts,
                SUM(CASE WHEN passed = 1 THEN 1 ELSE 0 END) AS passed_attempts,
                AVG(CASE WHEN score IS NOT NULL THEN score ELSE NULL END) AS avg_score
            FROM quiz_attempts
            """
        ).fetchone()
        rows = con.execute(
            """
            SELECT id, app_id, app_name, mode, topic, difficulty,
                   requested_extra_mins, score, total_questions,
                   pass_threshold, passed, created_at, submitted_at
            FROM quiz_attempts
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

    completed = int(summary["completed_attempts"] or 0)
    passed = int(summary["passed_attempts"] or 0)
    avg = round(float(summary["avg_score"]), 1) if summary["avg_score"] is not None else None
    return {
        "total_attempts": int(summary["total_attempts"] or 0),
        "completed_attempts": completed,
        "passed_attempts": passed,
        "pass_rate_pct": round((passed / completed) * 100.0, 1) if completed > 0 else 0.0,
        "avg_score": avg,
        "recent": [{**dict(r), "passed": bool(r["passed"])} for r in rows],
    }
