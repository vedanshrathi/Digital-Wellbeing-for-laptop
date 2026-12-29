"""Daily limit decisions shared by the API, tracker and overlay."""

from __future__ import annotations

import secrets
import time
from datetime import date, datetime, timedelta

import db
from config import normalize_app_id
from services import is_schedule_active

LEVELS = {"notify": 0, "wait": 1, "block": 2}
LEGACY = {"gentle_reminder": "notify", "snooze": "wait", "focus_restriction": "notify",
          "graceful_close": "block"}
WAIT_SECONDS = 10
EMERGENCY_SECONDS = 60
GRANT_SECONDS = 15 * 60


def level(mode: str) -> str:
    return mode if mode in LEVELS else LEGACY.get(mode, "notify")


def _day(now: datetime | None = None) -> str:
    return (now or datetime.now()).astimezone().date().isoformat()


def _audit(con, action: str, scope: str, target: str) -> None:
    con.execute("INSERT INTO limit_audit(created_at,action,scope,target) VALUES(?,?,?,?)",
                (db._utc_now_iso(), action, scope, target))


def emergency_uses_today() -> int:
    """Count completed emergency exits across all limits for the local day."""
    with db.get_connection() as con:
        return int(con.execute("SELECT COUNT(*) FROM limit_audit WHERE action='emergency_granted' "
                               "AND date(created_at,'localtime')=?", (date.today().isoformat(),)).fetchone()[0])


def record_seconds(app: str, seconds: int, ending_at: datetime) -> None:
    """Record daily limit totals independently of optional history collection."""
    if seconds <= 0:
        return
    app_id = normalize_app_id(app)
    cursor = ending_at.replace(microsecond=0) - timedelta(seconds=seconds)
    end = ending_at.replace(microsecond=0)
    with db.policy_transaction() as con:
        _import_missing_usage(con, end.date().isoformat())
        category = db._limit_category(con, app_id).casefold()
        while cursor < end:
            boundary = datetime.combine(cursor.date() + timedelta(days=1), datetime.min.time())
            stop = min(end, boundary)
            con.execute(
                "INSERT INTO limit_daily(day,app_id,category,seconds) VALUES(?,?,?,?) "
                "ON CONFLICT(day,app_id) DO UPDATE SET seconds=seconds+excluded.seconds",
                (cursor.date().isoformat(), app_id, category, int((stop - cursor).total_seconds())),
            )
            cursor = stop


def _import_missing_usage(con, day: str) -> None:
    # Also covers existing databases and usage imported by older versions.
    rows = con.execute("SELECT app_name, SUM(seconds) AS seconds FROM usage WHERE date=? GROUP BY app_name",
                       (day,)).fetchall()
    totals: dict[str, int] = {}
    for row in rows:
        app = normalize_app_id(row["app_name"])
        totals[app] = totals.get(app, 0) + int(row["seconds"] or 0)
    for app, seconds in totals.items():
        con.execute("INSERT OR IGNORE INTO limit_daily(day,app_id,category,seconds) VALUES(?,?,?,?)",
                    (day, app, db._limit_category(con, app).casefold(), seconds))


def refresh(now: datetime | None = None) -> list[dict]:
    """Latch reached limits until midnight and preserve any stronger decision."""
    local = now or datetime.now()
    day = _day(local)
    with db.policy_transaction() as con:
        for table in ("limit_daily", "limit_locks", "limit_waits", "limit_grants", "limit_emergencies",
                      "limit_extensions"):
            con.execute(f"DELETE FROM {table} WHERE day<>?", (day,))
        _import_missing_usage(con, day)
        daily = con.execute("SELECT * FROM limit_daily WHERE day=?", (day,)).fetchall()
        seconds = {r["app_id"]: r["seconds"] for r in daily}
        categories: dict[str, int] = {}
        for row in daily:
            categories[row["category"]] = categories.get(row["category"], 0) + row["seconds"]
        candidates = []
        schedules = [s for s in db.get_schedules()
                     if s["schedule_type"] in {"weekday_limit", "weekend_limit"}
                     and s["app_id"] and (s["limit_mins"] or 0) > 0 and is_schedule_active(s, local)]
        scheduled_apps = {s["app_id"] for s in schedules}
        for item in db.get_all_limits():
            if item["enabled"] and item["limit_mins"] > 0 and item["app_id"] not in scheduled_apps:
                candidates.append(("app", item["app_id"], item["limit_mins"],
                                   item["enforcement_mode"], item["close_opt_in"], seconds.get(item["app_id"], 0)))
        for schedule in schedules:
            app = schedule["app_id"]
            candidates.append(("app", app, schedule["limit_mins"], schedule["level"],
                               False, seconds.get(app, 0)))
        for item in db.get_category_limits():
            key = item["category"].casefold()
            if item["enabled"] and item["limit_mins"] > 0:
                candidates.append(("category", key, item["limit_mins"], item["level"], False, categories.get(key, 0)))
        for scope, target, minutes, mode, close, used in candidates:
            mode = level(mode)
            if used < minutes * 60:
                continue
            old = con.execute("SELECT * FROM limit_locks WHERE day=? AND scope=? AND target=?",
                              (day, scope, target)).fetchone()
            if old:
                minutes = min(minutes, old["minutes"])
                if LEVELS[old["level"]] > LEVELS[mode]:
                    mode = old["level"]
                close = bool(close or old["close_opt_in"])
            con.execute(
                "INSERT INTO limit_locks(day,scope,target,minutes,level,close_opt_in) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(day,scope,target) DO UPDATE SET minutes=excluded.minutes, "
                "level=excluded.level, close_opt_in=excluded.close_opt_in",
                (day, scope, target, minutes, mode, int(close and mode == "block")),
            )
        return [dict(r) for r in con.execute("SELECT * FROM limit_locks WHERE day=?", (day,))]


def decisions_for(app: str, now: datetime | None = None) -> list[dict]:
    day = _day(now)
    app_id = normalize_app_id(app)
    stamp = (now or datetime.now()).timestamp()
    with db.policy_transaction() as con:
        locks = refresh(now)
        row = con.execute("SELECT category FROM limit_daily WHERE day=? AND app_id=?", (day, app_id)).fetchone()
        category = row["category"] if row else db._limit_category(con, app_id).casefold()
        grants = {(r["scope"], r["target"]) for r in con.execute(
            "SELECT scope,target FROM limit_grants WHERE day=? AND expires_at>?", (day, stamp))}
        matching = [lock for lock in locks if (lock["scope"], lock["target"]) not in grants
                    and ((lock["scope"] == "app" and lock["target"] == app_id)
                         or (lock["scope"] == "category" and lock["target"] == category))]
        matching = [lock for lock in matching if not _has_quiz_time(con, day, lock["scope"], lock["target"])]
        # Closing is always revocable, even while the block remains latched.
        close_enabled = any(x["app_id"] == app_id and x["enabled"] and x["close_opt_in"]
                            and level(x["enforcement_mode"]) == "block" for x in db.get_all_limits())
        for lock in matching:
            lock["close_opt_in"] = bool(lock["close_opt_in"] and close_enabled and lock["scope"] == "app")
        return matching


def active_locks() -> list[dict]:
    """Reached locks excluding time added by a passed quiz."""
    with db.policy_transaction() as con:
        day = _day()
        return [r for r in refresh() if not _has_quiz_time(con, day, r["scope"], r["target"])]


def allowed_app_seconds(app: str, default_seconds: int) -> int:
    with db.get_connection() as con:
        row = con.execute("SELECT allowed_seconds FROM limit_extensions WHERE day=? AND scope='app' AND target=?",
                          (_day(), normalize_app_id(app))).fetchone()
        return max(default_seconds, row["allowed_seconds"] if row else 0)


def _scope_seconds(con, day: str, scope: str, target: str) -> int:
    column = "app_id" if scope == "app" else "category"
    return int(con.execute(f"SELECT COALESCE(SUM(seconds),0) FROM limit_daily WHERE day=? AND {column}=?",
                           (day, target)).fetchone()[0])


def _has_quiz_time(con, day: str, scope: str, target: str) -> bool:
    row = con.execute("SELECT allowed_seconds FROM limit_extensions WHERE day=? AND scope=? AND target=?",
                      (day, scope, target)).fetchone()
    return bool(row and _scope_seconds(con, day, scope, target) < row["allowed_seconds"])


def grant_quiz_time(app: str, scope: str, target: str, minutes: int) -> int:
    """Add usage time to one currently reached limit for the rest of this day."""
    with db.policy_transaction() as con:
        matching = next((r for r in decisions_for(app) if r["scope"] == scope and r["target"] == target), None)
        if not matching or minutes <= 0:
            raise ValueError("This limit is no longer reached. Start a new quiz when it is reached again.")
        day = _day()
        old = con.execute("SELECT allowed_seconds FROM limit_extensions WHERE day=? AND scope=? AND target=?",
                          (day, scope, target)).fetchone()
        allowed = max(_scope_seconds(con, day, scope, target), matching["minutes"] * 60,
                      old["allowed_seconds"] if old else 0) + minutes * 60
        con.execute("INSERT OR REPLACE INTO limit_extensions(day,scope,target,allowed_seconds) VALUES(?,?,?,?)",
                    (day, scope, target, allowed))
        _audit(con, "quiz_time_granted", scope, target)
        return allowed


def is_limited(app: str) -> bool:
    """Whether this app is subject to any configured or latched limit today."""
    app_id = normalize_app_id(app)
    with db.policy_transaction() as con:
        day = _day()
        row = con.execute("SELECT category FROM limit_daily WHERE day=? AND app_id=?", (day, app_id)).fetchone()
        category = row["category"] if row else db._limit_category(con, app_id).casefold()
        return (any(x["app_id"] == app_id and x["enabled"] and x["limit_mins"] > 0 for x in db.get_all_limits())
                or any(x["enabled"] and x["limit_mins"] > 0 and x["category"].casefold() == category
                       for x in db.get_category_limits())
                or any(s["enabled"] and s["app_id"] == app_id and s["schedule_type"] in
                       {"weekday_limit", "weekend_limit"} for s in db.get_schedules())
                or any((r["scope"] == "app" and r["target"] == app_id)
                       or (r["scope"] == "category" and r["target"] == category) for r in refresh()))


def set_exclusions(previous: list[str], current: list[str]) -> None:
    """A newly excluded limited app remains subject to limits until tomorrow."""
    dates = db.get_user_setting("limit_exclusion_dates", {})
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    for app in set(current) - set(previous):
        dates[app] = tomorrow if is_limited(app) else _day()
    for app in set(previous) - set(current):
        dates.pop(app, None)
    db.set_user_setting("limit_exclusion_dates", dates)


def excluded_from_limits(app: str, excluded: set[str]) -> bool:
    app_id = normalize_app_id(app)
    if app_id not in excluded:
        return False
    effective = db.get_user_setting("limit_exclusion_dates", {}).get(app_id, _day())
    return effective <= _day()


def prepare_privacy_delete() -> None:
    """Keep only today's counters required by active limits, with no history details."""
    with db.policy_transaction() as con:
        day = _day()
        refresh()
        rows = con.execute("SELECT app_id FROM limit_daily WHERE day=?", (day,)).fetchall()
        remove = [row["app_id"] for row in rows if not is_limited(row["app_id"])]
        for app in remove:
            con.execute("DELETE FROM limit_daily WHERE day=? AND app_id=?", (day, app))
        con.execute("DELETE FROM limit_daily WHERE day<>?", (day,))


def _lock(con, scope: str, target: str, day: str):
    if scope not in {"app", "category"}:
        raise ValueError("Invalid limit scope")
    target = normalize_app_id(target) if scope == "app" else target.casefold()
    row = con.execute("SELECT * FROM limit_locks WHERE day=? AND scope=? AND target=?",
                      (day, scope, target)).fetchone()
    if not row:
        raise ValueError("This limit has not been reached")
    return target, row


def wait_step(scope: str, target: str, *, stamp: float | None = None) -> dict:
    """Advance a visible ten-second wait; gaps from sleep receive no credit."""
    stamp = time.time() if stamp is None else stamp
    day = _day(datetime.fromtimestamp(stamp))
    with db.policy_transaction() as con:
        target, lock = _lock(con, scope, target, day)
        if lock["level"] != "wait":
            raise ValueError("This limit does not use a waiting period")
        con.execute("INSERT OR IGNORE INTO limit_waits(day,scope,target,started_at,last_tick) VALUES(?,?,?,?,?)",
                    (day, scope, target, stamp, stamp))
        row = con.execute("SELECT * FROM limit_waits WHERE day=? AND scope=? AND target=?",
                          (day, scope, target)).fetchone()
        delta = stamp - row["last_tick"]
        progress = min(WAIT_SECONDS, row["progress"] + (delta if 0 < delta <= 2 else 0))
        done = bool(row["completed"] or progress >= WAIT_SECONDS)
        con.execute("UPDATE limit_waits SET last_tick=?,progress=?,completed=? WHERE day=? AND scope=? AND target=?",
                    (stamp, progress, int(done), day, scope, target))
        return {"remaining": max(0, WAIT_SECONDS - progress), "completed": done}


def wait_completed(scope: str, target: str, day: str) -> bool:
    with db.get_connection() as con:
        row = con.execute("SELECT completed FROM limit_waits WHERE day=? AND scope=? AND target=?",
                          (day, scope, target)).fetchone()
        return bool(row and row["completed"])


def emergency_start(scope: str, target: str, *, stamp: float | None = None) -> str:
    stamp = time.time() if stamp is None else stamp
    day = _day(datetime.fromtimestamp(stamp))
    with db.policy_transaction() as con:
        refresh(datetime.fromtimestamp(stamp))
        target, _ = _lock(con, scope, target, day)
        token = secrets.token_urlsafe(24)
        con.execute("UPDATE limit_emergencies SET used=1 WHERE day=? AND scope=? AND target=? AND used=0",
                    (day, scope, target))
        con.execute("INSERT INTO limit_emergencies(token,day,scope,target,started_at,last_tick) VALUES(?,?,?,?,?,?)",
                    (token, day, scope, target, stamp, stamp))
        _audit(con, "emergency_started", scope, target)
        return token


def emergency_step(token: str, *, finish: bool = False, stamp: float | None = None) -> dict:
    stamp = time.time() if stamp is None else stamp
    day = _day(datetime.fromtimestamp(stamp))
    with db.policy_transaction() as con:
        row = con.execute("SELECT * FROM limit_emergencies WHERE token=? AND day=? AND used=0",
                          (token, day)).fetchone()
        if not row:
            raise ValueError("Emergency request is invalid or expired")
        scope, target = row["scope"], row["target"]
        _lock(con, scope, target, day)
        if finish:
            if row["progress"] < EMERGENCY_SECONDS:
                raise ValueError("Wait 60 seconds before using the emergency exit")
            expires = stamp + GRANT_SECONDS
            con.execute("UPDATE limit_emergencies SET used=1 WHERE token=?", (token,))
            con.execute("INSERT OR REPLACE INTO limit_grants(day,scope,target,expires_at) VALUES(?,?,?,?)",
                        (day, scope, target, expires))
            _audit(con, "emergency_granted", scope, target)
            return {"granted": True, "expires_at": expires}
        delta = stamp - row["last_tick"]
        progress = min(EMERGENCY_SECONDS, row["progress"] + (delta if 0 < delta <= 2 else 0))
        con.execute("UPDATE limit_emergencies SET last_tick=?,progress=? WHERE token=?", (stamp, progress, token))
        return {"granted": False, "remaining": max(0, EMERGENCY_SECONDS - progress)}
