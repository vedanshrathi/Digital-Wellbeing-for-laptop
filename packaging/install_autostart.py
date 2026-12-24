"""
packaging/install_autostart.py — Opt-in Login Autostart Helper
==============================================================
Registers or removes Digital Wellbeing background startup on login:
  - Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
  - macOS:   ~/Library/LaunchAgents/com.wellbeing.service.plist
  - Linux:   ~/.config/systemd/user/wellbeing.service

Usage:
    python packaging/install_autostart.py enable
    python packaging/install_autostart.py disable
    python packaging/install_autostart.py status
"""

from __future__ import annotations

import argparse
import platform
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SERVICE_SCRIPT = BASE_DIR / "wellbeing_service.py"
APP_KEY = "DigitalWellbeing"
OS = platform.system()


def _windows_enable() -> None:
    import winreg  # type: ignore

    cmd = f'"{sys.executable}" "{SERVICE_SCRIPT}" start'
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(key, APP_KEY, 0, winreg.REG_SZ, cmd)
    print(f"Enabled Windows login autostart: {cmd}")


def _windows_disable() -> None:
    import winreg  # type: ignore

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, APP_KEY)
        print("Disabled Windows login autostart.")
    except FileNotFoundError:
        print("Windows login autostart was not enabled.")


def _windows_status() -> bool:
    import winreg  # type: ignore

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            val, _ = winreg.QueryValueEx(key, APP_KEY)
            print(f"Enabled: {val}")
            return True
    except FileNotFoundError:
        print("Disabled")
        return False


def _linux_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / "wellbeing.service"


def _linux_enable() -> None:
    path = _linux_unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""[Unit]
Description=Digital Wellbeing Background Supervisor
After=graphical-session.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={sys.executable} "{SERVICE_SCRIPT}" start
ExecStop={sys.executable} "{SERVICE_SCRIPT}" stop

[Install]
WantedBy=default.target
""",
        encoding="utf-8",
    )
    print(f"Wrote systemd user unit -> {path}")
    print("Run: systemctl --user enable --now wellbeing.service")


def _linux_disable() -> None:
    path = _linux_unit_path()
    if path.exists():
        path.unlink()
        print(f"Removed {path}")
    else:
        print("Linux autostart unit not found.")


def _macos_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / "com.wellbeing.service.plist"


def _macos_enable() -> None:
    path = _macos_plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.wellbeing.service</string>
  <key>ProgramArguments</key>
  <array>
    <string>{sys.executable}</string>
    <string>{SERVICE_SCRIPT}</string>
    <string>start</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
""",
        encoding="utf-8",
    )
    print(f"Wrote LaunchAgent plist -> {path}")
    print(f"Run: launchctl load '{path}'")


def _macos_disable() -> None:
    path = _macos_plist_path()
    if path.exists():
        path.unlink()
        print(f"Removed {path}")
    else:
        print("macOS LaunchAgent plist not found.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage opt-in login autostart.")
    parser.add_argument("action", choices=["enable", "disable", "status"])
    args = parser.parse_args()

    if OS == "Windows":
        if args.action == "enable":
            _windows_enable()
        elif args.action == "disable":
            _windows_disable()
        else:
            _windows_status()
    elif OS == "Linux":
        if args.action == "enable":
            _linux_enable()
        elif args.action == "disable":
            _linux_disable()
        else:
            print("Enabled" if _linux_unit_path().exists() else "Disabled")
    elif OS == "Darwin":
        if args.action == "enable":
            _macos_enable()
        elif args.action == "disable":
            _macos_disable()
        else:
            print("Enabled" if _macos_plist_path().exists() else "Disabled")
    else:
        print(f"Unsupported OS: {OS}")


if __name__ == "__main__":
    main()
