"""
tracker.py — Accurate Background App Usage Tracker
==================================================
Tracks active foreground application time using:
  - Real monotonic elapsed-time accounting (clamped across sleep/wake gaps)
  - Idle/AFK detection and Windows lock-screen exclusion
  - Exact (app_id, date, hour) buffering for accurate midnight rollovers
  - Consistent app normalization and user-defined display aliases
  - Manual pause support synced via SQLite runtime_state
  - Periodic tracker heartbeat for honest dashboard health status
  - Safe non-destructive limit enforcement (default: notify only)
  - UTF-8 rotating logs and graceful shutdown flush
"""

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import db
import limit_policy
from alerts import check_and_fire_alerts, notify
from config import (
    RUNTIME_DIR,
    display_app_name,
    load_config,
    normalize_app_id,
    setup_logging,
)
from enforcement import EnforcementDecision, request_graceful_close
from idle import clamp_elapsed_seconds, get_idle_seconds, is_session_locked
from services import (
    BreakReminderTracker,
    bedtime_notices,
    is_in_quiet_hours,
    scheduled_notices,
)

OS = platform.system()
log = setup_logging("tracker", log_file=RUNTIME_DIR / "tracker-app.log")


@dataclass(frozen=True)
class ActiveApp:
    name: str
    pid: int | None = None
    hwnd: int | None = None


@dataclass(frozen=True)
class PendingGracefulClose:
    pid: int
    hwnd: int | None
    deadline: float


_pending_graceful_close: PendingGracefulClose | None = None


def ensure_limit_overlay(process, retry_at: float, now: float, command: list[str]):
    """Restart a crashed overlay while a limit is active, with a retry delay."""
    if (process is None or process.poll() is not None) and now >= retry_at:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        return subprocess.Popen(command, creationflags=flags), now + 5
    return process, retry_at


# ── Active Window Detection (platform-specific) ───────────────────────────────


def get_active_app() -> str:
    return get_active_app_info().name


def get_active_app_info() -> ActiveApp:
    try:
        if OS == "Linux":
            return _linux_active()
        if OS == "Darwin":
            return _macos_active()
        if OS == "Windows":
            return _windows_active()
    except (OSError, ImportError, AttributeError, ValueError, subprocess.SubprocessError) as exc:
        log.debug("Window probe error: %s", exc)
    return ActiveApp("Unknown")


def _linux_active() -> ActiveApp:
    win_id = subprocess.check_output(
        ["xdotool", "getactivewindow"],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=2,
    ).strip()

    pid = None
    try:
        raw_pid = subprocess.check_output(
            ["xdotool", "getwindowpid", win_id],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        ).strip()
        pid = int(raw_pid) if raw_pid else None
    except (OSError, ValueError, subprocess.SubprocessError):
        pid = None

    if pid:
        psutil = None
        try:
            import psutil as _psutil  # type: ignore

            psutil = _psutil
        except ImportError:
            psutil = None
        if psutil is not None:
            try:
                return ActiveApp(psutil.Process(pid).name(), pid=pid)
            except (psutil.Error, OSError) as exc:
                # Process metadata may be unavailable. Window titles can contain private data.
                log.debug("Linux process lookup failed for pid=%s: %s", pid, exc)
    return ActiveApp("Unknown", pid=pid)


def _macos_active() -> ActiveApp:
    from AppKit import NSWorkspace  # type: ignore

    ws = NSWorkspace.sharedWorkspace()
    app = ws.frontmostApplication()
    if not app:
        return ActiveApp("Unknown")
    return ActiveApp(app.localizedName(), pid=app.processIdentifier())


def _windows_active() -> ActiveApp:
    import psutil  # type: ignore
    import win32gui  # type: ignore
    import win32process  # type: ignore

    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return ActiveApp("Unknown")
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    try:
        name = psutil.Process(pid).name()
        clean = name[:-4] if name.lower().endswith(".exe") else name
        return ActiveApp(clean, pid=pid, hwnd=hwnd)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return ActiveApp("Unknown", pid=pid, hwnd=hwnd)


# ── Date-Safe In-Memory Session Buffer ────────────────────────────────────────


class SessionBuffer:
    """
    Accumulates active seconds keyed by (display_name, iso_date, hour_0_to_23).
    Keying by exact date guarantees midnight rollovers attribute every second
    to the day it actually occurred.
    """

    def __init__(self, flush_interval: int = 10):
        self._data: dict[tuple[str, str, int], int] = {}
        self._flush_interval = max(1, int(flush_interval))
        self._last_flush: float = time.monotonic()
        self._history_generation: int | None = None

    def sync_history_generation(self, generation: int) -> bool:
        """Discard buffered data when history was deleted. Return whether it changed."""
        changed = self._history_generation is not None and self._history_generation != generation
        if changed:
            self._data.clear()
        self._history_generation = generation
        return changed

    def add(self, app_name: str, secs: int, when: datetime | None = None) -> None:
        if secs <= 0:
            return
        ts = when or datetime.now()
        day_str = ts.date().isoformat()
        hour = ts.hour
        key = (app_name, day_str, hour)
        self._data[key] = self._data.get(key, 0) + int(secs)

    def add_interval(self, app_name: str, secs: int, ending_at: datetime) -> None:
        """Allocate a sampled interval across local hour and date boundaries."""
        if secs <= 0:
            return
        ending_at = ending_at.replace(microsecond=0)
        cursor = ending_at - timedelta(seconds=secs)
        while cursor < ending_at:
            boundary = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            stop = min(boundary, ending_at)
            seconds = int((stop - cursor).total_seconds())
            self.add(app_name, seconds, when=cursor)
            cursor = stop

    def pending_seconds_for(self, app_name: str, day_str: str | None = None) -> int:
        target_id = normalize_app_id(app_name)
        target_day = day_str or datetime.now().date().isoformat()
        return sum(
            secs
            for (name, d, _h), secs in self._data.items()
            if normalize_app_id(name) == target_id and d == target_day
        )

    def due(self) -> bool:
        return (time.monotonic() - self._last_flush) >= self._flush_interval

    def has_data(self) -> bool:
        return bool(self._data)

    def flush(self) -> str | None:
        if not self._data:
            self._last_flush = time.monotonic()
            return None

        now_local = datetime.now().isoformat(timespec="seconds")
        now_utc = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")

        daily: dict[tuple[str, str], int] = {}
        hourly_rows: list[tuple[str, str, int, int]] = []
        for (app_name, day_str, hour), secs in self._data.items():
            daily[(app_name, day_str)] = daily.get((app_name, day_str), 0) + secs
            hourly_rows.append((app_name, day_str, hour, secs))

        with db.get_connection() as con:
            # Serialize the generation check with privacy deletion and the writes.
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT value FROM runtime_state WHERE key = 'history_generation'").fetchone()
            generation = int(row[0] or 0) if row else 0
            if self._history_generation is not None and generation != self._history_generation:
                self._data.clear()
                self._history_generation = generation
                self._last_flush = time.monotonic()
                return None
            con.executemany(
                """
                INSERT INTO usage (app_name, date, seconds, last_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(app_name, date) DO UPDATE SET
                    seconds   = seconds + excluded.seconds,
                    last_seen = excluded.last_seen
                """,
                [(app, day, secs, now_local) for (app, day), secs in daily.items()],
            )
            con.executemany(
                """
                INSERT INTO usage_hourly (app_name, date, hour, seconds)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(app_name, date, hour) DO UPDATE SET
                    seconds = seconds + excluded.seconds
                """,
                hourly_rows,
            )

        log.debug("DB flush: %d app-day entries", len(daily))
        self._data.clear()
        self._last_flush = time.monotonic()
        return now_utc


# ── Safe Enforcement Dispatch ─────────────────────────────────────────────────

_last_notice_at: dict[str, float] = {}
ENFORCEMENT_NOTICE_COOLDOWN = 60.0


def _apply_enforcement(active: ActiveApp, app_display: str, decision, cfg) -> None:
    global _pending_graceful_close
    if decision.action == "none":
        return

    now = time.monotonic()
    app_id = normalize_app_id(app_display)
    last = _last_notice_at.get(app_id, float("-inf"))
    if now - last >= ENFORCEMENT_NOTICE_COOLDOWN:
        log.info(
            "Enforcement [%s] for %s (used=%ds / limit=%ds)",
            decision.action,
            app_display,
            decision.used_seconds,
            decision.limit_seconds,
        )
        if decision.action == "focus_block":
            notify(app_display, "warn", f"Focus reminder - {app_display}",
                   "This app is on your distraction list or has a focus reminder limit.",
                   send_os=cfg.notifications.enabled)
        elif decision.action == "notify":
            notify(app_display, "exceeded", f"{app_display} - Limit reached",
                   "You have reached your daily limit.", send_os=cfg.notifications.enabled)
        else:
            db.publish_event(
                event_type="enforcement",
                app_name=app_display,
                level="exceeded",
                title=f"{app_display} - Limit reached",
                body=f"Enforcement mode: {decision.action.replace('_', ' ')}",
                payload={"action": decision.action, "pct": decision.pct},
            )
        _last_notice_at[app_id] = now

    if decision.action == "graceful_close" and now - last >= ENFORCEMENT_NOTICE_COOLDOWN and active.pid is not None:
        # Keep polling while the user has a short chance to switch away.
        _pending_graceful_close = PendingGracefulClose(
            pid=active.pid,
            hwnd=active.hwnd,
            deadline=now + min(max(0, decision.grace_seconds), 10),
        )


def _process_pending_graceful_close(active: ActiveApp | None) -> None:
    """Close only the same foreground window after its non-blocking grace deadline."""
    global _pending_graceful_close
    pending = _pending_graceful_close
    if pending is None:
        return
    if (
        active is None
        or active.pid != pending.pid
        or (pending.hwnd is not None and active.hwnd != pending.hwnd)
    ):
        _pending_graceful_close = None
        return
    if time.monotonic() >= pending.deadline:
        _pending_graceful_close = None
        request_graceful_close(active.pid, active.hwnd)


# ── Main Loop ─────────────────────────────────────────────────────────────────


def run() -> None:
    global _pending_graceful_close
    cfg = load_config()
    db.init_db()
    _pending_graceful_close = None

    if cfg.privacy.retention_days > 0:
        pruned = db.prune_old_data(cfg.privacy.retention_days)
        if any(pruned.values()):
            log.info("Retention cleanup removed old rows: %s", pruned)
    last_prune_day = datetime.now().date()

    poll_interval = cfg.tracking.poll_interval
    flush_interval = cfg.tracking.flush_interval
    idle_timeout_secs = cfg.tracking.idle_timeout_minutes * 60
    max_delta = cfg.tracking.max_poll_delta_seconds
    heartbeat_interval = cfg.tracking.heartbeat_interval
    excluded = set(cfg.tracking.excluded_apps)
    aliases = dict(cfg.tracking.aliases)

    log.info(
        "Tracker started | OS=%s | poll=%ds | flush=%ds | idle=%dm | mode=%s",
        OS,
        poll_interval,
        flush_interval,
        cfg.tracking.idle_timeout_minutes,
        cfg.enforcement.default_mode,
    )

    buf = SessionBuffer(flush_interval=flush_interval)
    break_tracker = BreakReminderTracker()
    running = True
    my_pid = os.getpid()

    def _stop(sig, _frame):
        nonlocal running
        log.info("Signal %s received - shutting down cleanly", sig)
        running = False

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    last_app = ""
    last_tick = time.monotonic()
    last_heartbeat = 0.0
    last_flush_utc: str | None = None
    overlay = None
    overlay_request = None
    overlay_retry = 0.0
    close_target = None

    db.record_heartbeat(status="active", pid=my_pid)
    buf.sync_history_generation(db.get_history_generation())

    while running and not (RUNTIME_DIR / "stop").exists():
        next_poll = time.monotonic() + poll_interval
        while running and not (RUNTIME_DIR / "stop").exists():
            remaining = next_poll - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(remaining, 0.25))
        if not running or (RUNTIME_DIR / "stop").exists():
            break
        now_mono = time.monotonic()
        today = datetime.now().date()
        if today != last_prune_day and cfg.privacy.retention_days > 0:
            pruned = db.prune_old_data(cfg.privacy.retention_days)
            if any(pruned.values()):
                log.info("Retention cleanup removed old rows: %s", pruned)
            last_prune_day = today
        elapsed = clamp_elapsed_seconds(now_mono - last_tick, max_delta)
        last_tick = now_mono
        if overlay is not None and overlay_request:
            foreground = get_active_app_info()
            overlay_pid = db.get_runtime_state("limit_overlay_pid")
            if foreground.pid in {overlay.pid, int(overlay_pid) if overlay_pid else overlay.pid}:
                db.set_runtime_state("limit_overlay_request", json.dumps({**overlay_request, "updated": time.time()}))
                continue
        if buf.sync_history_generation(db.get_history_generation()):
            # The preceding sample may overlap a deletion request.
            elapsed = 0

        # Dynamic user exclusions / pause state
        pause_state = db.get_pause_state()
        user_excluded = db.get_user_setting("excluded_apps", [])
        excluded_all = excluded | {normalize_app_id(x) for x in user_excluded if isinstance(x, str)}

        status = "active"
        if pause_state["paused"]:
            status = "paused"
        elif is_session_locked():
            status = "locked"
        elif idle_timeout_secs > 0 and get_idle_seconds() >= idle_timeout_secs:
            status = "idle"

        if status == "paused" and not is_session_locked() and (
            idle_timeout_secs <= 0 or get_idle_seconds() < idle_timeout_secs
        ):
            paused_app = get_active_app_info().name
            if limit_policy.is_limited(paused_app) and not limit_policy.excluded_from_limits(paused_app, excluded_all):
                status = "paused_limited"

        if status not in {"active", "paused_limited"}:
            if overlay_request is not None:
                db.set_runtime_state("limit_overlay_request", None)
                overlay_request = None
            _process_pending_graceful_close(None)
            break_tracker.reset()
            if buf.has_data():
                flushed = buf.flush()
                if flushed:
                    last_flush_utc = flushed
                check_and_fire_alerts()
            if now_mono - last_heartbeat >= heartbeat_interval:
                db.record_heartbeat(status=status, pid=my_pid, last_flush_at=last_flush_utc)
                last_heartbeat = now_mono
            if status != last_app:
                log.info("Tracking state: %s", status)
                last_app = status
            continue

        active = get_active_app_info()
        raw_name = active.name[:-4] if active.name.lower().endswith(".exe") else active.name
        app_id = normalize_app_id(raw_name)
        app_display = display_app_name(raw_name, aliases)
        from desktop_identity import is_own_window

        own_window = is_own_window(active.pid)

        if app_display != last_app:
            log.info("Active app: %s", app_display)
            last_app = app_display

        if not own_window and status == "active" and app_id not in excluded_all and elapsed > 0:
            buf.add_interval(raw_name, elapsed, datetime.now())
        if not own_window and elapsed and not limit_policy.excluded_from_limits(raw_name, excluded_all) and (
            (status == "active" and app_id not in excluded_all) or limit_policy.is_limited(raw_name)
        ):
            limit_policy.record_seconds(raw_name, elapsed, datetime.now())

        decisions = [] if own_window or app_id in cfg.enforcement.protected_apps else limit_policy.decisions_for(raw_name)
        decision = max(decisions, key=lambda d: limit_policy.LEVELS[d["level"]], default=None)
        if decision and decision["level"] in {"wait", "block"}:
            overlay_request = {"scope": decision["scope"], "target": decision["target"],
                               "level": decision["level"], "hwnd": active.hwnd,
                               "app": app_display, "app_id": app_id, "parent": my_pid, "updated": time.time()}
            db.set_runtime_state("limit_overlay_request", json.dumps(overlay_request))
            command = [sys.executable, "run-overlay"] if getattr(sys, "frozen", False) else [
                sys.executable, str(Path(__file__).with_name("limit_overlay.py"))]
            try:
                overlay, overlay_retry = ensure_limit_overlay(overlay, overlay_retry, now_mono, command)
            except OSError:
                overlay_retry = now_mono + 5
                log.exception("Could not open the limit window")
                notify(app_display, "warn", "Limit reached", "The limit window could not open.",
                       send_os=cfg.notifications.enabled)
            if decision["level"] == "block" and decision["close_opt_in"] and active.pid:
                target = (active.pid, active.hwnd)
                if close_target != target:
                    close_target = target
                    _pending_graceful_close = PendingGracefulClose(
                        active.pid, active.hwnd, time.monotonic() + min(cfg.enforcement.grace_seconds, 10))
            else:
                close_target = None
                _process_pending_graceful_close(None)
            _process_pending_graceful_close(active)
        else:
            close_target = None
            if overlay_request is not None:
                db.set_runtime_state("limit_overlay_request", None)
                overlay_request = None
            _process_pending_graceful_close(None)
            if decision:
                _apply_enforcement(active, app_display, EnforcementDecision("notify", "limit_reached"), cfg)
            else:
                focus = db.get_active_focus_session()
                distractors = {normalize_app_id(x) for x in db.get_user_setting("focus_distractors", [])
                               if isinstance(x, str)}
                if (not own_window and focus and not focus["paused_at"] and focus["mode"] in {"pomodoro", "deep_work", "custom"}
                        and app_id in distractors):
                    _apply_enforcement(active, app_display, EnforcementDecision("focus_block", "focus_active"), cfg)

        # Evaluate break reminders respecting quiet hours & user settings
        schedules = db.get_schedules()
        quiet = is_in_quiet_hours(schedules)
        for notice in scheduled_notices(schedules):
            if db.claim_schedule_notice(notice["id"], notice["occurrence"]):
                notify("Wellbeing", "info", notice["title"], notice["body"], send_os=cfg.notifications.enabled)
        for notice in bedtime_notices(schedules):
            if db.claim_schedule_notice(notice["id"], notice["occurrence"]):
                notify("Wellbeing", "info", notice["title"], notice["body"], send_os=cfg.notifications.enabled)
        break_cfg = db.get_user_setting("break_reminders", None)
        if isinstance(break_cfg, dict):
            break_tracker.update_config(break_cfg)
        for rem in break_tracker.tick(elapsed, quiet_hours=quiet):
            notify(
                app_name="Wellbeing",
                level="warn",
                title=rem["title"],
                body=rem["body"],
                send_os=cfg.notifications.enabled,
            )

        # Flush periodically and evaluate alerts + safe enforcement
        if buf.due():
            flushed = buf.flush()
            if flushed:
                last_flush_utc = flushed
            check_and_fire_alerts()

        if now_mono - last_heartbeat >= heartbeat_interval:
            db.record_heartbeat(status="active", pid=my_pid, last_flush_at=last_flush_utc)
            last_heartbeat = now_mono

    db.set_runtime_state("limit_overlay_request", None)
    log.info("Final flush before exit...")
    last_flush_utc = buf.flush() or last_flush_utc
    db.record_heartbeat(status="stopped", pid=my_pid, last_flush_at=last_flush_utc)
    log.info("Tracker stopped.")


if __name__ == "__main__":
    run()
