"""
wellbeing_service.py — Hardened Background Supervisor
=====================================================
Manages api.py and tracker.py with:
  - Single-instance lock preventing duplicate supervisors
  - Process identity verification before terminating any PID
  - Exponential restart backoff + crash-loop protection (failed state)
  - Proper log handle cleanup + oversized log rotation
  - Graceful shutdown and UTF-8 safe status output

Usage:
    python wellbeing_service.py start
    python wellbeing_service.py status
    python wellbeing_service.py stop
    python wellbeing_service.py restart
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from config import FROZEN, RUNTIME_DIR, configure_utf8_stdio

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = RUNTIME_DIR / "service-state.json"
LOCK_FILE = RUNTIME_DIR / "supervisor.lock"
STOP_FILE = RUNTIME_DIR / "stop"

SERVICES = {
    "api": BASE_DIR / "api.py",
    "tracker": BASE_DIR / "tracker.py",
}

MIN_BACKOFF_SECONDS = 2
MAX_BACKOFF_SECONDS = 60
MAX_RESTARTS_IN_WINDOW = 6
RESTART_WINDOW_SECONDS = 120
MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MiB
_lock_handle = None


def _supervisor_marker() -> str:
    return "supervise" if FROZEN else "wellbeing_service.py"


def _service_marker(name: str) -> str:
    return f"run-{name}" if FROZEN else SERVICES[name].name


def _ensure_runtime_dir() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(state: dict) -> None:
    _ensure_runtime_dir()
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _rotate_log_if_large(log_path: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
    try:
        if log_path.exists() and log_path.stat().st_size >= max_bytes:
            backup = log_path.with_suffix(log_path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            log_path.replace(backup)
    except OSError:
        pass


def _pid_running(pid: int | None, expected_marker: str | None = None) -> bool:
    if not pid or pid <= 0:
        return False
    psutil = None
    try:
        import psutil as _psutil  # type: ignore

        psutil = _psutil
    except ImportError:
        psutil = None

    if psutil is not None:
        try:
            if not psutil.pid_exists(pid):
                return False
            proc = psutil.Process(pid)
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                return False
            if FROZEN and Path(proc.exe()).resolve() != Path(sys.executable).resolve():
                return False
            if expected_marker:
                cmdline = " ".join(proc.cmdline()).lower()
                return expected_marker.lower() in cmdline
            return True
        except (psutil.Error, OSError):
            if expected_marker:
                # Never authorize termination using a PID alone.
                return False
    elif expected_marker:
        # Never authorize termination using a PID alone.
        return False

    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in result.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _creation_flags(detached: bool = False) -> int:
    if os.name != "nt":
        return 0
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if detached:
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0)
    return flags


def _process_kwargs(detached: bool = False) -> dict:
    kwargs: dict = {
        "cwd": str(RUNTIME_DIR if FROZEN else BASE_DIR),
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _creation_flags(detached)
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    if FROZEN:
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _compute_backoff(failure_count: int) -> int:
    if failure_count <= 0:
        return 0
    return min(MAX_BACKOFF_SECONDS, MIN_BACKOFF_SECONDS * (2 ** (failure_count - 1)))


def _notify_tracker_failure() -> None:
    """Warn even when routine notifications are disabled."""
    try:
        from alerts import notify

        notify("Digital Wellbeing", "warn", "Limits are not being enforced",
               "The tracker stopped after repeated failures. Open Diagnostics and restart Digital Wellbeing.",
               send_os=True)
    except (OSError, RuntimeError, sqlite3.Error, ImportError) as exc:
        print(f"[{_now()}] Could not send tracker warning: {exc}")


def _start_service(name: str, script: Path) -> subprocess.Popen:
    log_path = RUNTIME_DIR / f"{name}.log"
    _rotate_log_if_large(log_path)
    with log_path.open("a", encoding="utf-8", buffering=1) as log_fh:
        log_fh.write(f"\n[{_now()}] starting {name}\n")
        command = [sys.executable, f"run-{name}"] if FROZEN else [sys.executable, "-u", str(script)]
        return subprocess.Popen(
            command,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=_child_env(),
            **_process_kwargs(),
        )


def _acquire_lock() -> bool:
    global _lock_handle
    _ensure_runtime_dir()
    try:
        handle = LOCK_FILE.open("a+b")
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_handle = handle
        return True
    except OSError:
        if "handle" in locals():
            handle.close()
        return False


def _release_lock() -> None:
    global _lock_handle
    if _lock_handle is not None:
        _lock_handle.close()
        _lock_handle = None


def supervise() -> None:
    configure_utf8_stdio()
    if not _acquire_lock():
        print(f"[{_now()}] Another supervisor instance is already running.")
        return

    from desktop_identity import create_service_key

    create_service_key()

    STOP_FILE.unlink(missing_ok=True)
    children: dict[str, subprocess.Popen] = {}
    failures: dict[str, deque[float]] = {name: deque() for name in SERVICES}
    next_retry: dict[str, float] = {name: 0.0 for name in SERVICES}
    service_status: dict[str, str] = {name: "starting" for name in SERVICES}

    try:
        while not STOP_FILE.exists():
            now = time.monotonic()
            for name, script in SERVICES.items():
                if service_status[name] == "failed":
                    continue

                proc = children.get(name)
                if proc is not None and proc.poll() is None:
                    service_status[name] = "running"
                    continue

                if proc is not None and proc.poll() is not None:
                    # Child exited unexpectedly
                    hist = failures[name]
                    hist.append(now)
                    cutoff = now - RESTART_WINDOW_SECONDS
                    while hist and hist[0] < cutoff:
                        hist.popleft()
                    if len(hist) >= MAX_RESTARTS_IN_WINDOW:
                        service_status[name] = "failed"
                        if name == "tracker":
                            _notify_tracker_failure()
                        print(
                            f"[{_now()}] ERROR: {name} crashed {len(hist)} times in "
                            f"{RESTART_WINDOW_SECONDS}s - marking failed (check logs)."
                        )
                        children.pop(name, None)
                        continue
                    wait_s = _compute_backoff(len(hist))
                    next_retry[name] = now + wait_s
                    service_status[name] = f"backoff ({wait_s}s)"
                    print(f"[{_now()}] {name} exited (code={proc.returncode}); retrying in {wait_s}s")
                    children.pop(name, None)
                    continue

                if now >= next_retry[name]:
                    try:
                        children[name] = _start_service(name, script)
                        service_status[name] = "running"
                    except OSError as exc:
                        hist = failures[name]
                        hist.append(now)
                        while hist and hist[0] < now - RESTART_WINDOW_SECONDS:
                            hist.popleft()
                        wait_s = _compute_backoff(len(hist))
                        next_retry[name] = now + wait_s
                        service_status[name] = "failed" if len(hist) >= MAX_RESTARTS_IN_WINDOW else f"backoff ({wait_s}s)"
                        if name == "tracker" and service_status[name] == "failed":
                            _notify_tracker_failure()
                        print(f"[{_now()}] Could not start {name}: {exc}")

            _write_state(
                {
                    "supervisor_pid": os.getpid(),
                    "started_at": _read_state().get("started_at") or _now(),
                    "updated_at": _now(),
                    "services": {
                        name: {
                            "pid": children[name].pid if name in children else None,
                            "status": service_status[name],
                            "recent_restarts": len(failures[name]),
                        }
                        for name in SERVICES
                    },
                }
            )
            time.sleep(2)
    finally:
        # Let the tracker flush its in-memory buffer before terminating it.
        STOP_FILE.write_text(_now(), encoding="utf-8")
        tracker = children.get("tracker")
        if tracker is not None:
            try:
                tracker.wait(timeout=12)
            except subprocess.TimeoutExpired:
                pass
        remaining = []
        for name, proc in children.items():
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                remaining.append(name)
        if remaining:
            print(f"[{_now()}] Still shutting down cooperatively: {', '.join(remaining)}")
        else:
            STOP_FILE.unlink(missing_ok=True)
        STATE_FILE.unlink(missing_ok=True)
        _release_lock()


def start() -> None:
    configure_utf8_stdio()
    _ensure_runtime_dir()
    state = _read_state()
    if _pid_running(state.get("supervisor_pid"), expected_marker=_supervisor_marker()):
        print(f"Already running. Supervisor PID: {state['supervisor_pid']}")
        return

    STOP_FILE.unlink(missing_ok=True)
    log_path = RUNTIME_DIR / "supervisor.log"
    _rotate_log_if_large(log_path)
    with log_path.open("a", encoding="utf-8", buffering=1) as log_fh:
        command = [sys.executable, "supervise"] if FROZEN else [sys.executable, "-u", str(Path(__file__).resolve()), "supervise"]
        proc = subprocess.Popen(
            command,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=_child_env(),
            **_process_kwargs(detached=True),
        )
    deadline = time.monotonic() + (30 if FROZEN else 8)
    while time.monotonic() < deadline:
        state = _read_state()
        if state.get("supervisor_pid") and _pid_running(state["supervisor_pid"], expected_marker=_supervisor_marker()):
            print(f"Digital Wellbeing is running. Supervisor PID: {state['supervisor_pid']}")
            return
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    print("Supervisor did not report ready. Check .wellbeing-runtime/supervisor.log.")


def stop() -> bool:
    configure_utf8_stdio()
    import psutil

    import db
    from desktop_identity import signal_event, ui_running

    ui_pid = int(db.get_runtime_state("desktop_ui_pid")) if db.DB_PATH.exists() and ui_running() else None
    signal_event("shutdown")
    def wait_for_ui():
        if ui_pid:
            try:
                psutil.Process(ui_pid).wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
            except psutil.TimeoutExpired:
                print("Desktop window has not closed. No process was force-closed.")
                return False
        return True
    state = _read_state()
    supervisor_pid = state.get("supervisor_pid")
    if not _pid_running(supervisor_pid, expected_marker=_supervisor_marker()):
        STATE_FILE.unlink(missing_ok=True)
        _release_lock()
        print("Digital Wellbeing is not running.")
        return wait_for_ui()

    _ensure_runtime_dir()
    STOP_FILE.write_text(_now(), encoding="utf-8")

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and _pid_running(supervisor_pid, expected_marker=_supervisor_marker()):
        time.sleep(0.5)

    if _pid_running(supervisor_pid, expected_marker=_supervisor_marker()):
        print("Shutdown is still in progress. No process was force-closed.")
        return False
    if STOP_FILE.exists():
        print("Shutdown was requested. Check service logs if a service remains open.")
        return False
    STATE_FILE.unlink(missing_ok=True)
    STOP_FILE.unlink(missing_ok=True)
    _release_lock()
    print("Stopped Digital Wellbeing.")
    return wait_for_ui()


def status() -> None:
    configure_utf8_stdio()
    state = _read_state()
    supervisor_pid = state.get("supervisor_pid")
    if not _pid_running(supervisor_pid, expected_marker=_supervisor_marker()):
        print("Digital Wellbeing is not running.")
        return

    print(f"Digital Wellbeing is running. Supervisor PID: {supervisor_pid}")
    for name, info in state.get("services", {}).items():
        if isinstance(info, dict):
            pid = info.get("pid")
            st = info.get("status", "unknown")
            restarts = info.get("recent_restarts", 0)
            alive = "alive" if _pid_running(pid, expected_marker=_service_marker(name)) else "not running"
            print(f"  {name}: pid={pid} ({st}, {alive}, recent_restarts={restarts})")
        else:
            alive = "running" if _pid_running(info, expected_marker=_service_marker(name)) else "restarting"
            print(f"  {name}: {info} ({alive})")


def restore(backup: Path, *, rollback_to_v5: bool = False) -> None:
    """Restore while holding the supervisor lock. Direct API/tracker processes must also be stopped."""
    import db

    if not _acquire_lock():
        raise ValueError("Stop Digital Wellbeing before restoring a backup")
    try:
        safety = db.restore_database(backup, RUNTIME_DIR / "backups", rollback_to_v5=rollback_to_v5)
        print("Backup restored successfully.")
        if safety:
            print(f"Previous database saved to {safety}")
    finally:
        _release_lock()


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage Digital Wellbeing background service.")
    parser.add_argument("command", nargs="?", default="open", choices=["open", "run-ui", "start", "stop", "status", "restart", "supervise", "run-api", "run-tracker", "run-overlay", "restore"])
    parser.add_argument("--quiz-app")
    parser.add_argument("--quiz-scope")
    parser.add_argument("--quiz-target")
    parser.add_argument("--backup", type=Path, help="Path to a verified SQLite backup for offline restore")
    parser.add_argument("--confirm", help="Pass RESTORE to confirm replacing the current database")
    parser.add_argument("--rollback-to-v5", action="store_true",
                        help="Restore an exact v5 snapshot for the old app, discarding newer limit state")
    args = parser.parse_args()

    if FROZEN and (sys.stdout is None or sys.stderr is None):
        _ensure_runtime_dir()
        output = (RUNTIME_DIR / f"{args.command}-console.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = output
        if sys.stderr is None:
            sys.stderr = output

    if args.command == "restore":
        if not args.backup or args.confirm != "RESTORE":
            parser.error("restore requires --backup PATH --confirm RESTORE")
        try:
            restore(args.backup, rollback_to_v5=args.rollback_to_v5)
        except (ValueError, OSError, sqlite3.Error) as exc:
            parser.exit(1, f"Restore failed: {exc}\n")
        return

    if args.command == "run-api":
        import api

        api.main()
        return

    if args.command == "run-ui":
        from desktop_ui import run

        raise SystemExit(run())
    if args.command == "run-overlay":
        import limit_overlay

        limit_overlay.main()
        return
    if args.command == "run-tracker":
        import tracker

        tracker.run()
        return

    if args.command == "open":
        from desktop_identity import request_navigation
        from desktop_ui import launch_command

        start()
        if args.quiz_app and args.quiz_scope in {"app", "category"} and args.quiz_target:
            request_navigation(args.quiz_app, args.quiz_scope, args.quiz_target)
        _ensure_runtime_dir()
        with (RUNTIME_DIR / "desktop-host.log").open("a", encoding="utf-8") as desktop_log:
            subprocess.Popen(launch_command("run-ui"), stdout=desktop_log, stderr=subprocess.STDOUT,
                             env=_child_env(), **_process_kwargs(detached=True))
    elif args.command == "start":
        start()
    elif args.command == "stop":
        if not stop():
            raise SystemExit(1)
    elif args.command == "status":
        status()
    elif args.command == "restart":
        stop()
        start()
    elif args.command == "supervise":
        supervise()


if __name__ == "__main__":
    main()
