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
import urllib.parse
import urllib.request
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path


class _AssetExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.css_paths: list[str] = []
        self.js_paths: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "link":
            rel = (attr_map.get("rel") or "").lower().split()
            href = attr_map.get("href")
            if "stylesheet" in rel and href:
                self.css_paths.append(href)
        elif tag == "script":
            src = attr_map.get("src")
            if src:
                self.js_paths.append(src)


def _check_fresh_windows_install(exe: Path, root: Path) -> None:
    """Exercise the default paths without an existing per-user data directory."""
    if os.name != "nt":
        return
    local = root / "fresh-local-appdata"
    if local.exists():
        raise RuntimeError("Fresh install directory unexpectedly exists")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = os.environ.copy()
    for key in ("WELLBEING_RUNTIME_DIR", "WELLBEING_DB_PATH"):
        env.pop(key, None)
    env.update(LOCALAPPDATA=str(local), WELLBEING_PORT=str(port))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        subprocess.run([str(exe), "start"], env=env, creationflags=flags, check=True, timeout=50)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            try:
                with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                    health = json.load(response)
                if health["tracker"] == "running":
                    break
            except (OSError, urllib.error.URLError, json.JSONDecodeError):
                pass
            time.sleep(0.5)
        else:
            raise RuntimeError("Fresh Windows install did not become healthy")
        if not (local / "DigitalWellbeing" / "runtime").is_dir() or not (
            local / "DigitalWellbeing" / "wellbeing.db"
        ).is_file():
            raise RuntimeError("Fresh install did not create its default data directories")
        print("Fresh Windows install default paths passed")
    finally:
        subprocess.run([str(exe), "stop"], env=env, creationflags=flags, check=True, timeout=50)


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
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        base = f"http://127.0.0.1:{port}"

        def command(action: str) -> None:
            subprocess.run([str(exe), action], env=env, creationflags=flags, check=True, timeout=50)

        def request(path: str, method: str = "GET", token: str | None = None,
                    payload: dict | None = None) -> tuple[bytes, dict[str, str], int]:
            headers = {"X-Wellbeing-Token": token} if token else {}
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            if body is not None:
                headers["Content-Type"] = "application/json"
            url = urllib.parse.urljoin(base + "/", path)
            if not url.startswith(base + "/"):
                raise RuntimeError(f"Asset or API path escaped local base URL: {path}")
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            with opener.open(req, timeout=5) as response:
                return response.read(), dict(response.headers.items()), int(response.status)

        started = False
        try:
            command("start")
            started = True
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                try:
                    health_raw, _, health_status = request("/api/health")
                    health = json.loads(health_raw)
                    if health_status == 200 and health["tracker"] == "running":
                        break
                except (OSError, urllib.error.URLError, json.JSONDecodeError):
                    time.sleep(0.5)
            else:
                raise RuntimeError("Packaged supervisor did not become healthy")
            if health["version"] != expected_version:
                raise RuntimeError(f"Packaged version {health['version']} does not match VERSION {expected_version}")
            html_bytes, _, html_status = request("/")
            if html_status != 200 or b"Digital Wellbeing" not in html_bytes:
                raise RuntimeError("Packaged dashboard did not load")
            extractor = _AssetExtractor()
            extractor.feed(html_bytes.decode("utf-8"))
            if not extractor.css_paths or not extractor.js_paths:
                raise RuntimeError(
                    f"Expected CSS and JS assets in dashboard HTML, found css={extractor.css_paths} js={extractor.js_paths}"
                )
            for css_path in extractor.css_paths:
                asset_bytes, asset_headers, asset_status = request(css_path)
                ctype = asset_headers.get("Content-Type", "").lower()
                if asset_status != 200 or not asset_bytes or "text/css" not in ctype:
                    raise RuntimeError(f"Packaged CSS asset failed ({asset_status}, {ctype}): {css_path}")
            for js_path in extractor.js_paths:
                asset_bytes, asset_headers, asset_status = request(js_path)
                ctype = asset_headers.get("Content-Type", "").lower()
                if asset_status != 200 or not asset_bytes or "javascript" not in ctype:
                    raise RuntimeError(f"Packaged JS asset failed ({asset_status}, {ctype}): {js_path}")
            session_info = json.loads(request("/api/session")[0])
            if session_info["version"] != expected_version:
                raise RuntimeError("Packaged session version does not match VERSION")
            token = session_info["token"]
            session, _, _ = request("/api/focus/start", "POST", token,
                                    {"mode": "custom", "duration_mins": 2, "label": "Package test"})
            session_id = json.loads(session)["id"]
            request(f"/api/focus/{session_id}/complete", "POST", token, {"completed": False})
            backup, _, _ = request("/api/privacy/backup", "POST", token, {})
            backup_name = json.loads(backup)["filename"]
            raw, _, _ = request("/api/privacy/backups/" + backup_name)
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
            print(
                f"Packaged version {expected_version}, startup, "
                f"{len(extractor.css_paths)} CSS and {len(extractor.js_paths)} JS assets (200 OK), "
                "API, focus sessions, backups, and limit window passed"
            )
        finally:
            if started:
                try:
                    command("stop")
                except (OSError, subprocess.SubprocessError) as exc:
                    print(f"Warning: packaged supervisor shutdown reported: {exc}", file=sys.stderr)
        _check_fresh_windows_install(exe, root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
