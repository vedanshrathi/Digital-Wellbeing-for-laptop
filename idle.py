"""
idle.py — Idle, Lock-Screen, and Sleep/Wake Helpers
===================================================
Detects user inactivity and locked desktop state so tracking accurately
reflects real active screen time without counting AFK or suspended periods.
"""

from __future__ import annotations

import logging
import platform
import subprocess

log = logging.getLogger("idle")
OS = platform.system()


def get_idle_seconds() -> float:
    """
    Return seconds since the last keyboard/mouse input event.
    Falls back to 0.0 (assume active) if unsupported or on error.
    """
    try:
        if OS == "Windows":
            return _windows_idle_seconds()
        if OS == "Linux":
            return _linux_idle_seconds()
        if OS == "Darwin":
            return _macos_idle_seconds()
    except (OSError, ImportError, AttributeError, ValueError, subprocess.SubprocessError) as exc:
        log.debug("Idle check unavailable: %s", exc)
    return 0.0


def _windows_idle_seconds() -> float:
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0

    # Use 32-bit tick count matching dwTime wrap-around safely
    now_tick = ctypes.windll.kernel32.GetTickCount()
    elapsed_ms = (now_tick - lii.dwTime) & 0xFFFFFFFF
    return max(0.0, elapsed_ms / 1000.0)


def _linux_idle_seconds() -> float:
    out = subprocess.check_output(
        ["xprintidle"],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=2,
    ).strip()
    return max(0.0, int(out) / 1000.0)


def _macos_idle_seconds() -> float:
    out = subprocess.check_output(
        ["ioreg", "-c", "IOHIDSystem"],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=2,
    )
    for line in out.splitlines():
        if "HIDIdleTime" in line:
            parts = line.split("=")
            if len(parts) == 2:
                ns = int(parts[1].strip())
                return max(0.0, ns / 1_000_000_000.0)
    return 0.0


def is_session_locked() -> bool:
    """
    Detect whether the interactive desktop is locked (Windows).
    Returns False if detection is unavailable or non-Windows.
    """
    if OS != "Windows":
        return False
    try:
        import ctypes

        DESKTOP_READOBJECTS = 0x0001
        DESKTOP_SWITCHDESKTOP = 0x0100
        user32 = ctypes.windll.user32
        hdesk = user32.OpenInputDesktop(0, False, DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            # On Windows, OpenInputDesktop fails when the secure lock screen is active.
            return True
        user32.CloseDesktop(hdesk)
        return False
    except (OSError, AttributeError) as exc:
        log.debug("Lock check unavailable: %s", exc)
        return False


def clamp_elapsed_seconds(raw_elapsed: float, max_delta_seconds: float) -> int:
    """
    Convert monotonic elapsed time to non-negative whole seconds while
    discarding unrealistic jumps caused by OS sleep/hibernate or debugger pauses.
    """
    if raw_elapsed <= 0:
        return 0
    if raw_elapsed > max_delta_seconds:
        return 0
    return int(round(raw_elapsed))
