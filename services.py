"""
services.py — Schedules, Break Reminders, Category Limits & Analytics Helpers
=============================================================================
Pure, testable business logic shared by tracker.py and api.py.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from config import normalize_app_id

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
VALID_SCHEDULE_TYPES = frozenset(
    {"work_focus", "break", "wind_down", "weekday_limit", "weekend_limit", "custom"}
)


def parse_hhmm(raw: str) -> int:
    """Convert 'HH:MM' (24h) into minutes since midnight (0..1439)."""
    text = (raw or "").strip()
    m = _TIME_RE.match(text)
    if not m:
        raise ValueError(f"Invalid time '{raw}', expected HH:MM (24-hour)")
    return int(m.group(1)) * 60 + int(m.group(2))


def validate_days_of_week(raw: str) -> str:
    parts = [p.strip().lower()[:3] for p in (raw or "").split(",") if p.strip()]
    if not parts:
        raise ValueError("At least one weekday is required")
    invalid = [p for p in parts if p not in DAY_NAMES]
    if invalid:
        raise ValueError(f"Invalid weekday token(s): {invalid}")
    ordered = [d for d in DAY_NAMES if d in set(parts)]
    return ",".join(ordered)


def is_time_in_window(current_mins: int, start_mins: int, end_mins: int) -> bool:
    """Check whether current_mins lies within [start_mins, end_mins), supporting overnight wrap."""
    if start_mins == end_mins:
        return True
    if start_mins < end_mins:
        return start_mins <= current_mins < end_mins
    # Overnight window, e.g. 22:30 -> 07:00
    return current_mins >= start_mins or current_mins < end_mins


def is_schedule_active(schedule: dict[str, Any], now: datetime | None = None) -> bool:
    return schedule_occurrence_date(schedule, now) is not None


def schedule_occurrence_date(schedule: dict[str, Any], now: datetime | None = None) -> date | None:
    """Return the local start date of the active window, including overnight tails."""
    if not schedule.get("enabled"):
        return None
    dt = now or datetime.now()
    days = {d.strip().lower()[:3] for d in str(schedule.get("days_of_week") or "").split(",") if d.strip()}
    try:
        start_m = parse_hhmm(str(schedule.get("start_time", "00:00")))
        end_m = parse_hhmm(str(schedule.get("end_time", "00:00")))
    except ValueError:
        return None
    cur_m = dt.hour * 60 + dt.minute
    if not is_time_in_window(cur_m, start_m, end_m):
        return None
    start_day = dt.date()
    if start_m > end_m and cur_m < end_m:
        start_day -= timedelta(days=1)
    if DAY_NAMES[start_day.weekday()] not in days:
        return None
    kind = schedule.get("schedule_type")
    if kind == "weekday_limit" and start_day.weekday() >= 5:
        return None
    if kind == "weekend_limit" and start_day.weekday() < 5:
        return None
    return start_day


def get_active_schedules(schedules: list[dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
    dt = now or datetime.now()
    return [s for s in schedules if is_schedule_active(s, dt)]


def is_in_quiet_hours(schedules: list[dict[str, Any]], now: datetime | None = None) -> bool:
    dt = now or datetime.now()
    return any(
        s.get("schedule_type") == "wind_down" and is_schedule_active(s, dt)
        for s in schedules
    )


def scheduled_notices(schedules: list[dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
    """Describe active focus and break windows for the tracker to announce once."""
    dt = now or datetime.now()
    if is_in_quiet_hours(schedules, dt):
        return []
    messages = {
        "work_focus": ("Focus window", "Your scheduled focus window is active. Start a focus timer when ready."),
        "break": ("Break window", "Your scheduled break window is active. Take a screen break if you can."),
    }
    notices = []
    for schedule in schedules:
        message = messages.get(schedule.get("schedule_type"))
        occurrence = schedule_occurrence_date(schedule, dt)
        if message and occurrence:
            notices.append({"id": schedule["id"], "occurrence": occurrence.isoformat(),
                            "title": f"{message[0]} - {schedule['name']}", "body": message[1]})
    return notices


def bedtime_notices(schedules: list[dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
    """Describe active wind_down windows for a single nightly start reminder."""
    dt = now or datetime.now()
    notices = []
    for schedule in schedules:
        if schedule.get("schedule_type") != "wind_down":
            continue
        occurrence = schedule_occurrence_date(schedule, dt)
        if occurrence:
            end_time = str(schedule.get("end_time") or "07:00")
            notices.append(
                {
                    "id": schedule["id"],
                    "occurrence": occurrence.isoformat(),
                    "title": f"Bedtime started - {schedule['name']}",
                    "body": f"Quiet hours active until {end_time}. Non-urgent reminders are paused.",
                }
            )
    return notices


def get_scheduled_limit_override(
    app_name: str,
    schedules: list[dict[str, Any]],
    now: datetime | None = None,
) -> int | None:
    """
    If an enabled weekday_limit or weekend_limit schedule matches this app and day,
    return its override limit_mins.
    """
    dt = now or datetime.now()
    app_id = normalize_app_id(app_name)
    for s in schedules:
        if not s.get("enabled"):
            continue
        if s.get("schedule_type") not in {"weekday_limit", "weekend_limit"}:
            continue
        if not s.get("app_id") or normalize_app_id(s["app_id"]) != app_id:
            continue
        if s.get("limit_mins") is None or int(s["limit_mins"]) < 0:
            continue
        if is_schedule_active(s, dt):
            return int(s["limit_mins"])
    return None


class BreakReminderTracker:
    """
    Tracks continuous active screen time and emits gentle break nudges:
      - Eye rest (20-20-20 rule, default every 20 min)
      - Stretch reminder (default every 45 min)
      - Hydration reminder (default every 60 min)
    Resets cleanly when the user goes idle/locked/paused or during quiet hours.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        eye_rest_mins: int = 20,
        stretch_mins: int = 45,
        hydration_mins: int = 60,
    ):
        self.enabled = bool(enabled)
        self.eye_rest_mins = max(0, int(eye_rest_mins))
        self.stretch_mins = max(0, int(stretch_mins))
        self.hydration_mins = max(0, int(hydration_mins))
        self._since_fired: dict[str, float] = {}

    def update_config(self, cfg: dict[str, Any]) -> None:
        previous = (self.enabled, self.eye_rest_mins, self.stretch_mins, self.hydration_mins)
        self.enabled = bool(cfg.get("enabled", self.enabled))
        self.eye_rest_mins = max(0, int(cfg.get("eye_rest_mins", self.eye_rest_mins)))
        self.stretch_mins = max(0, int(cfg.get("stretch_mins", self.stretch_mins)))
        self.hydration_mins = max(0, int(cfg.get("hydration_mins", self.hydration_mins)))
        if previous != (self.enabled, self.eye_rest_mins, self.stretch_mins, self.hydration_mins):
            self.reset()

    def reset(self) -> None:
        self._since_fired.clear()

    def tick(self, elapsed_secs: float, *, quiet_hours: bool = False, now_mono: float | None = None) -> list[dict[str, str]]:
        if not self.enabled or quiet_hours or elapsed_secs <= 0:
            if not self.enabled or quiet_hours:
                self.reset()
            return []
        reminders: list[dict[str, str]] = []

        checks = (
            (
                "eye_rest",
                self.eye_rest_mins,
                "Eye rest break (20-20-20)",
                "Look 20 feet away for 20 seconds to reduce eye strain.",
            ),
            (
                "stretch",
                self.stretch_mins,
                "Time to stretch",
                "Stand up and stretch your neck and shoulders for a minute.",
            ),
            (
                "hydration",
                self.hydration_mins,
                "Hydration check",
                "Take a quick sip of water.",
            ),
        )

        for key, interval_mins, title, body in checks:
            if interval_mins <= 0:
                continue
            interval_secs = interval_mins * 60.0
            accumulated = self._since_fired.get(key, 0.0) + float(elapsed_secs)
            if accumulated >= interval_secs:
                reminders.append({"kind": key, "title": title, "body": body})
                accumulated %= interval_secs
            self._since_fired[key] = accumulated

        return reminders


def evaluate_category_limits(
    today_usage: list[dict[str, Any]],
    category_limits: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute today's usage and violation state for each configured category limit."""
    totals: dict[str, int] = {}
    for row in today_usage:
        cat = str(row.get("category") or "Other")
        totals[cat.lower()] = totals.get(cat.lower(), 0) + int(row.get("seconds") or 0)

    out: list[dict[str, Any]] = []
    for cl in category_limits:
        cat = cl["category"]
        limit_mins = int(cl["limit_mins"])
        enabled = bool(cl["enabled"])
        used_secs = totals.get(cat.lower(), 0)
        pct = 0.0
        over = False
        if enabled and limit_mins > 0:
            limit_secs = limit_mins * 60
            pct = round((used_secs / limit_secs) * 100.0, 1)
            over = used_secs >= limit_secs
        out.append(
            {
                "category": cat,
                "limit_mins": limit_mins,
                "enabled": enabled,
                "level": cl.get("level", "notify"),
                "used_seconds": used_secs,
                "used_minutes": round(used_secs / 60.0, 1),
                "pct": pct,
                "over_limit": over,
            }
        )
    return out


def compute_period_comparison(current_total_secs: int, previous_total_secs: int) -> dict[str, Any]:
    """Compare current date window against the preceding equal-length window."""
    if previous_total_secs <= 0:
        return {
            "current_seconds": int(current_total_secs),
            "previous_seconds": int(previous_total_secs),
            "delta_pct": None,
            "direction": "insufficient_data",
        }
    delta_pct = round(((current_total_secs - previous_total_secs) / previous_total_secs) * 100.0, 1)
    direction = "down" if delta_pct < -1 else "up" if delta_pct > 1 else "flat"
    return {
        "current_seconds": int(current_total_secs),
        "previous_seconds": int(previous_total_secs),
        "delta_pct": delta_pct,
        "direction": direction,
    }


def previous_window(start_str: str, end_str: str) -> tuple[str, str]:
    s = date.fromisoformat(start_str)
    e = date.fromisoformat(end_str)
    span = (e - s).days + 1
    prev_end = s - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span - 1)
    return prev_start.isoformat(), prev_end.isoformat()


_PATH_REDACT_RE = re.compile(r"([A-Za-z]:\\[^\s\"']+|/(?:Users|home|var|etc)/[^\s\"']+)")


def redact_sensitive_text(text: str) -> str:
    """Redact local filesystem paths and emails before exporting diagnostics bundles."""
    cleaned = _PATH_REDACT_RE.sub("<redacted-path>", text or "")
    cleaned = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<redacted-email>", cleaned)
    return cleaned
