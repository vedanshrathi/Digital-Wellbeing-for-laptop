"""
api.py — Secured Flask REST API & Cross-Process SSE Stream
==========================================================
Serves JSON analytics, safe limit controls, focus sessions, privacy tools,
and health diagnostics exclusively to the local loopback interface.

Run:
    python api.py
    -> http://127.0.0.1:5000
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    Response,
    g,
    jsonify,
    make_response,
    request,
    send_file,
    send_from_directory,
    stream_with_context,
)

import db
import limit_policy
import limit_quiz
import quiz
from config import (
    BASE_DIR,
    RUNTIME_DIR,
    load_config,
    normalize_app_id,
    setup_logging,
)
from security import (
    LocalTokenManager,
    RateLimiter,
    ValidationError,
    is_allowed_host,
    is_allowed_origin,
    rows_to_safe_csv,
    validate_app_name,
    validate_category,
    validate_country_name,
    validate_date_range,
    validate_days,
    validate_enforcement_mode,
    validate_int_range,
    validate_iso_date,
    validate_limit_item,
    validate_quiz_answers,
    validate_quiz_difficulty,
    validate_quiz_topic,
)
from services import (
    VALID_SCHEDULE_TYPES,
    compute_period_comparison,
    evaluate_category_limits,
    parse_hhmm,
    previous_window,
    validate_days_of_week,
)

ASSETS_DIR = BASE_DIR / "assets"
HTML_PATH = BASE_DIR / "digital-wellbeing.html"
STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SESSION_COOKIE_NAME = "wellbeing_session"
TOKEN_HEADER_NAME = "X-Wellbeing-Token"
LIMIT_NOTICE = "Reached limits stay in effect today. Weaker changes apply tomorrow."


def protect_limits(fn):
    """Latch decisions before a mutation, under the same database write lock."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with db.policy_transaction() as con:
            locks = limit_policy.refresh()
            response = make_response(fn(*args, **kwargs))
            if response.status_code >= 400:
                con.rollback()
            if locks and 200 <= response.status_code < 300 and response.is_json:
                body = response.get_json()
                if isinstance(body, dict):
                    body["policy_notice"] = LIMIT_NOTICE
                    response.set_data(json.dumps(body))
            return response
    return wrapped
BACKUP_NAME = re.compile(r"wellbeing-backup-\d{8}-\d{6}(?:-[0-9a-f]{32})?\.db\Z")


def _limits_warning() -> str | None:
    """Read the supervisor's failed state, which is newer than the heartbeat."""
    try:
        state = json.loads((RUNTIME_DIR / "service-state.json").read_text(encoding="utf-8"))
        if state.get("services", {}).get("tracker", {}).get("status") == "failed":
            return "Limits are not being enforced. Restart Digital Wellbeing and check Diagnostics."
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _backup_path(filename: str) -> Path:
    root = (RUNTIME_DIR / "backups").resolve()
    path = root / filename
    if not BACKUP_NAME.fullmatch(filename) or path.is_symlink() or path.resolve().parent != root:
        raise ValidationError("Invalid backup filename")
    return path


def _safe_tracker_health(stale_seconds: int) -> dict[str, Any]:
    try:
        return db.get_tracker_health(stale_seconds=stale_seconds)
    except (sqlite3.Error, OSError, ValueError):
        return {"tracker": "unavailable", "tracking": "unavailable", "last_heartbeat": None,
                "heartbeat_age_seconds": None, "last_flush_at": None, "paused": False, "paused_until": None}


# ── Helpers ───────────────────────────────────────────────────────────────────


def _fmt(seconds: float) -> str:
    mins = int(seconds // 60)
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h {mins % 60:02d}m"


def _error(msg: str, code: int = 400):
    payload: dict[str, Any] = {"error": msg}
    req_id = getattr(g, "request_id", None)
    if req_id:
        payload["request_id"] = req_id
    return jsonify(payload), code


def _compute_insights(apps: list[dict[str, Any]], daily_totals: list[dict[str, Any]], goal_mins: int) -> list[str]:
    insights: list[str] = []
    if apps:
        top = max(apps, key=lambda r: int(r["seconds"]))
        total = sum(int(r["seconds"]) for r in apps)
        if total > 0:
            share = round(int(top["seconds"]) / total * 100)
            insights.append(f"{top['app_name']} accounts for {share}% of tracked activity in this range.")
            if share >= 50:
                insights.append(f"If useful, review the daily limit for {top['app_name']} in App Time Limits.")
    if goal_mins > 0 and daily_totals:
        under_goal = sum(1 for r in daily_totals if (int(r["total_seconds"]) / 60.0) <= goal_mins)
        insights.append(f"You stayed within your daily goal on {under_goal} of {len(daily_totals)} tracked day(s) in this range.")
    if not insights:
        insights.append("Keep tracking for a few days to unlock personalized screen-time insights.")
    return insights


def _analytics_range(start_raw: str, end_raw: str, max_days: int = 366) -> tuple[str, str]:
    start, end = validate_date_range(start_raw, end_raw)
    if (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 > max_days:
        raise ValidationError(f"Date range must contain at most {max_days} days")
    return start, end


def _compute_streak(daily_totals: list[dict[str, Any]], goal_mins: int) -> int:
    if goal_mins <= 0 or not daily_totals:
        return 0
    by_date = {r["date"]: int(r["total_seconds"]) / 60.0 for r in daily_totals}
    streak = 0
    cursor = date.today()
    while cursor.isoformat() in by_date and by_date[cursor.isoformat()] <= goal_mins:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


# ── App Factory ───────────────────────────────────────────────────────────────


def create_app(
    *,
    token_manager: LocalTokenManager | None = None,
    enable_rate_limit: bool = True,
    require_token: bool | None = None,
    expected_port: int | None = None,
) -> Flask:
    cfg = load_config()
    log = setup_logging("api", cfg=cfg, log_file=RUNTIME_DIR / "api-app.log")
    tokens = token_manager or LocalTokenManager()
    limiter = RateLimiter(max_requests=cfg.server.rate_limit_per_minute, window_seconds=60)
    enforce_token = cfg.server.require_local_token if require_token is None else require_token

    # Disable Flask's default static route so source code and DB files are NEVER exposed.
    flask_app = Flask(__name__, static_folder=None)
    flask_app.config["MAX_CONTENT_LENGTH"] = cfg.server.max_content_length_bytes
    flask_app.config["WELLBEING_TOKEN_MANAGER"] = tokens
    flask_app.config["WELLBEING_STOP_EVENT"] = threading.Event()
    health_lock = threading.Lock()
    health_check_at = float("-inf")
    health_db_status = "unavailable"
    flask_app.config["WELLBEING_CONFIG"] = cfg

    # ── Request guards & security headers ─────────────────────────────────────

    @flask_app.before_request
    def _security_guard():
        g.request_id = uuid.uuid4().hex[:12]

        # Test client uses "localhost" host without port
        port_check = expected_port if expected_port is not None else None
        if not is_allowed_host(request.host, expected_port=port_check):
            return _error("Forbidden host header", 403)

        if not is_allowed_origin(request.headers.get("Origin"), expected_port=port_check):
            return _error("Forbidden cross-origin request", 403)

        if enable_rate_limit and request.path.startswith("/api/") and request.path != "/api/alerts/stream":
            client_key = request.remote_addr or "local"
            if not limiter.allow(client_key):
                return _error("Too many requests", 429)

        if (
            enforce_token
            and request.path.startswith("/api/")
            and request.method in STATE_CHANGING_METHODS
        ):
            header_tok = request.headers.get(TOKEN_HEADER_NAME)
            cookie_tok = request.cookies.get(SESSION_COOKIE_NAME)
            if not (tokens.verify(header_tok) and (cookie_tok is None or tokens.verify(cookie_tok))):
                return _error("Missing or invalid local session token", 401)

        return None

    @flask_app.after_request
    def _security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Request-Id"] = getattr(g, "request_id", "")
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "script-src-attr 'none'; "
            "style-src 'self' 'unsafe-inline'; "
            "font-src 'self' data:; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "object-src 'none'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'"
        )
        return resp

    # ── Error handlers ────────────────────────────────────────────────────────

    @flask_app.errorhandler(ValidationError)
    def _handle_validation(exc: ValidationError):
        return _error(str(exc), 400)

    @flask_app.errorhandler(404)
    def _handle_404(_exc):
        return _error("Not found", 404)

    @flask_app.errorhandler(405)
    def _handle_405(_exc):
        return _error("Method not allowed", 405)

    @flask_app.errorhandler(413)
    def _handle_413(_exc):
        return _error("Request body too large", 413)

    @flask_app.errorhandler(Exception)
    def _handle_unexpected(exc: Exception):
        log.exception("Unhandled API error [%s]: %s", getattr(g, "request_id", "-"), exc)
        return _error("Internal server error", 500)

    # ── Session bootstrap & health ────────────────────────────────────────────

    @flask_app.get("/api/session")
    def session_bootstrap():
        resp = jsonify({"token": tokens.token, "version": cfg.app.version})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            tokens.token,
            httponly=True,
            samesite="Strict",
            secure=False,  # loopback HTTP
            path="/",
        )
        return resp

    @flask_app.get("/api/health")
    def health():
        nonlocal health_check_at, health_db_status
        with health_lock:
            if time.monotonic() - health_check_at >= 30:
                integrity = db.check_integrity(quick=True)
                health_db_status = "healthy" if integrity["ok"] else "unavailable" if integrity["result"] == "unavailable" else "degraded"
                health_check_at = time.monotonic()
            db_status = health_db_status
        trk = _safe_tracker_health(cfg.tracking.tracker_stale_seconds)
        return jsonify(
            {
                "api": "healthy",
                "tracker": trk["tracker"],
                "tracking": trk["tracking"],
                "last_heartbeat": trk["last_heartbeat"],
                "paused": trk["paused"],
                "paused_until": trk["paused_until"],
                "database": db_status,
                "version": cfg.app.version,
                "limits_warning": _limits_warning(),
                "emergency_uses_today": limit_policy.emergency_uses_today(),
            }
        )

    @flask_app.get("/api/diagnostics")
    def diagnostics():
        integrity = db.check_integrity()
        trk = _safe_tracker_health(cfg.tracking.tracker_stale_seconds)
        try:
            schema_version = db.get_schema_version()
            latest_event = db.get_latest_event_id()
        except sqlite3.Error:
            schema_version, latest_event = None, None
        return jsonify(
            {
                "version": cfg.app.version,
                "schema_version": schema_version,
                "api": "healthy",
                "tracker": trk,
                "database": {
                    "integrity": integrity,
                    "size_bytes": db.get_database_size(),
                },
                "notifications_enabled": cfg.notifications.enabled,
                "default_enforcement_mode": cfg.enforcement.default_mode,
                "retention_days": cfg.privacy.retention_days,
                "latest_event_id": latest_event,
            }
        )

    @flask_app.get("/api/startup")
    def get_startup():
        import autostart

        return jsonify({"supported": autostart.supported(),
                        "enabled": autostart.get_startup_enabled() if autostart.supported() else False})

    @flask_app.patch("/api/startup")
    def set_startup():
        import autostart

        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
            return _error("A boolean 'enabled' value is required")
        if not autostart.supported():
            return _error("Login startup is currently supported on Windows only", 501)
        return jsonify({"supported": True, "enabled": autostart.set_startup_enabled(body["enabled"])})

    @flask_app.get("/api/updates/latest")
    def get_latest_update():
        import updates

        try:
            release = updates.latest_release(force=request.args.get("refresh") == "1")
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            return _error(f"Update check failed: {str(exc)[:180]}", 503)
        return jsonify({key: value for key, value in release.items() if not key.startswith("_")})

    @flask_app.post("/api/updates/install")
    def install_latest_update():
        import updates

        try:
            return jsonify(updates.download_and_launch_install())
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            return _error(f"Update could not start: {str(exc)[:180]}", 400)

    # ── Tracking status / pause / resume ──────────────────────────────────────

    @flask_app.get("/api/tracking/status")
    def tracking_status():
        return jsonify(db.get_tracker_health(stale_seconds=cfg.tracking.tracker_stale_seconds))

    @flask_app.post("/api/tracking/pause")
    @protect_limits
    def pause_tracking():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        mode = body.get("mode", "minutes")
        now_utc = datetime.now(UTC)
        if mode == "tomorrow":
            local_tomorrow = datetime.combine(date.today() + timedelta(days=1), datetime.min.time())
            local_tz = datetime.now().astimezone().tzinfo
            target_utc = local_tomorrow.replace(tzinfo=local_tz).astimezone(UTC)
        else:
            minutes = validate_int_range(body.get("minutes", 15), "minutes", 1, 1440)
            target_utc = now_utc + timedelta(minutes=minutes)

        iso = target_utc.isoformat(timespec="seconds").replace("+00:00", "Z")
        db.set_pause_until(iso)
        db.publish_event("status", title="Tracking paused", body=f"Paused until {iso}")
        return jsonify({"paused": True, "paused_until": iso})

    @flask_app.post("/api/tracking/resume")
    @protect_limits
    def resume_tracking():
        db.set_pause_until(None)
        db.publish_event("status", title="Tracking resumed", body="Screen-time tracking is active.")
        return jsonify({"paused": False, "paused_until": None})

    # ── Today / Weekly / Daily Totals ─────────────────────────────────────────

    @flask_app.get("/api/today")
    def today():
        rows = db.get_today_usage()
        locks = limit_policy.active_locks()
        app_locks = {r["target"]: r for r in locks if r["scope"] == "app"}
        cat_locks = {r["target"]: r for r in locks if r["scope"] == "category"}
        result = []
        for r in rows:
            pct = 0.0
            over = False
            remaining_mins = None
            if r["limit_mins"] and r["limit_mins"] > 0 and r["enabled"]:
                limit_secs = limit_policy.allowed_app_seconds(r["app_id"], r["limit_mins"] * 60)
                pct = round(r["seconds"] / limit_secs * 100.0, 1)
                over = r["seconds"] >= limit_secs
                remaining_mins = max(0.0, round((limit_secs - r["seconds"]) / 60.0, 1))
            lock = app_locks.get(r["app_id"]) or cat_locks.get(str(r["category"] or "").casefold())
            limit_reached = bool(lock)
            result.append(
                {
                    "app_id": r["app_id"],
                    "app_name": r["app_name"],
                    "raw_name": r["raw_name"],
                    "category": r["category"],
                    "seconds": r["seconds"],
                    "minutes": round(r["seconds"] / 60.0, 1),
                    "formatted": _fmt(r["seconds"]),
                    "limit_mins": r["limit_mins"],
                    "enabled": bool(r["enabled"]),
                    "enforcement_mode": r["enforcement_mode"],
                    "pct": pct,
                    "over_limit": over or limit_reached,
                    "limit_reached": limit_reached,
                    "latched_level": lock["level"] if lock else None,
                    "reset_at": "midnight" if limit_reached else None,
                    "remaining_mins": remaining_mins,
                    "last_seen": r["last_seen"],
                    "snoozed_until": r["snoozed_until"],
                }
            )
        return jsonify(result)

    @flask_app.get("/api/weekly")
    def weekly():
        days = validate_days(request.args.get("days"), default=7)
        return jsonify(db.get_weekly_usage(days))

    @flask_app.get("/api/daily-totals")
    def daily_totals():
        days = validate_days(request.args.get("days"), default=7)
        rows = db.get_daily_totals(days)
        return jsonify([{**dict(r), "formatted": _fmt(r["total_seconds"])} for r in rows])

    @flask_app.get("/api/hourly")
    def hourly():
        raw_date = request.args.get("date")
        target = validate_iso_date(raw_date, "date") if raw_date else date.today().isoformat()
        rows = db.get_hourly_usage(target)
        return jsonify(
            [
                {
                    "hour": r["hour"],
                    "seconds": r["seconds"],
                    "minutes": r["minutes"],
                    "label": f"{r['hour'] % 12 or 12}{'am' if r['hour'] < 12 else 'pm'}",
                }
                for r in rows
            ]
        )

    @flask_app.get("/api/heatmap")
    def heatmap():
        """Real per-hour heatmap built directly from usage_hourly."""
        start_raw, end_raw = request.args.get("start"), request.args.get("end")
        if start_raw or end_raw:
            start, end = _analytics_range(start_raw, end_raw)
            return jsonify(db.get_heatmap_usage(start_date=start, end_date=end))
        days = validate_days(request.args.get("days"), default=7)
        return jsonify(db.get_heatmap_usage(days))

    # ── Analytics & Insights ──────────────────────────────────────────────────

    @flask_app.get("/api/analytics")
    def analytics():
        start_raw = request.args.get("start")
        end_raw = request.args.get("end")
        if start_raw or end_raw:
            start_str, end_str = _analytics_range(start_raw, end_raw)
        else:
            days = validate_days(request.args.get("days"), default=7)
            end_str = date.today().isoformat()
            start_str = (date.today() - timedelta(days=days - 1)).isoformat()

        usage_rows = db.get_usage_range(start_str, end_str)
        totals = db.get_daily_totals(start_date=start_str, end_date=end_str)
        by_category: dict[str, int] = {}
        category_names: dict[str, str] = {}
        by_app: dict[str, dict[str, Any]] = {}
        for r in usage_rows:
            cat = category_names.setdefault(r["category"].casefold(), r["category"])
            by_category[cat] = by_category.get(cat, 0) + int(r["seconds"])
            aid = r["app_id"]
            if aid not in by_app:
                by_app[aid] = {"app_id": aid, "app_name": r["app_name"], "category": cat, "seconds": 0}
            by_app[aid]["seconds"] += int(r["seconds"])

        apps_sorted = sorted(by_app.values(), key=lambda x: x["seconds"], reverse=True)
        for a in apps_sorted:
            a["minutes"] = round(a["seconds"] / 60.0, 1)
            a["formatted"] = _fmt(a["seconds"])

        cats_sorted = [
            {"category": k, "seconds": v, "minutes": round(v / 60.0, 1), "formatted": _fmt(v)}
            for k, v in sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)
        ]

        goals = db.get_goals()
        daily_goal = goals.get("daily_screen_time", 300)
        today_rows = db.get_today_usage()
        total_secs = sum(int(r["total_seconds"]) for r in totals)
        avg_secs = round(total_secs / len(totals)) if totals else 0

        # Period-over-period comparison (e.g. week-over-week / month-over-month)
        try:
            prev_start, prev_end = previous_window(start_str, end_str)
            prev_totals = db.get_daily_totals(start_date=prev_start, end_date=prev_end)
        except OverflowError:
            prev_totals = []
        prev_secs = sum(int(r["total_seconds"]) for r in prev_totals)
        comparison = compute_period_comparison(total_secs, prev_secs)
        if not totals:
            comparison = compute_period_comparison(0, 0)
        comparison["previous_days_tracked"] = len(prev_totals)
        comparison["current_days_tracked"] = len(totals)
        cat_limits_status = evaluate_category_limits(today_rows, db.get_category_limits())

        return jsonify(
            {
                "start": start_str,
                "end": end_str,
                "total_seconds": total_secs,
                "total_formatted": _fmt(total_secs),
                "avg_daily_seconds": avg_secs,
                "avg_daily_formatted": _fmt(avg_secs),
                "days_tracked": len(totals),
                "daily_totals": [{**dict(r), "formatted": _fmt(r["total_seconds"])} for r in totals],
                "apps": apps_sorted,
                "categories": cats_sorted,
                "category_limits": cat_limits_status,
                "comparison": comparison,
                "goals": goals,
                "streak_days": _compute_streak(db.get_daily_totals(start_date="0001-01-01",
                                                                  end_date=date.today().isoformat()), daily_goal),
                "insights": _compute_insights(apps_sorted, totals, daily_goal),
            }
        )

    # ── Limits & Enforcement Controls ─────────────────────────────────────────

    def _extract_grant_token(body: dict[str, Any] | None = None) -> str | None:
        tok = request.headers.get("X-Quiz-Grant")
        if tok:
            return tok.strip()
        if isinstance(body, dict) and isinstance(body.get("quiz_grant_token"), str):
            return body["quiz_grant_token"].strip()
        return None

    def _quiz_lock_error(app_name: str, state: dict[str, Any]):
        payload: dict[str, Any] = {
            "error": (
                f"Daily limit reached for {app_name}. "
                f"Pass a {cfg.quiz.question_count}-question quiz to extend or unlock this limit."
            ),
            "quiz_required": True,
            "app_id": state["app_id"],
            "app_name": app_name,
            "used_seconds": state["used_seconds"],
            "limit_mins": state["limit_mins"],
            "question_count": cfg.quiz.question_count,
            "pass_threshold": cfg.quiz.pass_threshold,
        }
        req_id = getattr(g, "request_id", None)
        if req_id:
            payload["request_id"] = req_id
        return jsonify(payload), 423

    def _is_limit_bypass(existing: dict[str, Any], entry: dict[str, Any]) -> bool:
        """True if this edit raises, disables, or removes an already-reached limit."""
        if not existing["reached"]:
            return False
        if not entry["enabled"]:
            return True
        if entry["limit_mins"] == 0:
            return True
        cur_limit = existing["limit_mins"] or 0
        return entry["limit_mins"] > cur_limit

    @flask_app.get("/api/limits")
    def get_limits():
        locks = limit_policy.active_locks()
        app_locks = {r["target"]: r for r in locks if r["scope"] == "app"}
        cat_locks = {r["target"]: r for r in locks if r["scope"] == "category"}
        items = db.get_all_limits()
        for item in items:
            lock = app_locks.get(item["app_id"]) or cat_locks.get(str(item.get("category") or "").casefold())
            item["limit_reached"] = bool(lock)
            item["latched_level"] = lock["level"] if lock else None
            item["reset_at"] = "midnight" if lock else None
        return jsonify(items)

    @flask_app.post("/api/limits")
    @protect_limits
    def save_limits():
        body = request.get_json(silent=True)
        if body is None:
            return _error("JSON body required")
        items = body if isinstance(body, list) else [body]
        if not items:
            return _error("At least one limit entry is required")
        if len(items) > 200:
            return _error("Too many limit entries in a single request")

        validated = [validate_limit_item(it, default_mode=cfg.enforcement.default_mode) for it in items]
        saved = []
        for raw, entry in zip(items, validated, strict=True):
            close = raw.get("close_opt_in")
            if close is not None and not isinstance(close, bool):
                return _error("'close_opt_in' must be a boolean")
        for raw, entry in zip(items, validated, strict=True):
            db.upsert_limit(
                app_name=entry["app_name"],
                limit_mins=entry["limit_mins"],
                enabled=entry["enabled"],
                enforcement_mode=limit_policy.level(entry["enforcement_mode"]),
                category=entry["category"],
                close_opt_in=raw.get("close_opt_in"),
            )
            saved.append(entry["app_name"])
        return jsonify({"saved": saved, "count": len(saved)})

    @flask_app.delete("/api/limits/<path:app_name>")
    @protect_limits
    def remove_limit(app_name: str):
        cleaned = validate_app_name(app_name)
        deleted = db.delete_limit(cleaned)
        if not deleted:
            return _error(f"No limit found for '{cleaned}'", 404)
        return jsonify({"deleted": cleaned})

    @flask_app.post("/api/limits/<path:app_name>/snooze")
    @protect_limits
    def snooze_limit(app_name: str):
        cleaned = validate_app_name(app_name)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        if limit_policy.decisions_for(cleaned):
            return _error("This limit has been reached. Use the emergency exit to take a break.", 423)
        minutes = validate_int_range(body.get("minutes", cfg.enforcement.snooze_minutes), "minutes", 1, 60)
        res = db.snooze_app(cleaned, minutes=minutes, daily_limit=cfg.enforcement.daily_snooze_limit)
        if not res["allowed"]:
            return _error("Daily snooze allowance reached for this app", 429)
        return jsonify(res)

    @flask_app.post("/api/limits/<path:app_name>/override")
    @protect_limits
    def override_limit(app_name: str):
        cleaned = validate_app_name(app_name)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        if limit_policy.decisions_for(cleaned):
            return _error("This limit has been reached. Use the emergency exit to take a break.", 423)
        minutes = validate_int_range(body.get("minutes", 30), "minutes", 1, 240)
        until = db.set_app_override(cleaned, minutes=minutes)
        return jsonify({"app_name": cleaned, "override_until": until})

    # ── Quiz Gate Endpoints (Current Affairs Online / BODMAS Offline) ──────────

    @flask_app.get("/api/limits/quiz/options")
    def limit_quiz_options():
        app = validate_app_name(request.args.get("app_name"))
        return jsonify({"scopes": limit_quiz.options(app), "question_count": limit_quiz.QUESTION_COUNT,
                        "pass_threshold": limit_quiz.PASS_SCORE})

    @flask_app.post("/api/limits/quiz/start")
    def limit_quiz_start():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        app = validate_app_name(body.get("app_name"))
        scope, target = body.get("scope"), body.get("target")
        if not any(r["scope"] == scope and r["target"] == target for r in limit_quiz.options(app)):
            return _error("This limit is no longer reached", 409)
        minutes = validate_int_range(body.get("requested_extra_mins", cfg.quiz.default_extra_mins),
                                     "requested_extra_mins", 1, cfg.quiz.max_extra_mins)
        topic = validate_quiz_topic(body.get("topic"), quiz.TOPIC_IDS)
        country = validate_country_name(body.get("country"))
        difficulty = validate_quiz_difficulty(body.get("difficulty"), default="medium")
        if topic == "country" and not country:
            return _error("Please select or enter a country")
        generated = quiz.generate_quiz(
            topic=topic, country=country, difficulty=difficulty, count=limit_quiz.QUESTION_COUNT,
            timeout=cfg.quiz.network_timeout_seconds,
            online_enabled=bool(db.get_user_setting("online_quizzes_enabled", cfg.quiz.online_enabled)),
            gemini_enabled=bool(db.get_user_setting("gemini_quiz_enabled", cfg.quiz.gemini_enabled))
            and quiz.has_llm_api_key(),
        )
        try:
            attempt = limit_quiz.start(app, scope, target, minutes, generated["questions"])
        except ValueError as exc:
            return _error(str(exc), 409)
        return jsonify({**attempt, "topic_label": generated["topic_label"],
                        "fallback_reason": generated["fallback_reason"]}), 201

    @flask_app.post("/api/limits/quiz/<int:attempt_id>/answer")
    def limit_quiz_answer(attempt_id: int):
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        index = validate_int_range(body.get("index"), "index", 0, limit_quiz.QUESTION_COUNT - 1)
        selected = validate_int_range(body.get("selected"), "selected", 0, 20)
        try:
            return jsonify(limit_quiz.answer(attempt_id, index, selected))
        except ValueError as exc:
            return _error(str(exc), 409)

    @flask_app.post("/api/limits/quiz/<int:attempt_id>/finish")
    def limit_quiz_finish(attempt_id: int):
        try:
            return jsonify(limit_quiz.finish(attempt_id))
        except ValueError as exc:
            return _error(str(exc), 409)

    @flask_app.get("/api/quiz/status")
    def quiz_status():
        online_enabled = bool(db.get_user_setting("online_quizzes_enabled", cfg.quiz.online_enabled))
        gemini_enabled = bool(db.get_user_setting("gemini_quiz_enabled", cfg.quiz.gemini_enabled))
        gemini_available = quiz.has_llm_api_key()
        return jsonify(
            {
                "enabled": cfg.quiz.enabled,
                "online_enabled": online_enabled,
                "online": online_enabled,
                "network_checked": False,
                "gemini_available": gemini_available,
                "gemini_enabled": gemini_enabled and gemini_available,
                "mode": "online_current_affairs" if online_enabled else "offline_bodmas",
                "question_count": cfg.quiz.question_count,
                "pass_threshold": cfg.quiz.pass_threshold,
                "default_extra_mins": cfg.quiz.default_extra_mins,
                "max_extra_mins": cfg.quiz.max_extra_mins,
                "grant_ttl_minutes": cfg.quiz.grant_ttl_minutes,
                "topics": quiz.TOPICS,
                "countries": quiz.SUGGESTED_COUNTRIES,
                "stats": db.get_quiz_stats(limit=10),
            }
        )

    @flask_app.get("/api/quiz/history")
    def quiz_history():
        return jsonify(db.get_quiz_stats(limit=25))

    @flask_app.post("/api/quiz/start")
    def quiz_start():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        app_name = validate_app_name(body.get("app_name"))
        extra_mins = validate_int_range(
            body.get("requested_extra_mins", cfg.quiz.default_extra_mins),
            "requested_extra_mins",
            1,
            cfg.quiz.max_extra_mins,
        )
        topic = validate_quiz_topic(body.get("topic"), quiz.TOPIC_IDS)
        country = validate_country_name(body.get("country"))
        difficulty = validate_quiz_difficulty(body.get("difficulty"), default="medium")

        if topic == "country" and not country:
            return _error("Please select or enter a country for Country Affairs")

        generated = quiz.generate_quiz(
            topic=topic,
            country=country,
            difficulty=difficulty,
            count=cfg.quiz.question_count,
            timeout=cfg.quiz.network_timeout_seconds,
            online_enabled=bool(db.get_user_setting("online_quizzes_enabled", cfg.quiz.online_enabled)),
            gemini_enabled=(
                bool(db.get_user_setting("gemini_quiz_enabled", cfg.quiz.gemini_enabled))
                and quiz.has_llm_api_key()
            ),
        )
        attempt = db.create_quiz_attempt(
            app_name,
            mode=generated["mode"],
            topic=generated["topic"],
            difficulty=generated["difficulty"],
            requested_extra_mins=extra_mins,
            questions=generated["questions"],
            pass_threshold=cfg.quiz.pass_threshold,
        )
        return jsonify(
            {
                **attempt,
                "topic_label": generated["topic_label"],
                "online": generated["online"],
                "fallback_reason": generated["fallback_reason"],
            }
        ), 201

    @flask_app.post("/api/quiz/<int:attempt_id>/submit")
    @protect_limits
    def quiz_submit(attempt_id: int):
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")

        attempt = db.get_quiz_attempt(attempt_id)
        if attempt is None:
            return _error("Quiz attempt not found", 404)
        if attempt["submitted_at"] is not None:
            return _error("This quiz attempt has already been submitted", 409)

        answers = validate_quiz_answers(body.get("answers"), expected_count=len(attempt["questions"]))
        graded = quiz.grade_attempt(
            attempt["questions"],
            answers,
            pass_threshold=int(attempt["pass_threshold"]),
        )

        grant_token: str | None = None
        grant_expires_at: str | None = None
        new_limit_mins: int | None = None
        applied_extra_mins = 0
        grant_used_auto = False

        if graded["passed"]:
            grant_token = secrets.token_urlsafe(24)
            expires_dt = datetime.now(UTC) + timedelta(minutes=cfg.quiz.grant_ttl_minutes)
            grant_expires_at = expires_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
            auto_apply = bool(body.get("auto_apply", True)) and not limit_policy.decisions_for(attempt["app_name"])
            saved = db.finalize_quiz_attempt(
                attempt_id,
                answers=answers,
                score=graded["score"],
                passed=True,
                grant_token=grant_token,
                grant_expires_at=grant_expires_at,
            )
            if not saved:
                return _error("This quiz attempt has already been submitted", 409)

            if auto_apply:
                db.consume_quiz_grant(attempt["app_name"], grant_token)
                grant_used_auto = True
                applied_extra_mins = int(attempt["requested_extra_mins"])
                new_limit_mins = db.extend_today_temp_limit(attempt["app_name"], applied_extra_mins)
                db.publish_event(
                    event_type="status",
                    app_name=attempt["app_name"],
                    level="info",
                    title=f"{attempt['app_name']} extended (+{applied_extra_mins}m)",
                    body=f"Passed quiz ({graded['score']}/{graded['total_questions']}). Today's limit is now {new_limit_mins}m.",
                )
        else:
            saved = db.finalize_quiz_attempt(
                attempt_id,
                answers=answers,
                score=graded["score"],
                passed=False,
                grant_token=None,
                grant_expires_at=None,
            )
            if not saved:
                return _error("This quiz attempt has already been submitted", 409)

        return jsonify(
            {
                "attempt_id": attempt_id,
                "app_name": attempt["app_name"],
                **graded,
                "applied_extra_mins": applied_extra_mins,
                "new_limit_mins": new_limit_mins,
                "grant_token": None if grant_used_auto else grant_token,
                "grant_expires_at": None if grant_used_auto else grant_expires_at,
            }
        )

    # ── Alerts & Cross-Process SSE ────────────────────────────────────────────

    @flask_app.get("/api/alerts")
    def get_alerts():
        return jsonify(db.get_today_alerts())

    @flask_app.get("/api/alerts/stream")
    def alerts_stream():
        raw_last = request.headers.get("Last-Event-ID") or request.args.get("last_id")
        try:
            cursor = int(raw_last) if raw_last else db.get_latest_event_id()
        except ValueError:
            cursor = db.get_latest_event_id()

        stop_event = flask_app.config["WELLBEING_STOP_EVENT"]

        def _generate():
            nonlocal cursor
            last_heartbeat = time.monotonic()
            while not stop_event.is_set():
                try:
                    events = db.get_events_since(cursor)
                    for ev in events:
                        cursor = ev["id"]
                        payload = json.dumps(
                            {
                                "id": ev["id"],
                                "event_type": ev["event_type"],
                                "app_name": ev["app_name"],
                                "level": ev["level"],
                                "title": ev["title"],
                                "body": ev["body"],
                                "payload": ev["payload"],
                                "fired_at": ev["created_at"],
                            }
                        )
                        yield f"id: {ev['id']}\ndata: {payload}\n\n"
                        last_heartbeat = time.monotonic()
                    if time.monotonic() - last_heartbeat >= 20:
                        yield ": heartbeat\n\n"
                        last_heartbeat = time.monotonic()
                except GeneratorExit:
                    return
                except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
                    log.debug("SSE loop error: %s", exc)
                    return
                stop_event.wait(1.5)

        return Response(
            stream_with_context(_generate()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # ── Goals & Focus Mode ────────────────────────────────────────────────────

    @flask_app.get("/api/goals")
    def get_goals():
        goals = db.get_goals()
        today_rows = db.get_today_usage()
        total_mins = round(sum(int(r["seconds"]) for r in today_rows) / 60.0, 1)
        focus_mins = db.get_today_focus_minutes()
        return jsonify(
            {
                "goals": goals,
                "today_screen_mins": total_mins,
                "today_focus_mins": focus_mins,
            }
        )

    @flask_app.post("/api/goals")
    def save_goals():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _error("JSON object required")
        allowed_keys = {"daily_screen_time", "daily_focus_time", "daily_entertainment_time"}
        updated = {}
        for k, v in body.items():
            if k not in allowed_keys:
                continue
            mins = validate_int_range(v, k, 0, 1440)
            db.set_goal(k, mins)
            updated[k] = mins
        if not updated:
            return _error("No valid goal keys provided")
        return jsonify({"updated": updated})

    @flask_app.get("/api/focus")
    def list_focus():
        return jsonify(
            {
                "sessions": db.get_focus_sessions(limit=25),
                "today_focus_mins": db.get_today_focus_minutes(),
                "active": db.get_active_focus_session(),
            }
        )

    @flask_app.post("/api/focus/start")
    def start_focus():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        mode = str(body.get("mode", "pomodoro")).strip()
        if mode not in {"pomodoro", "deep_work", "short_break", "long_break", "custom"}:
            return _error("Invalid focus mode")
        duration = validate_int_range(body.get("duration_mins", 25), "duration_mins", 1, 240)
        label = str(body.get("label", "")).strip()[:80]
        try:
            session = db.start_focus_session(duration_mins=duration, mode=mode, label=label)
        except ValueError as exc:
            return _error(str(exc), 409)
        return jsonify(session), 201

    @flask_app.post("/api/focus/<int:session_id>/<action>")
    def pause_or_resume_focus(session_id: int, action: str):
        if action not in {"pause", "resume"}:
            return _error("Unknown focus action", 404)
        session = db.set_focus_paused(session_id, paused=action == "pause")
        if session is None:
            return _error("Focus session not found or already ended", 404)
        return jsonify(session)

    @flask_app.post("/api/focus/<int:session_id>/complete")
    def finish_focus(session_id: int):
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        completed = bool(body.get("completed", True))
        notes = str(body.get("notes", "")).strip()[:500]
        ok = db.complete_focus_session(session_id, completed=completed, notes=notes)
        if not ok:
            return _error("Focus session not found", 404)
        return jsonify({"id": session_id, "completed": completed})

    # ── Settings & Privacy ────────────────────────────────────────────────────

    @flask_app.get("/api/settings")
    def get_settings():
        return jsonify(
            {
                "excluded_apps": db.get_user_setting("excluded_apps", []),
                "focus_distractors": db.get_user_setting("focus_distractors", []),
                "break_reminders": db.get_user_setting(
                    "break_reminders",
                    {"enabled": True, "eye_rest_mins": 20, "stretch_mins": 45, "hydration_mins": 60},
                ),
                "aliases": db.get_user_setting("aliases", {}),
                "theme": db.get_user_setting("theme", "dark"),
                "onboarding_done": bool(db.get_user_setting("onboarding_done", False)),
                "limit_quiz_enabled": bool(db.get_user_setting("limit_quiz_enabled", False)),
                "online_quizzes_enabled": bool(
                    db.get_user_setting("online_quizzes_enabled", cfg.quiz.online_enabled)
                ),
                "gemini_quiz_enabled": bool(
                    db.get_user_setting("gemini_quiz_enabled", cfg.quiz.gemini_enabled)
                ) and quiz.has_llm_api_key(),
                "gemini_api_key_configured": quiz.has_llm_api_key(),
                "defaults": {
                    "idle_timeout_minutes": cfg.tracking.idle_timeout_minutes,
                    "retention_days": cfg.privacy.retention_days,
                    "default_enforcement_mode": cfg.enforcement.default_mode,
                    "warning_threshold": cfg.notifications.warning_threshold,
                    "reminder_threshold": cfg.notifications.reminder_threshold,
                },
            }
        )

    @flask_app.post("/api/settings")
    @protect_limits
    def save_settings():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _error("JSON object required")
        updated = {}
        for key in ("online_quizzes_enabled", "gemini_quiz_enabled", "limit_quiz_enabled"):
            if key in body and not isinstance(body[key], bool):
                return _error(f"'{key}' must be a boolean")
        requested_online = body.get(
            "online_quizzes_enabled",
            bool(db.get_user_setting("online_quizzes_enabled", cfg.quiz.online_enabled)),
        )
        if body.get("gemini_quiz_enabled") is True:
            if not requested_online:
                return _error("Enable online quiz questions before enabling Gemini")
            if not quiz.has_llm_api_key():
                return _error("Configure WELLBEING_LLM_API_KEY or GEMINI_API_KEY before enabling Gemini")
        if "excluded_apps" in body:
            raw_list = body["excluded_apps"]
            if not isinstance(raw_list, list) or not all(isinstance(x, str) for x in raw_list):
                return _error("'excluded_apps' must be a list of strings")
            cleaned = sorted({normalize_app_id(x) for x in raw_list if x.strip()})
            limit_policy.set_exclusions(db.get_user_setting("excluded_apps", []), cleaned)
            db.set_user_setting("excluded_apps", cleaned)
            updated["excluded_apps"] = cleaned
        if "focus_distractors" in body:
            raw_list = body["focus_distractors"]
            if not isinstance(raw_list, list) or not all(isinstance(x, str) for x in raw_list):
                return _error("'focus_distractors' must be a list of strings")
            cleaned = sorted({normalize_app_id(x) for x in raw_list if x.strip()})
            db.set_user_setting("focus_distractors", cleaned)
            updated["focus_distractors"] = cleaned
        if "break_reminders" in body:
            br = body["break_reminders"]
            if not isinstance(br, dict):
                return _error("'break_reminders' must be an object")
            clean_br = {
                "enabled": bool(br.get("enabled", True)),
                "eye_rest_mins": validate_int_range(br.get("eye_rest_mins", 20), "eye_rest_mins", 0, 240),
                "stretch_mins": validate_int_range(br.get("stretch_mins", 45), "stretch_mins", 0, 240),
                "hydration_mins": validate_int_range(br.get("hydration_mins", 60), "hydration_mins", 0, 240),
            }
            db.set_user_setting("break_reminders", clean_br)
            updated["break_reminders"] = clean_br
        if "theme" in body:
            theme = body["theme"]
            if theme not in {"dark", "light"}:
                return _error("'theme' must be 'dark' or 'light'")
            db.set_user_setting("theme", theme)
            updated["theme"] = theme
        if "onboarding_done" in body:
            val = bool(body["onboarding_done"])
            db.set_user_setting("onboarding_done", val)
            updated["onboarding_done"] = val
        if "online_quizzes_enabled" in body:
            val = body["online_quizzes_enabled"]
            db.set_user_setting("online_quizzes_enabled", val)
            updated["online_quizzes_enabled"] = val
            if not val:
                db.set_user_setting("gemini_quiz_enabled", False)
                updated["gemini_quiz_enabled"] = False
        if "limit_quiz_enabled" in body:
            db.set_user_setting("limit_quiz_enabled", body["limit_quiz_enabled"])
            updated["limit_quiz_enabled"] = body["limit_quiz_enabled"]
        if "gemini_quiz_enabled" in body:
            val = body["gemini_quiz_enabled"]
            db.set_user_setting("gemini_quiz_enabled", val)
            updated["gemini_quiz_enabled"] = val
        return jsonify({"updated": updated})

    # ── Schedules, Category Limits, Category Rules & App Drill-Down ───────────

    @flask_app.get("/api/schedules")
    def list_schedules():
        return jsonify(db.get_schedules())

    @flask_app.post("/api/schedules")
    @protect_limits
    def add_schedule():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        name = validate_app_name(body.get("name"))
        stype = str(body.get("schedule_type", "custom")).strip()
        if stype not in VALID_SCHEDULE_TYPES:
            return _error(f"schedule_type must be one of {sorted(VALID_SCHEDULE_TYPES)}")
        try:
            days = validate_days_of_week(str(body.get("days_of_week", "mon,tue,wed,thu,fri")))
            start_t = str(body.get("start_time", "09:00")).strip()
            end_t = str(body.get("end_time", "17:00")).strip()
            parse_hhmm(start_t)
            parse_hhmm(end_t)
        except ValueError as exc:
            return _error(str(exc), 400)
        app_name = validate_app_name(body["app_name"]) if body.get("app_name") else None
        limit_mins = validate_int_range(body["limit_mins"], "limit_mins", 0, 1440) if body.get("limit_mins") is not None else None
        if stype in {"weekday_limit", "weekend_limit"} and (not app_name or limit_mins is None):
            return _error("Limit schedules require an app name and a limit in minutes")
        mode = body.get("level", "notify")
        if not isinstance(mode, str) or mode not in limit_policy.LEVELS:
            return _error("Level must be notify, wait or block")
        enabled = bool(body.get("enabled", True))
        sched = db.create_schedule(name, stype, days, start_t, end_t, app_name=app_name,
                                   limit_mins=limit_mins, enabled=enabled, level=mode)
        return jsonify(sched), 201

    @flask_app.patch("/api/schedules/<int:schedule_id>")
    @protect_limits
    def update_schedule(schedule_id: int):
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        if "enabled" in body and not isinstance(body["enabled"], bool):
            return _error("'enabled' boolean required")
        start_t = None
        end_t = None
        days = None
        try:
            if "start_time" in body:
                start_t = str(body["start_time"]).strip()
                parse_hhmm(start_t)
            if "end_time" in body:
                end_t = str(body["end_time"]).strip()
                parse_hhmm(end_t)
            if "days_of_week" in body:
                days = validate_days_of_week(str(body["days_of_week"]))
        except ValueError as exc:
            return _error(str(exc), 400)
        if "enabled" not in body and start_t is None and end_t is None and days is None:
            return _error("Provide 'enabled', 'start_time', 'end_time', or 'days_of_week'")
        updated = db.update_schedule(
            schedule_id,
            enabled=body.get("enabled"),
            start_time=start_t,
            end_time=end_t,
            days_of_week=days,
        )
        if updated is None:
            return _error("Schedule not found", 404)
        return jsonify(updated)

    @flask_app.delete("/api/schedules/<int:schedule_id>")
    @protect_limits
    def remove_schedule(schedule_id: int):
        if not db.delete_schedule(schedule_id):
            return _error("Schedule not found", 404)
        return jsonify({"deleted": schedule_id})

    @flask_app.get("/api/category-limits")
    def list_category_limits():
        today_rows = db.get_today_usage()
        return jsonify(evaluate_category_limits(today_rows, db.get_category_limits()))

    @flask_app.post("/api/category-limits")
    @protect_limits
    def save_category_limit():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        cat = validate_category(body.get("category"))
        if not cat:
            return _error("Field 'category' is required")
        limit_mins = validate_int_range(body.get("limit_mins"), "limit_mins", 0, 1440)
        enabled = bool(body.get("enabled", True))
        existing = next((x for x in db.get_category_limits() if x["category"].casefold() == cat.casefold()), {})
        mode = body.get("level", existing.get("level", "notify"))
        if not isinstance(mode, str) or mode not in limit_policy.LEVELS:
            return _error("Level must be notify, wait or block")
        db.upsert_category_limit(cat, limit_mins, enabled, mode)
        return jsonify({"category": cat, "limit_mins": limit_mins, "enabled": enabled, "level": mode})

    @flask_app.delete("/api/category-limits/<path:category>")
    @protect_limits
    def remove_category_limit(category: str):
        cat = validate_category(category)
        if not cat or not db.delete_category_limit(cat):
            return _error("Category limit not found", 404)
        return jsonify({"deleted": cat})

    @flask_app.get("/api/category-rules")
    def list_category_rules():
        return jsonify(db.get_category_rules())

    @flask_app.post("/api/category-rules")
    @protect_limits
    def save_category_rule():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        pattern = validate_app_name(body.get("pattern"))
        cat = validate_category(body.get("category"))
        if not cat:
            return _error("Field 'category' is required")
        is_focus = bool(body.get("is_focus", False))
        db.upsert_category_rule(pattern, cat, is_focus=is_focus)
        return jsonify({"pattern": pattern.lower(), "category": cat, "is_focus": is_focus})

    @flask_app.delete("/api/category-rules/<int:rule_id>")
    @protect_limits
    def remove_category_rule(rule_id: int):
        if not db.delete_category_rule(rule_id):
            return _error("Category rule not found", 404)
        return jsonify({"deleted": rule_id})

    @flask_app.get("/api/apps/<path:app_name>/detail")
    def app_detail(app_name: str):
        cleaned = validate_app_name(app_name)
        days = validate_days(request.args.get("days"), default=14)
        return jsonify(db.get_app_detail(cleaned, days=days))

    @flask_app.post("/api/apps/<path:app_name>/metadata")
    @protect_limits
    def app_metadata(app_name: str):
        cleaned = validate_app_name(app_name)
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        disp = validate_app_name(body["display_name"]) if body.get("display_name") else None
        cat = validate_category(body["category"]) if body.get("category") else None
        mode = validate_enforcement_mode(body["enforcement_mode"]) if body.get("enforcement_mode") else None
        if mode:
            mode = limit_policy.level(mode)
        updated = db.update_app_metadata(cleaned, display_name=disp, category=cat, enforcement_mode=mode)
        return jsonify(updated)

    @flask_app.get("/api/diagnostics/download")
    def download_diagnostics():
        integrity = db.check_integrity()
        trk = _safe_tracker_health(cfg.tracking.tracker_stale_seconds)
        try:
            recent = db.get_recent_events(limit=20)
            schema_version = db.get_schema_version()
        except sqlite3.Error:
            recent, schema_version = [], None
        # Free-form event text can contain app names, paths, or other private data.
        safe_events = [{"event_type": e["event_type"] if e["event_type"] in {"alert", "enforcement"} else "other",
                        "level": e["level"] if e["level"] in {"info", "warn", "exceeded", "error"} else "other"}
                       for e in recent]
        bundle = {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "version": cfg.app.version,
            "schema_version": schema_version,
            "api": "healthy",
            "tracker": {"tracker": trk["tracker"] if trk["tracker"] in {"running", "stale", "unavailable", "stopped"} else "other",
                        "paused": bool(trk["paused"]), "heartbeat_age_seconds": trk["heartbeat_age_seconds"]},
            "database": {"integrity": {"ok": bool(integrity["ok"])}, "size_bytes": db.get_database_size()},
            "redacted": True,
            "recent_events": safe_events,
        }
        return Response(
            json.dumps(bundle, indent=2),
            mimetype="application/json; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="wellbeing-diagnostics-redacted.json"'},
        )

    @flask_app.get("/api/privacy/summary")
    def privacy_summary():
        return jsonify(
            {
                "collected_data": [
                    "Active application process name",
                    "Usage duration aggregated per day and clock hour",
                    "User-configured app limits, alerts, goals, focus sessions, and schedules",
                    "Quiz Gate attempts (app name, mode, topic, answers, score, timestamps)",
                ],
                "not_collected": [
                    "Keystrokes or clipboard content",
                    "Screenshots or screen recordings",
                    "Full URLs, page titles, or incognito browsing history",
                    "User accounts, emails, or telemetry analytics",
                ],
                "outbound_network": [
                    "Google News RSS (only after online quiz questions are enabled in Settings and a quiz is started)",
                    "Gemini API (only after online questions and Gemini are enabled in Settings and an API key is configured)",
                    "GitHub Releases API (only when manually checking for updates)",
                ],
                "retention_days": cfg.privacy.retention_days,
                "excluded_apps": db.get_user_setting("excluded_apps", []),
                "database_size_bytes": db.get_database_size(),
                "storage_scope": "Local device only (optional outbound calls listed below)",
            }
        )

    @flask_app.get("/api/privacy/export")
    def privacy_full_export():
        today_str = date.today().isoformat()
        bundle = db.export_all_user_data()
        return Response(
            json.dumps(bundle, indent=2),
            mimetype="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="wellbeing-full-export-{today_str}.json"'},
        )

    @flask_app.post("/api/privacy/delete-range")
    @protect_limits
    def privacy_delete_range():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return _error("JSON object required")
        start_str, end_str = validate_date_range(body.get("start"), body.get("end"))
        limit_policy.prepare_privacy_delete()
        counts = db.delete_usage_range(start_str, end_str)
        return jsonify({"start": start_str, "end": end_str, **counts,
                        "privacy_notice": "Today's counters for active limits are kept until midnight."})

    @flask_app.post("/api/privacy/delete-all")
    @protect_limits
    def privacy_delete_all():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or body.get("confirm") != "DELETE_ALL":
            return _error("Confirmation required: pass {\"confirm\": \"DELETE_ALL\"}")
        limit_policy.prepare_privacy_delete()
        counts = db.delete_all_history()
        return jsonify({"deleted": True, **counts,
                        "privacy_notice": "Today's counters for active limits are kept until midnight."})

    @flask_app.post("/api/privacy/backup")
    def privacy_backup():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_dir = RUNTIME_DIR / "backups"
        dest = db.backup_database(backup_dir / f"wellbeing-backup-{stamp}-{uuid.uuid4().hex}.db")
        return jsonify({"created": True, "verified": True, "filename": dest.name, "size_bytes": dest.stat().st_size})

    @flask_app.get("/api/privacy/backups")
    def privacy_backups():
        root = RUNTIME_DIR / "backups"
        if not root.is_dir():
            return jsonify([])
        files = []
        for entry in root.iterdir():
            if BACKUP_NAME.fullmatch(entry.name) and not entry.is_symlink() and entry.is_file():
                files.append({"filename": entry.name, "size_bytes": entry.stat().st_size})
        return jsonify(sorted(files, key=lambda f: f["filename"], reverse=True))

    @flask_app.get("/api/privacy/backups/<filename>")
    def download_backup(filename: str):
        path = _backup_path(filename)
        if not path.is_file():
            return _error("Backup not found", 404)
        try:
            db.validate_backup(path)
        except (ValueError, OSError, sqlite3.Error):
            return _error("Backup failed validation", 409)
        return send_file(path, as_attachment=True, download_name=filename, mimetype="application/octet-stream")

    # ── Safe Export (CSV / JSON) ──────────────────────────────────────────────

    @flask_app.get("/api/export")
    def export_data():
        fmt = (request.args.get("format") or "csv").lower()
        if fmt not in {"csv", "json"}:
            return _error("Query parameter 'format' must be 'csv' or 'json'")

        start_raw = request.args.get("start")
        end_raw = request.args.get("end")
        if start_raw and end_raw:
            start_str, end_str = validate_date_range(start_raw, end_raw)
            rows = db.get_usage_range(start_str, end_str)
            if fmt == "json":
                return jsonify({"start": start_str, "end": end_str, "rows": rows})
            csv_text = rows_to_safe_csv(
                ["Date", "App", "Category", "Seconds", "Minutes"],
                [[r["date"], r["app_name"], r["category"], r["seconds"], r["minutes"]] for r in rows],
            )
            filename = f"wellbeing-{start_str}-to-{end_str}.csv"
        else:
            today_str = date.today().isoformat()
            rows = db.get_today_usage()
            if fmt == "json":
                return jsonify({"date": today_str, "rows": rows})
            csv_text = rows_to_safe_csv(
                ["App", "Category", "Minutes", "Limit (min)", "Enabled", "Enforcement"],
                [
                    [
                        r["app_name"],
                        r["category"],
                        r["minutes"],
                        r["limit_mins"] if r["limit_mins"] is not None else "",
                        r["enabled"],
                        r["enforcement_mode"],
                    ]
                    for r in rows
                ],
            )
            filename = f"wellbeing-{today_str}.csv"

        return Response(
            csv_text,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ── Stats summary (fixes disabled-limit bug + >= boundary) ────────────────

    @flask_app.get("/api/stats")
    def stats():
        today_rows = db.get_today_usage()
        weekly_rows = db.get_daily_totals(7)
        alerts = db.get_today_alerts()
        goals = db.get_goals()

        total_today = sum(int(r["seconds"]) for r in today_rows)
        apps_today = len(today_rows)
        exceeded = [
            r
            for r in today_rows
            if r.get("enabled")
            and r.get("limit_mins")
            and int(r["limit_mins"]) > 0
            and int(r["seconds"]) >= int(r["limit_mins"]) * 60
        ]

        weekly_secs = [int(r["total_seconds"]) for r in weekly_rows]
        avg_daily = round(sum(weekly_secs) / len(weekly_secs), 0) if weekly_secs else 0
        daily_goal = goals.get("daily_screen_time", 300)

        return jsonify(
            {
                "today": {
                    "total_seconds": total_today,
                    "formatted": _fmt(total_today),
                    "apps_used": apps_today,
                    "limits_exceeded": len(exceeded),
                    "exceeded_apps": [r["app_name"] for r in exceeded],
                    "alerts_fired": len(alerts),
                    "focus_minutes": db.get_today_focus_minutes(),
                },
                "week": {
                    "avg_daily_seconds": avg_daily,
                    "avg_daily_fmt": _fmt(avg_daily),
                    "days_tracked": len(weekly_rows),
                    "streak_days": _compute_streak(weekly_rows, daily_goal),
                },
                "goals": goals,
            }
        )

    # ── Explicit Static Asset Allowlist ───────────────────────────────────────

    @flask_app.get("/")
    def index():
        if HTML_PATH.exists():
            return send_from_directory(str(HTML_PATH.parent), HTML_PATH.name)
        return _error("Dashboard file missing", 404)

    @flask_app.get("/assets/<path:filename>")
    def assets(filename: str):
        # Strictly prevent path traversal outside assets/
        target = (ASSETS_DIR / filename).resolve()
        if not ASSETS_DIR.exists() or not str(target).startswith(str(ASSETS_DIR.resolve())) or not target.is_file():
            return _error("Asset not found", 404)
        return send_from_directory(str(ASSETS_DIR), filename)

    return flask_app


# Default module-level app for convenience
app = create_app()


def main() -> None:
    cfg = load_config()
    db.init_db()
    host = cfg.server.host
    port = cfg.server.port
    server_app = create_app(expected_port=port)

    print(f"\n  Digital Wellbeing API running -> http://{host}:{port}")
    print(f"  Health endpoint               -> http://{host}:{port}/api/health\n")

    stop_file = RUNTIME_DIR / "stop"

    def watch_stop(close):
        while not stop_file.exists():
            time.sleep(0.25)
        server_app.config["WELLBEING_STOP_EVENT"].set()
        close()

    try:
        from waitress import create_server

        print("  Server engine: waitress (production WSGI)\n")
        server = create_server(server_app, host=host, port=port, threads=8)
        def close_waitress():
            server.close()
            server.task_dispatcher.shutdown(timeout=5)
        threading.Thread(target=watch_stop, args=(close_waitress,), daemon=True).start()
        server.run()
    except ImportError:
        from werkzeug.serving import make_server

        print("  Server engine: Flask threaded loopback\n")
        server = make_server(host, port, server_app, threaded=True)
        threading.Thread(target=watch_stop, args=(server.shutdown,), daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
