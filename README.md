# Digital Wellbeing

A local-first desktop app for tracking screen time, setting app and category limits, and building focus habits. It uses Python, SQLite, Flask/Waitress, and a Windows desktop window powered by pywebview and WebView2.

## Features

- Track foreground app usage, idle time, pauses, and daily totals.
- View trends, hourly activity, categories, goals, and focus sessions.
- Set per-app and category budgets, schedules, and custom app category rules.
- Choose Remind me, Make me wait, or Block for each limit.
- Optionally request a graceful window close with Block. The app never terminates a process.
- Earn extra time through a ten-question quiz in the desktop window.
- Pause tracking, exclude apps, export data, and create or restore database backups.
- Start automatically at Windows sign-in and check for signed Windows updates from Settings.

Tracking and dashboard data stay on the device. The tracker records foreground app names and time. It does not record keystrokes, screenshots, or browsing history. Current affairs are off by default. If you consent in Settings and select topics, the app checks GitHub for a signed question pack in the background. Quizzes immediately use offline arithmetic when a verified recent pack is unavailable. No Google News or Gemini requests are made. The updater contacts GitHub only when you manually check for updates.

## How limits work

- **Remind me** sends a notification when the limit is reached.
- **Make me wait** shows a ten-second breathing pause. Once completed, it allows continued use that day.
- **Block** shows a limit window while the limited app is in the foreground, until local midnight.
- **Request window close** is a separate opt-in for Block. On Windows it sends a normal close request to the foreground window after a short grace period. Save prompts remain available.
- Every limit window offers an emergency exit after a 60-second wait. It lifts the selected limit for 15 minutes or until midnight, whichever comes first. Exits can be repeated. The window and Limits screen show the number of completed exits today. Starts and grants are logged locally.
- **Increase time today** opens the desktop quiz for the selected app or category timer. Choose 10, 15, 30, or 60 minutes. Answer at least 6 of 10 correctly to add that time until midnight. Answers are locked on submission and feedback appears below each question. Failed attempts can be retried with fresh questions. You can skip at most two questions, which count as incorrect. Reporting a question replaces it without penalty. The emergency exit remains separate.
- An optional daily cap on earned time applies across all timers. It is off by default and starts at 60 minutes when enabled. Settings also lets you select current-affairs topics, reset learned interests, or delete interest data. Likes, dislikes, and skips influence local recommendations. Correct answers do not.

The limit window runs in a separate Tk process. On Windows it uses the monitor containing the target window and hides when another app becomes foreground. It installs no keyboard hooks and leaves Task Manager and app switching available. Exclusive full-screen applications may cover the window. If the window crashes, the tracker retries while the limit applies. Protected system apps remain available. If the supervisor gives up restarting the tracker, it sends a warning notification and the dashboard shows that limits are not being enforced. Restart Digital Wellbeing and check Diagnostics.

Reached limits remain in effect for the rest of the local day unless you earn extra time or use the emergency exit. You can save weaker settings for tomorrow, and stricter limits take effect when reached. Snooze and override cannot lift a reached limit. Pausing history leaves active limit counters running. Excluding a limited app takes effect the next day. Deleting history remains available and keeps only today's app/time counters needed for active limits until midnight. Local emergency records and existing backups remain.

Schema version 9 backs up an existing database before migration. Legacy reminders and focus restrictions map to Remind me, and snooze maps to Make me wait. A legacy graceful-close mode maps to Block with its close preference enabled. Scheduled limits follow the same mapping. Migration backups are stored in a `backups` folder beside the database. A v6 database that already converted a focus restriction to Block has no record of the original mode. Review those Block limits manually.

### Limit policy test coverage

| Route or behavior | Test in `tests/test_limit_policy.py` |
| --- | --- |
| Edit, disable, zero, delete app limits | `test_all_mutation_routes_keep_reached_decisions_at_each_level` |
| Category limits, rules and app metadata | `test_all_mutation_routes_keep_reached_decisions_at_each_level` |
| Schedule create, toggle and delete | `test_all_mutation_routes_keep_reached_decisions_at_each_level` |
| Snooze, override, pause, resume, exclusions and history deletion | `test_all_mutation_routes_keep_reached_decisions_at_each_level` |
| Stricter and weaker changes | `test_stricter_changes_apply_immediately_weaker_changes_wait` |
| Privacy counters and next-day exclusions | `test_privacy_pause_and_exclusion_keep_only_required_counters` |
| Wait, sleep gaps, restart persistence and scoped emergency grants | `test_wait_sleep_restart_and_emergency_scope` |
| Midnight and migration backup | `test_midnight_splits_counters_and_clears_old_locks`, `test_v5_migration_backs_up_and_maps_legacy_modes` |
| Close opt-in and retired legacy quiz routes | `test_close_opt_in_is_separate_and_revocable`, `test_legacy_quiz_grants_are_retired` |

### Local control and limits

This is a self-control tool. The following actions can bypass or interrupt enforcement.

| Action | Behavior |
| --- | --- |
| Edit configuration or protected/excluded app lists | Local configuration can exempt apps or change tracking after restart. |
| Stop the tracker or supervisor | Enforcement can stop. The supervisor retries tracker crashes and warns when it gives up. |
| Close or crash the overlay | The tracker retries while the limit applies. Repeated interference can interrupt the window. |
| Change the system clock or time zone | Local day boundaries and countdowns can change. |
| Rename an executable | App limits use normalized process names. A renamed executable may have a different identity. |
| Restore an older database | Normal restore retains today's counters and locks. Explicit v5 rollback discards newer limit state. |
| Reinstall or remove local data | Preserved data retains state. Deleting the database resets it. |
| Edit SQLite directly | Local database access can change counters, locks and settings. |
| Use exclusive full-screen software | It may obscure the limit window. |

The app leaves Task Manager and normal app switching available. Protected apps are intentionally exempt.

## Run from source

Use Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python wellbeing_service.py open
```

The desktop window requires Microsoft Edge WebView2 Evergreen Runtime. Closing the window leaves tracking and limits running. Use **Quit Digital Wellbeing** in Settings to stop them. A second launch focuses the existing window. To stop background services from the command line:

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

On Windows, install the project dependencies, PyInstaller, and Inno Setup 6:

```powershell
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --workpath build/ci-work --distpath build/ci-dist packaging/digital_wellbeing.spec
winget install --id JRSoftware.InnoSetup -e
$version = (Get-Content VERSION -Raw).Trim()
$configVersion = python -c "import tomllib; print(tomllib.load(open('config.toml', 'rb'))['app']['version'])"
if ($version -ne $configVersion) { throw "config.toml version must match VERSION ($version)." }
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" "/DAppVersion=$version" "/DSourceDir=..\build\ci-dist" "/DPublisherThumbprint=" packaging/windows_installer.iss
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

Edit [config.toml](config.toml) to configure polling, idle timeout, alerts, default limits, retention, and app aliases. Settings are validated at startup, including the version match with `VERSION`. Quiz consent and the optional daily cap are stored locally in Settings.

By default, packaged databases, backups, and logs are stored under `%LOCALAPPDATA%\DigitalWellbeing`. Source runs use `.wellbeing-runtime` in the project directory. Keep backup copies secure: they contain usage history, app names, settings, and focus labels.

In **Settings → Privacy Center**, you can create a backup, export today’s usage, delete a date range, or delete all history. Existing backup and export files are not removed when history is deleted. The retention setting counts calendar days including today; zero disables automatic cleanup.

To restore a backup, stop the app first. The restore command validates the backup and saves a safety copy of the current database before replacing it:

```powershell
python wellbeing_service.py stop
python wellbeing_service.py restore --backup "C:\path\to\wellbeing-backup.db" --confirm RESTORE
python wellbeing_service.py start
```

Normal restore preserves today's higher counters, reached locks and earned extra time. Schema v9 creates a verified backup in the database's sibling `backups` directory before migrating. It preserves existing extensions and records known successful grants in the daily ledger. Normal restore also preserves today's earned-time total. Pending quizzes are invalidated on restore. To roll back to a v5 backup for the older application, stop all app processes and use the explicit rollback option.

```powershell
python wellbeing_service.py restore --backup "C:\path\to\v5-backup.db" --confirm RESTORE --rollback-to-v5
```

This replaces the database with the v5 snapshot and discards newer limit state. Run the older application version afterward. Starting the current version migrates the database again. Both restore paths save a safety backup first.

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
| `/api/focus`, `/api/goals` | Focus sessions and goals |
| `/api/limits/quiz/*` | Start, answer, skip, report, and finish a timer quiz |
| `/api/quiz/preferences`, `/api/quiz/feedback`, `/api/quiz/interests/reset` | Local consent, topic feedback, and reset |
| `/api/tracking/pause`, `/api/tracking/resume` | Pause and resume tracking |
| `/api/privacy/*`, `/api/export` | Backups, deletion, and data export |
| `/api/startup`, `/api/updates/latest` | Windows login startup and update check |

## Project layout

```text
api.py                 Local REST API and dashboard server
autostart.py           Per-user Windows login startup
config.py / config.toml Validated configuration and defaults
db.py                  SQLite schema, migrations, and data access
desktop_ui.py / desktop_identity.py Windows window and local service identity
digital-wellbeing.html Accessible dashboard
limit_quiz.py / question_sources.py / quiz_learning.py Quiz policy, signed packs, and local interests
packaging/             PyInstaller and Inno Setup definitions
security.py            Local request protection and validation
services.py            Schedules, focus, break, and category logic
tracker.py             Foreground app tracker
updates.py             Verified GitHub release updater
wellbeing_service.py   Background supervisor and CLI
tests/                 Unit, integration, dashboard, and packaging checks
```

## Publishing reviewed question packs

Current affairs require explicit user consent and a selected topic. The app fetches
`wellbeing-current-affairs-v1.json` and its raw Ed25519 signature
`wellbeing-current-affairs-v1.json.sig` from the latest GitHub Release. It validates
the pinned public key, question fields, source links and dates. Questions older
than 30 days are ignored. A failed refresh uses offline arithmetic. The first quiz
can use arithmetic while a background refresh runs.

Create a JSON file with `version` set to 1, an ISO `published_at` date, and a
`questions` array. Each question
needs a unique `id`, a selected `topic` from india, world, science, technology,
sports or economy, `question`, four distinct `options`, a zero-based
`correct_index`, an `explanation`, an ISO `date`, and an HTTPS `source` link.
Review the facts and source rights before publishing.

On the Windows account holding the publisher key, sign the reviewed file with

```powershell
python tools/publish_question_pack.py sign --pack wellbeing-current-affairs-v1.json
```

Attach both files to the latest GitHub Release. The signing key is protected by
Windows DPAPI under `%LOCALAPPDATA%\DigitalWellbeing\pack-signing`. Keep a secure
recovery strategy for that Windows account. The public key in
`pack-public-key.txt` must match the signing key. If the key is lost, create a new
key on a trusted account and release an app update with the new public key before
publishing packs. No reviewed pack is included in this repository.

## Desktop behavior

The window uses the loopback Flask service and verifies its per-instance identity.
WebView2 is installed separately. If it is missing, install the Microsoft
[Evergreen Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) and
reopen the app. Downloads for local exports are enabled. Source links in quiz
feedback can be copied. Updates and uninstall request a graceful shutdown before
replacing files and preserve the user data directory. A failed shutdown must be
resolved before retrying.
