"""Windows desktop host. The dashboard talks only to the verified loopback API."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time

import db
import desktop_identity as identity
from config import FROZEN

log = logging.getLogger("desktop-ui")


def message(text: str, title: str = "Digital Wellbeing") -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    else:
        print(text, file=sys.stderr)


def has_webview2() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    key = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    version, _ = winreg.QueryValueEx(handle, "pv")
                    if version and version != "0.0.0.0":
                        return True
            except OSError:
                continue
    return False


def launch_command(command: str, *args: str) -> list[str]:
    prefix = [sys.executable] if FROZEN else [sys.executable, str(identity.RUNTIME_DIR.parent / "wellbeing_service.py")]
    if not FROZEN:
        from pathlib import Path
        prefix[1] = str(Path(__file__).with_name("wellbeing_service.py"))
    return [*prefix, command, *args]


def run() -> int:
    if not has_webview2():
        message("Microsoft Edge WebView2 Runtime is required. Install the Evergreen Runtime from "
                "Microsoft, then reopen Digital Wellbeing. No browser will be opened.")
        return 1
    deadline = time.monotonic() + 35
    while not identity.verify_service() and time.monotonic() < deadline:
        time.sleep(0.3)
    if not identity.verify_service():
        message("Digital Wellbeing could not verify its local service. Check whether the configured "
                "port is in use, then restart the app. Other services will not be stopped.")
        return 1

    import webview
    import win32api
    import win32event

    activate, shutdown = identity.event("activate"), identity.event("shutdown")
    mutex = win32event.CreateMutex(None, False, identity._name("window"))
    already_running = win32api.GetLastError() == 183
    if already_running:
        win32event.SetEvent(activate)
        for handle in (mutex, activate, shutdown):
            win32api.CloseHandle(handle)
        return 0

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["SHOW_DEFAULT_MENUS"] = False
    url = identity.base_url()
    window = webview.create_window("Digital Wellbeing", url, width=1200, height=800,
                                   min_size=(760, 540), resizable=True)
    closing = threading.Event()
    loaded = threading.Event()

    def restrict_navigation():
        # pywebview 6.2.1 exposes the WinForms WebView2 control on the native window.
        def guard(_sender, args):
            from urllib.parse import urlsplit
            parsed, expected = urlsplit(str(args.Uri)), urlsplit(url)
            if (parsed.scheme, parsed.netloc) != (expected.scheme, expected.netloc):
                args.Cancel = True

        try:
            from System import Action
            def attach():
                window.native.webview.NavigationStarting += guard
            window.native.Invoke(Action(attach))
        except Exception:
            log.exception("Could not secure desktop navigation")
            closing.set()
            window.destroy()

    def on_loaded():
        if not loaded.is_set():
            restrict_navigation()
            loaded.set()

    def on_closing():
        if not closing.is_set() and not db.get_user_setting("desktop_close_notice_seen", False):
            db.set_user_setting("desktop_close_notice_seen", True)
            message("The window will close. Tracking and limits will continue in the background. "
                    "Use Quit Digital Wellbeing in Settings to stop them.")
        return True

    window.events.loaded += on_loaded
    window.events.closing += on_closing

    def watch():
        loaded.wait(30)
        while not closing.is_set():
            if win32event.WaitForSingleObject(shutdown, 0) == win32event.WAIT_OBJECT_0:
                closing.set()
                window.destroy()
                return
            wake = win32event.WaitForSingleObject(activate, 400) == win32event.WAIT_OBJECT_0
            if wake or db.get_runtime_state("desktop_navigation"):
                window.show()
                window.restore()
                with contextlib.suppress(Exception):
                    from System import Action
                    window.native.Invoke(Action(lambda: window.native.Activate()))
                raw = db.get_runtime_state("desktop_navigation")
                if raw and loaded.is_set():
                    try:
                        nav = json.loads(raw)
                        args = json.dumps([nav["app"], nav["scope"], nav["target"]], ensure_ascii=True)
                        window.run_js("window.openDesktopQuiz && window.openDesktopQuiz(..." + args + ")")
                    except (ValueError, KeyError):
                        log.exception("Invalid desktop navigation request")
                    finally:
                        db.set_runtime_state("desktop_navigation", None)
            if db.get_runtime_state("desktop_quit_requested") == "1":
                db.set_runtime_state("desktop_quit_requested", None)
                subprocess.Popen(launch_command("stop"), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})

    try:
        db.set_runtime_state("desktop_ui_pid", os.getpid())
        threading.Thread(target=watch, name="desktop-activation", daemon=True).start()
        webview.start(gui="edgechromium", private_mode=True, debug=False)
        return 0
    except Exception:
        log.exception("Desktop window failed")
        message("The desktop window could not start. Check the WebView2 Runtime and the app logs.")
        return 1
    finally:
        closing.set()
        if db.get_runtime_state("desktop_ui_pid") == str(os.getpid()):
            db.set_runtime_state("desktop_ui_pid", None)
        for handle in (mutex, activate, shutdown):
            win32api.CloseHandle(handle)
