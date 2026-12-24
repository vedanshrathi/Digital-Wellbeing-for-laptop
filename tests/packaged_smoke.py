"""Start and exercise the PyInstaller bundle using isolated test data."""

from __future__ import annotations

import http.cookiejar
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python tests/packaged_smoke.py PATH_TO_EXECUTABLE")
        return 2
    exe = Path(sys.argv[1]).resolve()
    if not exe.is_file():
        print(f"Executable not found: {exe}")
        return 2
    expected_version = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()

    with tempfile.TemporaryDirectory(prefix="wellbeing-package-smoke-") as tmp:
        root = Path(tmp)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = dict(os.environ, WELLBEING_RUNTIME_DIR=str(root / "runtime"),
                   WELLBEING_DB_PATH=str(root / "test.db"), WELLBEING_PORT=str(port), PYTHONUTF8="1")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        base = f"http://127.0.0.1:{port}"

        def command(action: str) -> None:
            subprocess.run([str(exe), action], env=env, creationflags=flags, check=True, timeout=50)

        def request(path: str, method: str = "GET", token: str | None = None,
                    payload: dict | None = None) -> tuple[bytes, dict[str, str]]:
            headers = {"X-Wellbeing-Token": token} if token else {}
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            if body is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
            with opener.open(req, timeout=5) as response:
                return response.read(), dict(response.headers.items())

        started = False
        try:
            command("start")
            started = True
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                try:
                    health = json.loads(request("/api/health")[0])
                    if health["tracker"] == "running":
                        break
                except (OSError, urllib.error.URLError, json.JSONDecodeError):
                    time.sleep(0.5)
            else:
                raise RuntimeError("Packaged supervisor did not become healthy")
            if health["version"] != expected_version:
                raise RuntimeError(f"Packaged version {health['version']} does not match VERSION {expected_version}")
            if b"Digital Wellbeing" not in request("/")[0]:
                raise RuntimeError("Packaged dashboard did not load")
            if not request("/assets/charts.js")[0]:
                raise RuntimeError("Packaged static assets did not load")
            session_info = json.loads(request("/api/session")[0])
            if session_info["version"] != expected_version:
                raise RuntimeError("Packaged session version does not match VERSION")
            token = session_info["token"]
            session, _ = request("/api/focus/start", "POST", token,
                                 {"mode": "custom", "duration_mins": 2, "label": "Package test"})
            session_id = json.loads(session)["id"]
            request(f"/api/focus/{session_id}/complete", "POST", token, {"completed": False})
            backup, _ = request("/api/privacy/backup", "POST", token, {})
            backup_name = json.loads(backup)["filename"]
            raw, _ = request("/api/privacy/backups/" + backup_name)
            if not raw.startswith(b"SQLite format 3\x00"):
                raise RuntimeError("Downloaded backup is not a SQLite database")
            overlay_runtime = root / "overlay-runtime"
            overlay_runtime.mkdir()
            overlay_env = dict(env, WELLBEING_RUNTIME_DIR=str(overlay_runtime))
            overlay = subprocess.Popen([str(exe), "run-overlay"], env=overlay_env, creationflags=flags)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if overlay.poll() is not None:
                        raise RuntimeError("Packaged limit window exited before initialization")
                    with closing(sqlite3.connect(root / "test.db")) as con:
                        row = con.execute("SELECT value FROM runtime_state WHERE key='limit_overlay_pid'").fetchone()
                    if row and row[0]:
                        break
                    time.sleep(0.25)
                else:
                    raise RuntimeError("Packaged limit window did not initialize")
            finally:
                (overlay_runtime / "stop").touch()
                if overlay.wait(timeout=30) != 0:
                    raise RuntimeError("Packaged limit window did not stop cleanly")
            print(f"Packaged version {expected_version}, startup, assets, API, focus sessions, backups, and limit window passed")
        finally:
            if started:
                try:
                    command("stop")
                except (OSError, subprocess.SubprocessError) as exc:
                    print(f"Warning: packaged supervisor shutdown reported: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
