# Digital Wellbeing

A local-first desktop app for tracking screen time, setting app and category limits, and building focus habits. It uses Python, SQLite, Flask/Waitress, and a browser dashboard served from the local app.

## Features

- Track foreground app usage, idle time, pauses, and daily totals.
- View trends, hourly activity, categories, goals, and focus sessions.
- Set per-app and category budgets, schedules, and custom app category rules.
- Choose how limits behave, from a reminder to an optional graceful close of the foreground window.
- Use quizzes to request extra time after a limit.
- Pause tracking, exclude apps, export data, and create or restore database backups.
- Start automatically at Windows sign-in and check for signed Windows updates from Settings.

Tracking and dashboard data stay on the device. The tracker records foreground app names and time; it does not record keystrokes, screenshots, or browsing history. Online quiz questions are off by default; with the option off, quizzes use offline arithmetic and make no connectivity check. If enabled in Settings, the app checks Google News and can fetch topic headlines when you start a quiz. Gemini question generation needs a `WELLBEING_LLM_API_KEY` or `GEMINI_API_KEY` environment variable and a separate Settings opt-in; selected headlines are sent to Google Gemini. The updater contacts GitHub only when you manually check for updates.

## Run from source

Use Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python wellbeing_service.py start
```

Open <http://127.0.0.1:5000>. To stop the background services:

```powershell
python wellbeing_service.py status
python wellbeing_service.py stop
```

Optional sample data:

```powershell
python seed.py --days 7
```

You can also run the API and tracker separately in two terminals with `python api.py` and `python tracker.py`.

## Windows desktop installer

The per-user installer installs under `%LOCALAPPDATA%\Programs\DigitalWellbeing` and does not require administrator access. It creates a Start menu shortcut; the desktop shortcut is optional. App data remains under `%LOCALAPPDATA%\DigitalWellbeing` and is preserved when the app is uninstalled.

Settings includes a Windows account login-startup toggle and an on-demand update check. The update flow requires a signed installer whose Authenticode certificate matches the publisher thumbprint stored by the installer, and a matching SHA-256 checksum. The app asks before downloading and installing an update.

### Build an unsigned local installer

On Windows, install the project dependencies, PyInstaller, and Inno Setup 7:

```powershell
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --workpath build/ci-work --distpath build/ci-dist packaging/digital_wellbeing.spec
winget install --id JRSoftware.InnoSetup.7 -e
$version = (Get-Content VERSION -Raw).Trim()
$configVersion = python -c "import tomllib; print(tomllib.load(open('config.toml', 'rb'))['app']['version'])"
if ($version -ne $configVersion) { throw "config.toml version must match VERSION ($version)." }
& "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe" "/DAppVersion=$version" "/DSourceDir=..\build\ci-dist" "/DPublisherThumbprint=" packaging/windows_installer.iss
```

The installer is written to `build\ci-dist\DigitalWellbeingSetup.exe`. Unsigned local builds are for testing and cannot use automatic updates.

### Build and publish a signed release

`VERSION` is the canonical app version. Keep `config.toml`'s `[app].version` equal to it; startup and CI reject a mismatch. Before creating a version tag, add the matching release entry to `CHANGELOG.md`. For a tag such as `v1.6.1`, configure these GitHub repository Actions values:

- Secret `WINDOWS_SIGNING_CERTIFICATE_PFX_BASE64`: base64-encoded PFX containing the trusted code-signing certificate and private key.
- Secret `WINDOWS_SIGNING_CERTIFICATE_PASSWORD`: PFX password.
- Variable `WINDOWS_SIGNING_CERT_THUMBPRINT`: certificate thumbprint.

Windows CI builds the executable and installer, signs both for version tags, and creates SHA-256 checksum files. Tagged builds fail when signing values are missing or the thumbprint does not match the certificate. CI artifacts are retained for 14 days; publishing a GitHub Release is a maintainer action.

To make a signed build available in the app, publish a GitHub Release for the matching version tag and attach `DigitalWellbeingSetup.exe` and `DigitalWellbeingSetup.exe.sha256`. The updater checks the latest stable release and verifies the download before starting the installer.

## Configuration and data

Edit [config.toml](config.toml) to configure polling and flush intervals, idle timeout, alert thresholds, default limit behavior, retention, app aliases, and default quiz-network policy. `[quiz].online_enabled` and `[quiz].gemini_enabled` both default to `false`. The Settings controls let you opt in for this user. Settings are validated at startup, including the version match with `VERSION`.

By default, packaged databases, backups, and logs are stored under `%LOCALAPPDATA%\DigitalWellbeing`. Source runs use `.wellbeing-runtime` in the project directory. Keep backup copies secure: they contain usage history, app names, settings, and focus labels.

In **Settings → Privacy Center**, you can create a backup, export today’s usage, delete a date range, or delete all history. Existing backup and export files are not removed when history is deleted. The retention setting counts calendar days including today; zero disables automatic cleanup.

To restore a backup, stop the app first. The restore command validates the backup and saves a safety copy of the current database before replacing it:

```powershell
python wellbeing_service.py stop
python wellbeing_service.py restore --backup "C:\path\to\wellbeing-backup.db" --confirm RESTORE
python wellbeing_service.py start
```

The packaged executable accepts the same `stop`, `restore`, and `start` commands. If restoring a corrupt database, keep its database, `-wal`, and `-shm` files together in a safe location before restoring.

## Developer commands

Run the test suite and lint checks:

```powershell
python -m pip install ruff
python -m unittest discover -s tests -v
python -m ruff check .
```

Build the Windows executable:

```powershell
python -m PyInstaller --noconfirm packaging/digital_wellbeing.spec
```

Set `WELLBEING_PORT` to run an isolated instance on another loopback port. For isolated runs, also set `WELLBEING_RUNTIME_DIR` and `WELLBEING_DB_PATH` to separate locations.

## API overview

The API is served locally under `/api`. Mutating requests require the `X-Wellbeing-Token` returned by `/api/session`.

| Endpoint | Purpose |
|---|---|
| `/api/health`, `/api/diagnostics` | Service and database health |
| `/api/today`, `/api/weekly`, `/api/analytics`, `/api/heatmap` | Usage and analytics |
| `/api/limits`, `/api/category-limits`, `/api/schedules` | Limits, category budgets, and schedules |
| `/api/focus`, `/api/goals`, `/api/quiz` | Focus sessions, goals, and extra-time quizzes |
| `/api/tracking/pause`, `/api/tracking/resume` | Pause and resume tracking |
| `/api/privacy/*`, `/api/export` | Backups, deletion, and data export |
| `/api/startup`, `/api/updates/latest` | Windows login startup and update check |

## Project layout

```text
api.py                 Local REST API and dashboard server
autostart.py           Per-user Windows login startup
config.py / config.toml Validated configuration and defaults
db.py                  SQLite schema, migrations, and data access
digital-wellbeing.html Accessible dashboard
packaging/             PyInstaller and Inno Setup definitions
security.py            Local request protection and validation
services.py            Schedules, focus, break, and category logic
tracker.py             Foreground app tracker
updates.py             Verified GitHub release updater
wellbeing_service.py   Background supervisor and CLI
tests/                 Unit, integration, dashboard, and packaging checks
```
