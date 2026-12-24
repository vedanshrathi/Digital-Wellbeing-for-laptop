"""Verified Windows installer updates delivered through the project's GitHub Releases."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from config import RUNTIME_DIR, load_config

DEFAULT_REPOSITORY = "vedanshrathi/Digital-Wellbeing-for-laptop"
INSTALLER_NAME = "DigitalWellbeingSetup.exe"
MAX_INSTALLER_BYTES = 250 * 1024 * 1024
_cache: tuple[float, dict] | None = None
_cache_ttl_seconds = 900


def _version(value: str) -> tuple[int, ...]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(value).strip())
    if not match:
        raise ValueError("Release version must use a stable vMAJOR.MINOR.PATCH tag")
    return tuple(int(part) for part in match.groups())


def _json_request(url: str) -> dict:
    req = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "DigitalWellbeing-Updater"})
    with urlopen(req, timeout=10) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Release metadata exceeds the allowed size")
    result = json.loads(raw.decode("utf-8"))
    if not isinstance(result, dict):
        raise TypeError("Unexpected release response")
    return result


def latest_release(*, force: bool = False) -> dict:
    global _cache
    now = time.monotonic()
    if not force and _cache and now - _cache[0] < _cache_ttl_seconds:
        return dict(_cache[1])
    repository = os.environ.get("WELLBEING_UPDATE_REPOSITORY", DEFAULT_REPOSITORY).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Update repository setting is invalid")
    current = load_config().app.version
    release = _json_request(f"https://api.github.com/repos/{repository}/releases/latest")
    tag = str(release.get("tag_name", ""))
    newest_version = _version(tag)
    current_version = _version(current)
    url = release.get("html_url", "")
    if urlparse(url).scheme != "https" or urlparse(url).netloc.lower() != "github.com":
        raise ValueError("Release page has an unexpected address")
    installer = next((asset for asset in release.get("assets", [])
                      if isinstance(asset, dict) and asset.get("name") == INSTALLER_NAME), None)
    has_update = newest_version > current_version
    thumbprint = _trusted_thumbprint()
    can_install = bool(has_update and installer and thumbprint)
    info = {
        "current_version": current,
        "latest_version": tag.lstrip("v"),
        "available": has_update,
        "release_url": url,
        "release_notes": str(release.get("body") or "")[:8000],
        "published_at": str(release.get("published_at") or "")[:40],
        "can_install": can_install,
        "install_reason": ("" if can_install else "A signed installer and installed publisher certificate are required to update automatically."),
        "_installer_url": installer.get("browser_download_url") if installer else "",
        "_installer_digest": str(installer.get("digest") or ""),
        "_assets": release.get("assets", []),
    }
    _cache = (now, info)
    return dict(info)


def _trusted_thumbprint() -> str | None:
    from autostart import get_update_signer_thumbprint

    return get_update_signer_thumbprint()


def _download(url: str, destination: Path) -> None:
    parsed = urlparse(url)
    allowed_hosts = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
    if parsed.scheme != "https" or parsed.hostname not in allowed_hosts:
        raise ValueError("Installer download address is not trusted")
    req = Request(url, headers={"User-Agent": "DigitalWellbeing-Updater", "Accept": "application/octet-stream"})
    total = 0
    with urlopen(req, timeout=30) as response, destination.open("wb") as target:
        final_host = urlparse(response.geturl()).hostname
        if urlparse(response.geturl()).scheme != "https" or final_host not in allowed_hosts:
            raise ValueError("Installer redirected to an untrusted address")
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            total += len(block)
            if total > MAX_INSTALLER_BYTES:
                raise ValueError("Installer exceeds the maximum download size")
            target.write(block)
    if total == 0:
        raise ValueError("Installer download was empty")


def _powershell(script: str, *, timeout: int = 30) -> subprocess.CompletedProcess:
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    return subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                          check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def _verify_authenticode(path: Path, expected_thumbprint: str) -> None:
    if sys.platform != "win32":
        raise ValueError("Automatic installation is currently supported on Windows only")
    literal = str(path.resolve()).replace("'", "''")
    script = (f"$s=Get-AuthenticodeSignature -LiteralPath '{literal}'; "
              f"if ($s.Status -ne 'Valid' -or -not $s.SignerCertificate -or "
              f"$s.SignerCertificate.Thumbprint -ne '{expected_thumbprint}') {{ exit 5 }}")
    result = _powershell(script)
    if result.returncode != 0:
        raise ValueError("Installer signature is missing, invalid, or signed by a different publisher")


def download_and_launch_install() -> dict:
    release = latest_release(force=True)
    thumbprint = _trusted_thumbprint()
    if not release["available"] or not release["can_install"] or not thumbprint:
        raise ValueError(release["install_reason"] or "No newer stable release is available")
    installer_url = release["_installer_url"]
    digest = release["_installer_digest"]
    if re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
        expected_hash = digest.split(":", 1)[1].lower()
    else:
        checksum_asset = next((asset for asset in release["_assets"]
                               if isinstance(asset, dict) and asset.get("name") == INSTALLER_NAME + ".sha256"), None)
        if not checksum_asset:
            raise ValueError("Release is missing its SHA-256 installer checksum")
        checksum_path = RUNTIME_DIR / "updates" / (INSTALLER_NAME + ".sha256")
        checksum_path.parent.mkdir(parents=True, exist_ok=True)
        _download(str(checksum_asset.get("browser_download_url") or ""), checksum_path)
        checksum_text = checksum_path.read_text(encoding="ascii", errors="strict").strip()
        checksum_path.unlink(missing_ok=True)
        match = re.fullmatch(r"([0-9a-fA-F]{64})(?:\s+\*?DigitalWellbeingSetup\.exe)?", checksum_text)
        if not match:
            raise ValueError("Release checksum file has an unexpected format")
        expected_hash = match.group(1).lower()
    updates_dir = RUNTIME_DIR / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix="DigitalWellbeingSetup-", suffix=".exe", dir=updates_dir)
    os.close(fd)
    installer_path = Path(raw_path)
    try:
        _download(installer_url, installer_path)
        actual_hash = hashlib.sha256(installer_path.read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError("Downloaded installer failed SHA-256 verification")
        _verify_authenticode(installer_path, thumbprint)
        if not getattr(sys, "frozen", False):
            raise ValueError("Automatic installation requires the installed desktop executable")
        exe_path = Path(sys.executable).resolve()
        script = f"""
$ErrorActionPreference = 'Stop'
$app = '{str(exe_path).replace("'", "''")}'
$setup = '{str(installer_path.resolve()).replace("'", "''")}'
$expected = '{expected_hash}'
$publisher = '{thumbprint}'
$sha = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
if ($sha -ne $expected) {{ throw 'Installer checksum changed after download.' }}
$sig = Get-AuthenticodeSignature -LiteralPath $setup
if ($sig.Status -ne 'Valid' -or -not $sig.SignerCertificate -or $sig.SignerCertificate.Thumbprint -ne $publisher) {{ throw 'Installer publisher signature failed verification.' }}
Start-Sleep -Seconds 2
& $app stop
if ($LASTEXITCODE -ne 0) {{ throw 'Digital Wellbeing did not stop cleanly.' }}
for ($i = 0; $i -lt 60; $i++) {{
  if (@(Get-Process -Name DigitalWellbeing -ErrorAction SilentlyContinue).Count -eq 0) {{ break }}
  Start-Sleep -Seconds 1
}}
if (@(Get-Process -Name DigitalWellbeing -ErrorAction SilentlyContinue).Count -gt 0) {{ throw 'Digital Wellbeing processes are still running.' }}
$install = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/SP-') -Wait -PassThru
if ($install.ExitCode -ne 0) {{ throw "Installer exited with code $($install.ExitCode)." }}
Start-Process -FilePath $app -ArgumentList 'start' -WorkingDirectory (Split-Path -Parent $app)
"""
        launcher = updates_dir / f"install-update-{int(time.time())}.ps1"
        launcher.write_text(script, encoding="utf-8-sig")
        log_path = updates_dir / "install-update.log"
        log = log_path.open("a", encoding="utf-8", buffering=1)
        try:
            subprocess.Popen(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                              "-File", str(launcher)], close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), stdin=subprocess.DEVNULL,
                             stdout=log, stderr=subprocess.STDOUT)
        finally:
            log.close()
        return {"started": True, "version": release["latest_version"]}
    except Exception:
        installer_path.unlink(missing_ok=True)
        raise
