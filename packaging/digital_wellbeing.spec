# PyInstaller specification for Digital Wellbeing desktop bundle.
# Build with:
#   pip install pyinstaller waitress pystray pillow
#   pyinstaller packaging/digital_wellbeing.spec

from pathlib import Path

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "digital-wellbeing.html"), "."),
    (str(ROOT / "config.toml"), "."),
    (str(ROOT / "VERSION"), "."),
    (str(ROOT / "pack-public-key.txt"), "."),
    (str(ROOT / "assets"), "assets"),
]

hiddenimports = [
    "waitress",
    "pywintypes",
    "win32api",
    "win32gui",
    "win32con",
    "win32process",
    "psutil",
    "webview",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
]

a = Analysis(
    [str(ROOT / "wellbeing_service.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="DigitalWellbeing",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)
