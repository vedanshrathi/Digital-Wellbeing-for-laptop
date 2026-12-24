"""
enforcement.py — Safe App Limit Enforcement Engine
==================================================
Replaces destructive process-name termination with explicit, user-controlled
enforcement modes. Defaults to non-destructive notifications ('notify').
"""

from __future__ import annotations

import logging
import os
import platform
from dataclasses import dataclass
from datetime import datetime, timezone

from config import VALID_ENFORCEMENT_MODES, normalize_app_id

log = logging.getLogger("enforcement")
OS = platform.system()


@dataclass(frozen=True)
class EnforcementDecision:
    action: str  # "none" | "notify" | "gentle_reminder" | "snooze_prompt" | "focus_block" | "graceful_close"
    reason: str
    used_seconds: int = 0
    limit_seconds: int = 0
    pct: float = 0.0
    grace_seconds: int = 0


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def evaluate_limit(
    app_name: str,
    used_seconds: int,
    limit_mins: int | None,
    enabled: bool,
    mode: str = "notify",
    *,
    protected_apps: tuple[str, ...] | set[str] | frozenset[str] = (),
    pending_seconds: int = 0,
    snoozed_until: str | None = None,
    override_until: str | None = None,
    temp_limit_mins: int | None = None,
    grace_seconds: int = 5,
    focus_blocked: bool = False,
    now_utc: datetime | None = None,
) -> EnforcementDecision:
    """
    Pure decision function for whether and how to enforce a limit.
    Uses consistent >= threshold comparison at 100%.
    """
    now = now_utc or datetime.now(timezone.utc)
    app_id = normalize_app_id(app_name)
    protected_set = {normalize_app_id(x) for x in protected_apps}

    if app_id in protected_set:
        return EnforcementDecision("none", "protected_app")

    if _parse_iso_utc(override_until) and _parse_iso_utc(override_until) > now:
        return EnforcementDecision("none", "emergency_override")

    if _parse_iso_utc(snoozed_until) and _parse_iso_utc(snoozed_until) > now:
        return EnforcementDecision("none", "snoozed")

    if focus_blocked:
        return EnforcementDecision("focus_block", "focus_session_active", used_seconds=used_seconds)

    effective_limit_mins = temp_limit_mins if (temp_limit_mins and temp_limit_mins > 0) else limit_mins
    if not enabled or not effective_limit_mins or effective_limit_mins <= 0:
        return EnforcementDecision("none", "limit_disabled")

    total_used = max(0, int(used_seconds)) + max(0, int(pending_seconds))
    limit_seconds = int(effective_limit_mins) * 60
    pct = round((total_used / limit_seconds) * 100.0, 1) if limit_seconds > 0 else 0.0

    if total_used < limit_seconds:
        return EnforcementDecision("none", "under_limit", total_used, limit_seconds, pct)

    safe_mode = mode if mode in VALID_ENFORCEMENT_MODES else "notify"
    if safe_mode == "notify":
        return EnforcementDecision("notify", "limit_reached", total_used, limit_seconds, pct)
    if safe_mode == "gentle_reminder":
        return EnforcementDecision("gentle_reminder", "limit_reached", total_used, limit_seconds, pct)
    if safe_mode == "snooze":
        return EnforcementDecision("snooze_prompt", "limit_reached", total_used, limit_seconds, pct)
    if safe_mode == "focus_restriction":
        return EnforcementDecision("focus_block", "limit_reached", total_used, limit_seconds, pct)
    if safe_mode == "graceful_close":
        return EnforcementDecision(
            "graceful_close",
            "limit_reached",
            total_used,
            limit_seconds,
            pct,
            grace_seconds=max(0, int(grace_seconds)),
        )
    return EnforcementDecision("notify", "limit_reached", total_used, limit_seconds, pct)


def request_graceful_close(pid: int | None, hwnd: int | None = None) -> bool:
    """
    Request polite closure of a SINGLE foreground window only.
    Never calls proc.terminate() or kills sibling processes, preserving save prompts.
    Returns True if a close message was successfully posted.
    """
    if pid is None or pid == os.getpid():
        return False

    try:
        if OS == "Windows":
            import pywintypes  # type: ignore
            import win32con  # type: ignore
            import win32gui  # type: ignore
            import win32process  # type: ignore

            try:
                target_hwnd = hwnd or win32gui.GetForegroundWindow()
                if not target_hwnd or win32gui.GetForegroundWindow() != target_hwnd:
                    return False
                _, fg_pid = win32process.GetWindowThreadProcessId(target_hwnd)
                if fg_pid != pid:
                    return False
                win32gui.PostMessage(target_hwnd, win32con.WM_CLOSE, 0, 0)
                log.info("Sent graceful WM_CLOSE to foreground hwnd=%s pid=%s", target_hwnd, pid)
                return True
            except pywintypes.error as exc:
                log.warning("Graceful close Win32 error for pid=%s: %s", pid, exc)
                return False

        # A process signal cannot guarantee a save prompt or target one window.
        log.info("Window close is unavailable on %s; using notification only", OS)
    except (OSError, RuntimeError, ImportError, AttributeError, ValueError) as exc:
        log.warning("Graceful close request failed for pid=%s: %s", pid, exc)
    return False
