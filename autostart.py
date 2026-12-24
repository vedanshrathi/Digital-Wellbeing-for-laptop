"""Per-user Windows login startup registration for the desktop app."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "DigitalWellbeing"


def supported() -> bool:
    return sys.platform == "win32"


def _command() -> str:
    if getattr(sys, "frozen", False):
        argv = [sys.executable, "start"]
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        interpreter = str(pythonw if pythonw.is_file() else Path(sys.executable))
        script = Path(__file__).with_name("wellbeing_service.py").resolve()
        argv = [interpreter, str(script), "start"]
    return subprocess.list2cmdline(argv)


def get_startup_enabled() -> bool:
    if not supported():
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
            return isinstance(value, str) and bool(value.strip())
    except FileNotFoundError:
        return False


def set_startup_enabled(enabled: bool) -> bool:
    if not supported():
        raise NotImplementedError("Login startup is currently supported on Windows only")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, _command())
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
    return get_startup_enabled()


def get_update_signer_thumbprint() -> str | None:
    """Read the publisher pin installed alongside the signed Windows bundle."""
    if not supported():
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\DigitalWellbeing", 0,
                            winreg.KEY_QUERY_VALUE) as key:
            thumbprint, _kind = winreg.QueryValueEx(key, "UpdateSignerThumbprint")
    except FileNotFoundError:
        thumbprint = os.environ.get("WELLBEING_UPDATE_SIGNER_THUMBPRINT", "")
    cleaned = "".join(ch for ch in str(thumbprint).upper() if ch in "0123456789ABCDEF")
    return cleaned or None
