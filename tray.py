"""
tray.py — Optional System Tray Integration (pystray + Pillow)
=============================================================
Provides quick desktop access to today's screen time, pause/resume tracking,
starting a 25-minute Pomodoro focus session, opening the dashboard, and exiting.

Requires optional packages:
    pip install pystray pillow requests
"""

from __future__ import annotations

import sys
import webbrowser

from config import load_config


def _fmt_mins(seconds: int) -> str:
    mins = seconds // 60
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h {mins % 60:02d}m"


def run_tray() -> None:
    try:
        import pystray  # type: ignore
        import requests  # type: ignore
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError as exc:
        print(
            f"[tray] Missing optional dependency: {exc}.\n"
            "Install with: pip install pystray pillow requests"
        )
        sys.exit(1)

    cfg = load_config()
    base_url = f"http://{cfg.server.host}:{cfg.server.port}"

    def _make_icon():
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((4, 4, 60, 60), fill=(126, 232, 162, 255))
        draw.ellipse((20, 20, 44, 44), fill=(12, 12, 15, 255))
        return img

    def _session_token() -> tuple[requests.Session, str | None]:
        sess = requests.Session()
        try:
            r = sess.get(f"{base_url}/api/session", timeout=3)
            if r.ok:
                return sess, r.json().get("token")
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return sess, None
        return sess, None

    def _get_status_label(_item) -> str:
        try:
            h = requests.get(f"{base_url}/api/health", timeout=2).json()
            s = requests.get(f"{base_url}/api/stats", timeout=2).json()
            total = _fmt_mins(int(s["today"]["total_seconds"]))
            return f"Today: {total} ({h['tracking']})"
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return "Service offline"

    def _open_dashboard(_icon, _item):
        webbrowser.open(base_url)

    def _pause_15m(_icon, _item):
        sess, tok = _session_token()
        if tok:
            sess.post(
                f"{base_url}/api/tracking/pause",
                json={"minutes": 15},
                headers={"X-Wellbeing-Token": tok},
                timeout=3,
            )

    def _resume(_icon, _item):
        sess, tok = _session_token()
        if tok:
            sess.post(
                f"{base_url}/api/tracking/resume",
                headers={"X-Wellbeing-Token": tok},
                timeout=3,
            )

    def _start_focus(_icon, _item):
        sess, tok = _session_token()
        if tok:
            sess.post(
                f"{base_url}/api/focus/start",
                json={"mode": "pomodoro", "duration_mins": 25, "label": "Tray focus"},
                headers={"X-Wellbeing-Token": tok},
                timeout=3,
            )
            webbrowser.open(base_url)

    def _exit(icon, _item):
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(_get_status_label, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open Dashboard", _open_dashboard, default=True),
        pystray.MenuItem("Start 25m Focus", _start_focus),
        pystray.MenuItem("Pause Tracking (15m)", _pause_15m),
        pystray.MenuItem("Resume Tracking", _resume),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Exit Tray", _exit),
    )
    icon = pystray.Icon("DigitalWellbeing", _make_icon(), "Digital Wellbeing", menu)
    icon.run()


if __name__ == "__main__":
    run_tray()
