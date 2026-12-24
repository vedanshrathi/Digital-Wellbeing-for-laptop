"""
alerts.py — OS + Cross-Process Browser Notification Engine
==========================================================
Fires notifications at configurable thresholds (default 80% warn, 95% reminder,
100% exceeded) and publishes events into SQLite so api.py's SSE stream pushes
them reliably across separate OS processes.

Each (app_id, date, level) pair fires at most once (atomic DB uniqueness).
"""

from __future__ import annotations

import logging
import platform
import sqlite3
import subprocess
import threading
import time

from config import load_config
from db import get_all_limits, get_today_usage, log_alert, publish_event

log = logging.getLogger("alerts")
OS = platform.system()


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _windows_balloon(title: str, body: str) -> None:
    """Show a native Windows notification-area balloon using the existing pywin32 dependency."""
    try:
        import pywintypes  # type: ignore
        import win32api  # type: ignore
        import win32con  # type: ignore
        import win32gui  # type: ignore
    except ImportError as exc:
        log.debug("Windows notification backend missing: %s", exc)
        return

    def show() -> None:
        hwnd = None
        class_name = f"DigitalWellbeingNotification{threading.get_ident()}"
        instance = win32api.GetModuleHandle(None)
        try:
            window_class = win32gui.WNDCLASS()
            window_class.hInstance = instance
            window_class.lpszClassName = class_name
            window_class.lpfnWndProc = win32gui.DefWindowProc
            class_atom = win32gui.RegisterClass(window_class)
            hwnd = win32gui.CreateWindow(class_atom, class_name, 0, 0, 0, 0, 0, 0, 0, instance, None)
            icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
            base_data = (hwnd, 1, win32gui.NIF_ICON, 0, icon, "Digital Wellbeing")
            if not win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, base_data):
                return
            info_data = (
                hwnd,
                1,
                win32gui.NIF_INFO,
                0,
                icon,
                "Digital Wellbeing",
                body[:255],
                7000,
                title[:63],
                win32gui.NIIF_INFO,
            )
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, info_data)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                win32gui.PumpWaitingMessages()
                time.sleep(0.1)
        except (OSError, RuntimeError, AttributeError, pywintypes.error) as exc:
            log.debug("Windows notification failed: %s", exc)
        finally:
            if hwnd:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (hwnd, 1))
                    win32gui.DestroyWindow(hwnd)
                    win32gui.UnregisterClass(class_name, instance)
                except (OSError, RuntimeError, AttributeError, pywintypes.error):
                    pass

    threading.Thread(target=show, name="wellbeing-notification", daemon=True).start()


def _os_notify(title: str, body: str) -> None:
    """Send a native OS desktop notification without crashing if backend is absent."""
    try:
        if OS == "Linux":
            subprocess.run(
                ["notify-send", "--urgency=normal", "--icon=dialog-warning", title, body],
                check=False,
                timeout=5,
            )
        elif OS == "Darwin":
            safe_title = _escape_applescript(title)
            safe_body = _escape_applescript(body)
            script = f'display notification "{safe_body}" with title "{safe_title}" sound name "Ping"'
            subprocess.run(["osascript", "-e", script], check=False, timeout=5)
        elif OS == "Windows":
            _windows_balloon(title, body)
        else:
            log.debug("OS notifications not supported on %s", OS)
    except FileNotFoundError as exc:
        log.debug("Notification backend missing: %s", exc)
    except (OSError, RuntimeError, ImportError, AttributeError, subprocess.SubprocessError) as exc:
        log.warning("OS notification failed: %s", exc)


def _browser_notify(app_name: str, level: str, title: str, body: str) -> None:
    """Publish alert event to SQLite so api.py pushes it to all open SSE clients."""
    try:
        publish_event(
            event_type="alert",
            app_name=app_name,
            level=level,
            title=title,
            body=body,
        )
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        log.warning("Failed to publish alert event to DB: %s", exc)


def notify(app_name: str, level: str, title: str, body: str, send_os: bool = True) -> None:
    """Fire OS notification (optional) and always publish browser SSE event."""
    if send_os:
        _os_notify(title, body)
    _browser_notify(app_name, level, title, body)


def check_and_fire_alerts() -> list[dict[str, str]]:
    """
    Compare today's normalized usage against each enabled app limit.
    Fires atomically at warning (80%), reminder (95%), and exceeded (100%) using >= checks.
    Returns list of newly fired alert dicts (useful for tests/logging).
    """
    cfg = load_config()
    warn_pct = cfg.notifications.warning_threshold
    rem_pct = cfg.notifications.reminder_threshold
    os_enabled = cfg.notifications.enabled

    usage_by_id = {row["app_id"]: row for row in get_today_usage()}
    limits = get_all_limits()
    fired: list[dict[str, str]] = []

    for lim in limits:
        app_id = lim["app_id"]
        app_name = lim["app_name"]
        limit_mins = lim["limit_mins"]
        enabled = bool(lim["enabled"])

        if not enabled or limit_mins <= 0:
            continue

        row = usage_by_id.get(app_id)
        if not row:
            continue

        used_seconds = int(row["seconds"])
        limit_seconds = int(limit_mins) * 60
        pct = (used_seconds / limit_seconds) * 100.0
        used_str = f"{used_seconds // 60} min"
        limit_str = f"{limit_mins} min"

        if pct >= 100.0:
            level = "exceeded"
            title = f"{app_name} - Time limit reached"
            body = f"You've used {used_str} of your {limit_str} daily limit."
        elif pct >= rem_pct:
            remaining = max(0, (limit_seconds - used_seconds) // 60)
            level = "reminder"
            title = f"{app_name} - {int(pct)}% of daily limit"
            body = f"Almost there: {remaining} min remaining out of {limit_str}."
        elif pct >= warn_pct:
            remaining = max(0, (limit_seconds - used_seconds) // 60)
            level = "warn"
            title = f"{app_name} - {int(pct)}% of daily limit"
            body = f"{remaining} min remaining out of {limit_str}."
        else:
            continue

        if log_alert(app_name, level, title=title, body=body):
            notify(app_name, level, title, body, send_os=os_enabled)
            log.info("ALERT %s: %s used=%s limit=%s", level, app_name, used_str, limit_str)
            fired.append({"app_name": app_name, "level": level, "title": title, "body": body})

    return fired
