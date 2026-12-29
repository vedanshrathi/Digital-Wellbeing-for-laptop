"""Local service identity and Windows desktop instance coordination."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import urllib.request

import psutil

import db
from config import FROZEN, RUNTIME_DIR, load_config

KEY_FILE = RUNTIME_DIR / "service-identity.key"


def create_service_key() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    tmp = KEY_FILE.with_suffix(".tmp")
    tmp.write_bytes(secrets.token_bytes(32))
    tmp.chmod(0o600)
    tmp.replace(KEY_FILE)


def proof(challenge: str) -> str:
    if len(challenge) != 64 or any(c not in "0123456789abcdef" for c in challenge):
        raise ValueError("Invalid challenge")
    return hmac.new(KEY_FILE.read_bytes(), challenge.encode("ascii"), hashlib.sha256).hexdigest()


def base_url() -> str:
    cfg = load_config()
    host = cfg.server.host
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Desktop mode requires a loopback server")
    return f"http://{'[' + host + ']' if ':' in host else host}:{cfg.server.port}"


def verify_service() -> bool:
    try:
        challenge = secrets.token_hex(32)
        expected = proof(challenge)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(base_url() + "/api/desktop/identity?challenge=" + challenge, timeout=2) as response:
            result = json.load(response)
        return hmac.compare_digest(expected, result.get("proof", ""))
    except (OSError, ValueError, TypeError):
        return False


def _name(suffix: str) -> str:
    namespace = hashlib.sha256(str(RUNTIME_DIR.resolve()).casefold().encode()).hexdigest()[:20]
    return rf"Local\DigitalWellbeing.{namespace}.{suffix}"


def event(suffix: str):
    import win32event
    return win32event.CreateEvent(None, False, False, _name(suffix))


def signal_event(suffix: str) -> None:
    if os.name != "nt":
        return
    import win32api
    import win32event
    handle = event(suffix)
    try:
        win32event.SetEvent(handle)
    finally:
        win32api.CloseHandle(handle)


def ui_running() -> bool:
    pid = db.get_runtime_state("desktop_ui_pid")
    try:
        return bool(pid and is_ui_process(int(pid)))
    except (ValueError, psutil.Error):
        return False


def is_ui_process(pid: int | None) -> bool:
    if not pid or str(pid) != db.get_runtime_state("desktop_ui_pid"):
        return False
    try:
        proc = psutil.Process(pid)
        if FROZEN and os.path.normcase(proc.exe()) != os.path.normcase(sys.executable):
            return False
        return "run-ui" in proc.cmdline()
    except (psutil.Error, OSError):
        return False


def is_own_window(pid: int | None) -> bool:
    if is_ui_process(pid):
        return True
    if not pid:
        return False
    try:
        proc = psutil.Process(pid)
        if proc.name().casefold() != "msedgewebview2.exe":
            return False
        return any(is_ui_process(parent.pid) for parent in proc.parents())
    except (psutil.Error, OSError):
        return False


def request_navigation(app: str, scope: str, target: str) -> None:
    db.set_runtime_state("desktop_navigation", json.dumps(
        {"id": secrets.token_hex(16), "app": app, "scope": scope, "target": target}))
