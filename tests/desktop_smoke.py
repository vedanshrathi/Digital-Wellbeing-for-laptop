"""Opt-in Windows desktop lifecycle check using isolated app data."""
from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path


def main() -> int:
    if os.name != "nt" or len(sys.argv) != 2:
        print("Usage on Windows: python tests/desktop_smoke.py PATH_TO_EXE")
        return 2
    import win32con
    import win32gui
    import win32process

    exe = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="wellbeing-desktop-smoke-") as folder:
        root = Path(folder)
        database = root / "test.db"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {**os.environ, "WELLBEING_RUNTIME_DIR": str(root / "runtime"),
               "WELLBEING_DB_PATH": str(database), "WELLBEING_PORT": str(port)}

        def command(action):
            prefix = ([sys.executable, str(Path(__file__).resolve().parents[1] / "wellbeing_service.py")]
                      if sys.argv[1] == "--source" else [str(exe)])
            subprocess.run([*prefix, action], env=env, check=True, timeout=75,
                           creationflags=subprocess.CREATE_NO_WINDOW)

        def wait_for(fn, seconds=40):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                try:
                    value = fn()
                    if value:
                        return value
                except sqlite3.OperationalError:
                    pass
                time.sleep(0.3)
            raise RuntimeError("Desktop lifecycle check timed out")

        def state(key):
            with closing(sqlite3.connect(database)) as con:
                row = con.execute("SELECT value FROM runtime_state WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

        def window_for(pid):
            matches = []
            def visit(hwnd, _):
                if (win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd) == "Digital Wellbeing"
                        and win32process.GetWindowThreadProcessId(hwnd)[1] == int(pid)):
                    matches.append(hwnd)
            win32gui.EnumWindows(visit, None)
            return matches[0] if matches else None

        try:
            command("start")
            wait_for(database.exists)
            with closing(sqlite3.connect(database)) as con, con:
                con.execute("INSERT OR REPLACE INTO settings(key,value_json,updated_at) VALUES(?,?,?)",
                            ("desktop_close_notice_seen", "true", "2026-01-01"))
            command("open")
            pid = wait_for(lambda: state("desktop_ui_pid"))
            hwnd = wait_for(lambda: window_for(pid))
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
            wait_for(lambda: win32gui.IsIconic(hwnd))
            command("open")
            wait_for(lambda: not win32gui.IsIconic(hwnd))
            if state("desktop_ui_pid") != pid:
                raise RuntimeError("A second desktop instance replaced the first")
            wait_for(lambda: win32gui.GetForegroundWindow() == hwnd, seconds=10)
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            wait_for(lambda: not state("desktop_ui_pid"))
            if state("tracker_status") != "active":
                raise RuntimeError("Tracking did not remain active after closing the window")
            command("open")
            new_pid = wait_for(lambda: state("desktop_ui_pid"))
            wait_for(lambda: window_for(new_pid))
            command("stop")
            wait_for(lambda: not state("desktop_ui_pid"))
            print("Desktop single instance, close, reopen and graceful quit passed")
        finally:
            command("stop")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
