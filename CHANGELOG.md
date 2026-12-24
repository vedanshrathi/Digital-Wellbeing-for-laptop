# Changelog

## Unreleased

- Make online quiz traffic opt-in, keep connectivity checks off by default, and require a separate Gemini opt-in.
- Use `VERSION` as the canonical application version and reject config drift at startup and in CI.
- Schedule graceful window-close requests across tracker polls so the tracker keeps sampling during the grace period.
- Replace `win10toast` with a native Windows notification-area balloon using the existing `pywin32` dependency.
- Add a per-user Windows installer with Start menu and optional desktop shortcuts, login startup controls, and an opt-in signed release updater.
- Build installer and executable artifacts in Windows CI, sign tagged releases when the configured certificate is available, and publish SHA-256 checksums for both artifacts.
- Resolve the installer executable source path from the repository workspace so Inno Setup finds the CI build output from the script directory.
- Add an isolated, multi-port executable smoke test to Windows CI, build the portable bundle in CI, and retain push artifacts for 14 days.
- Support a validated `WELLBEING_PORT` override for isolated instances and package testing.

- Create verified, uniquely named backups and download them from Privacy Center.
- Add an offline restore command with a safety copy and supervisor lock.
- Remove free-form event content from diagnostic downloads and avoid collecting window titles as app names.
- Apply retention at local date rollover and include focus sessions in history deletion and retention.

- Align category rules across daily usage, historical analytics, and app limits.
- Add category budget and rule management to Analytics.
- Tie insights, heatmaps, and range exports to the selected dates, and add keyboard heatmap navigation.

- Add custom focus durations and complete the app and daily-limit fields for scheduled limits.
- Respect the start day of overnight schedules and announce focus and break windows once per occurrence.
- Reset break reminders after quiet hours, inactivity, or reminder settings changes.

- Improve dashboard keyboard navigation, dialog focus isolation, and mobile access to diagnostics.
- Add reusable setup with validated goals and accessible chart summaries.
- Show hourly activity from midnight, including early-morning usage.

- Use an OS-held supervisor lock, retry launch failures, and allow the tracker to flush on shutdown.
- Support Windows frozen executable service dispatch and per-user data directories.
- Add an isolated supervisor recovery test and document clean Windows bundle builds.

- Invalidate pending tracker writes when history is deleted.
- Persist focus timer pause/resume state, restore sessions after dashboard reload, and complete expired sessions automatically.
- Exclude break sessions from focus-time totals.
- Reject malformed or unexpected browser origins safely.
- Split sampled usage across hour and midnight boundaries and restrict graceful close requests to the foreground window.

## 0.9.0 — 2026-12-24
Completes offline-first UX, scheduling, break reminders, category limits, app drill-down, desktop tray, and packaging support (Phases 6–12):

- **Offline-first charts (`assets/charts.js`)**: Removed external CDN dependencies (Chart.js / Google Fonts) and tightened CSP strictly to `'self'`.
- **Onboarding & App Drill-Down**: Added first-run onboarding modal and clickable app detail modal (14-day total, peak hour, custom alias, category, enforcement mode).
- **Schedules & Break Reminders (`services.py`, DB schema v3)**: Added `schedules` (work focus, break, wind-down quiet hours, weekday/weekend limit overrides), active-time break reminders (eye rest, stretch, hydration), and focus distraction app alerts.
- **Categories & Analytics**: Added `category_limits`, `category_rules`, custom date-range analytics & CSV exports, and period-over-period comparisons.
- **Redacted Diagnostics**: Added `/api/diagnostics/download` with filesystem path and email redaction.
- **Desktop Integration**: Added optional system tray app (`tray.py`), cross-platform login autostart helper (`packaging/install_autostart.py`), and PyInstaller spec (`packaging/digital_wellbeing.spec`).
- **Tests**: Expanded unit and integration test suites to 26 tests covering all new features.

## 0.4.0 — 2026-12-24
Executes Phases 1–5 (and core foundations of Phases 6–9 & 11–12) of the Digital Wellbeing System Roadmap:

### Fixed (Phase 1)
- Fixed Windows `cp1252` `UnicodeEncodeError` crash-loop in DB initialization and logging.
- Fixed disconnected cross-process SSE alerts by introducing a SQLite `events` table polled by `/api/alerts/stream`.
- Replaced synthetic `HOUR_WEIGHTS` heatmap data with real `usage_hourly` queries.
- Fixed `/api/stats` counting disabled limits as exceeded and standardized `>=` limit boundary checks.
- Added atomic alert deduplication backed by `UNIQUE(app_id, date, level)` (with legacy duplicate cleanup on migration).
- Fixed case-sensitive app matching (`Code` / `code` / `code.exe`) with unified `normalize_app_id()`.
- Fixed false `"Tracking active"` status with tracker heartbeat monitoring via `/api/health`.
- Fixed hourly chart label to match the displayed time range.
- Fixed midnight rollover bug by keying `SessionBuffer` by `(app_name, date, hour)`.
- Added missing `seed.py` optional demo-data generator and updated `requirements.txt` (Waitress, no unrestricted `flask-cors` requirement).
- Fixed false limit save confirmations by checking HTTP response status before showing success.

### Security & Privacy (Phase 2)
- Removed unrestricted CORS; added loopback Host/Origin validation, CSP & security headers, rate limiting, and request size limit.
- Added local session token verification (`X-Wellbeing-Token` + `HttpOnly; SameSite=Strict` cookie) for state-changing API endpoints.
- Blocked serving of source code, database, and config files using an explicit static asset allowlist.
- Added strict input validation returning consistent JSON `400` errors with request IDs.
- Replaced unsafe dynamic `innerHTML` interpolation with HTML escaping across the dashboard.
- Added RFC 4180 CSV export with spreadsheet formula-injection neutralization and JSON export.
- Added Privacy Center (collected/not-collected transparency, pause/resume, exclusions, date-range delete, delete-all confirmation, online DB backup).

### Accurate Tracking & Safe Enforcement (Phases 3–4)
- Added Windows/macOS/Linux idle detection (`idle.py`), Windows lock-screen detection, monotonic elapsed-time accounting, and sleep/wake delta clamping.
- Added configurable display aliases and smart default app categories (without labeling browsers unproductive).
- Replaced destructive multi-PID process termination with safe enforcement modes (`notify` default, `gentle_reminder`, `snooze`, `focus_restriction`, opt-in `graceful_close` using single-window `WM_CLOSE` only).

### Architecture, UX & QA (Phases 5–12 Foundations)
- Added `config.toml` + validated `config.py` with UTF-8 rotating file logging.
- Added versioned SQLite schema migrations (`PRAGMA user_version`), indexes, online backup, and integrity check.
- Hardened `wellbeing_service.py` with single-instance lock, PID identity verification, exponential backoff, crash-loop protection, log handle cleanup, and log rotation.
- Upgraded `digital-wellbeing.html` with Overview, Analytics (real heatmap, 7d/30d/90d, categories, insights), Focus Mode timer + history, improved App Limits, Privacy & Settings, Diagnostics, theme toggle, responsive mobile nav, and accessibility improvements.
- Added unit and integration test suites (`tests/`) and GitHub Actions CI workflow (`.github/workflows/ci.yml`).
