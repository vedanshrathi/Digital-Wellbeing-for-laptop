# Privacy, Security & Compliance Overview (Local Desktop Edition)

Digital Wellbeing is a **local-first desktop application** with no user accounts, tracking cookies, or vendor cloud backend. This document adapts the useful controls from GDPR and ISO 27001:2022 directly to how this codebase actually works—without claiming cloud/SaaS controls that do not exist.

> **Disclaimer:** This is an engineering self-assessment, not legal advice.

---

## 1. GDPR & ISO 27001:2022 Gap Audit Checklist

| Domain | Control Area | Verification Item | Status | Evidence / Gap |
|---|---|---|---|---|
| Privacy & Consent | GDPR Art. 6 & 7 | Cookie banner blocks tracking scripts prior to opt-in. | **N/A** | No cookies, ads, or third-party analytics scripts. Only a `SameSite=Strict`, `HttpOnly` local CSRF session cookie is set on `127.0.0.1`. |
| Transparency | GDPR Art. 13 & 14 | Privacy notice covers collected data, not-collected data, retention, and outbound calls. | **Pass** | Exposed in-app via **Settings → Privacy Center** (`GET /api/privacy/summary`), including optional outbound HTTPS endpoints. |
| User Rights (DSR) | GDPR Art. 15 & 20 | Full structured export of personal data in JSON (plus CSV usage exports). | **Pass** | `GET /api/privacy/export` exports all user-owned SQLite tables as JSON (omitting internal `grant_token` secrets); `GET /api/export` provides CSV/JSON usage exports with formula-injection neutralization. |
| User Rights (DSR) | GDPR Art. 17 | Erasure removes history across all data tables and reclaims freed disk pages. | **Pass** | `POST /api/privacy/delete-range`, `POST /api/privacy/delete-all`, and `prune_old_data()` cover `usage`, `usage_hourly`, `alerts`, `events`, `focus_sessions`, and **`quiz_attempts`**. Full deletion runs SQLite `VACUUM`. *Note: user-created backup files and exported CSV/JSON files are preserved until the user deletes them.* |
| Data Transfer | GDPR Art. 44–46 | SCCs / TIAs for cross-border personal data flows. | **N/A (default)** | No tracked usage data leaves the device. Optional outbound calls send generic RSS topic queries only when online quiz questions are enabled, and send fetched headlines to Gemini only when both Gemini and online questions are enabled and an API key is configured. Update checks are manual. |
| Access Control | ISO 27001:2022 (5.15, 8.5) | Local access restriction & CSRF protection (RBAC/MFA N/A for single-user desktop). | **Partial** | Loopback-only binding (`127.0.0.1`), `Host`/`Origin` validation, `X-Wellbeing-Token` CSRF token, and sliding-window rate limiting are enforced. Multi-user RBAC and MFA are not applicable to a local single-user app. |
| Cryptography | ISO 27001:2022 (8.24) | Encryption in transit and at rest. | **Partial** | Outbound calls (RSS, optional Gemini, GitHub Releases) use HTTPS, and release installers verify SHA-256 + Authenticode. **Gap:** local SQLite DB (`wellbeing.db`) and backups are **not encrypted at rest** by the app (rely on OS full-disk encryption such as BitLocker/FileVault). |
| Vulnerability Mgmt | ISO 27001:2022 (8.8) | Automated linting, tests, and dependency CVE scanning in CI. | **Partial** | GitHub Actions runs `ruff`, `unittest` (53+ tests), and packaged smoke tests. **Gap:** automated dependency CVE scanning (e.g., `pip-audit`) and SAST are not yet configured in CI. |
| Breach Readiness | GDPR Art. 33 / ISO (5.24) | Incident response / breach reporting workflow. | **N/A (local app)** | Single-user local storage without centralized operator custody. Security issues should be reported to the repository maintainer if distributed publicly. |

---

## 2. Technical & Organisational Measures (TOMs) — Actual Implementation

- **Local Isolation & Request Guards (`api.py`, `security.py`):**
  - Backend binds exclusively to loopback (`127.0.0.1`). Remote bind addresses such as `0.0.0.0` are rejected at config validation (`config.py`).
  - Strict `Host` and `Origin` header verification prevents DNS rebinding and cross-origin abuse.
  - State-changing endpoints (`POST`, `PUT`, `PATCH`, `DELETE`) require a per-process cryptographic token (`X-Wellbeing-Token`, compared with `hmac.compare_digest`).
  - Sliding-window rate limiter (`240 req/min` default) and `1 MiB` max request payload limit.
  - Strict `'self'` Content Security Policy, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`.
- **Safe Data Handling & Redaction (`security.py`, `quiz.py`, `api.py`):**
  - CSV exports quote fields and neutralize spreadsheet formula prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`).
  - Quiz Gate math evaluation uses a safe AST allowlist (`ast.parse`), never Python `eval()`.
  - `GET /api/diagnostics/download` strips free-form event titles/bodies, app names, and file paths before export.
  - `GET /api/privacy/export` omits internal single-use `grant_token` secrets.
- **Supply Chain & Recovery (`updates.py`, `db.py`, `wellbeing_service.py`):**
  - Automatic updates require a valid Authenticode signature matching the installed publisher thumbprint plus a verified SHA-256 digest.
  - Backups run via SQLite's online backup API, are verified with `PRAGMA integrity_check` and schema validation, and are written atomically.
  - Single-instance lock and process identity verification prevent accidental termination of unrelated PIDs.
- **Known Gaps (Honest Disclosure):**
  - SQLite database and backup files are stored in plaintext in the OS user-data directory (`%LOCALAPPDATA%\DigitalWellbeing` when packaged, or project dir in source mode).
  - Windows notifications use a native notification-area balloon through the existing `pywin32` dependency; they do not use Windows toast actions.
  - Automated CVE scanning (`pip-audit`) is not yet wired into `.github/workflows/ci.yml`.

---

## 3. Record of Processing Activities (RoPA — GDPR Art. 30 Summary)

| Field | Digital Wellbeing Entry |
|---|---|
| Activity Name | Local Desktop Screen-Time Tracking, Limit Enforcement & Focus Management |
| Controller | The end user operating the app on their own device (no central operator) |
| Data Subjects | Local device user |
| Categories of Data | Foreground process name, hourly/daily duration totals, configured limits/schedules/goals, focus sessions, alert logs, Quiz Gate attempts (topic, answers, score, timestamps) |
| Not Processed | Keystrokes, clipboard, screenshots, full URLs, page titles, incognito browsing, email/account identifiers |
| Lawful Basis | Not applicable for personal household/self-hosted use on the user's own device (if deployed by an employer, employer determines lawful basis under Art. 6) |
| Storage Location | Local SQLite DB (`wellbeing.db`) and rotating logs under `.wellbeing-runtime` or `%LOCALAPPDATA%\DigitalWellbeing` |
| Third-Party / Outbound Calls | **None by default.** Narrow optional HTTPS requests: (1) Google News RSS topic query only after online Quiz Gate is enabled; (2) Gemini API only after both online quiz and Gemini settings are enabled and `WELLBEING_LLM_API_KEY` or `GEMINI_API_KEY` is set; (3) GitHub Releases API on manual update check |
| Retention Period | Configurable via `config.toml` (`privacy.retention_days`, default `90` days; `0` disables automatic pruning). On-demand range and full-history erasure available in Settings |
| Security Measures | Loopback-only API, CSRF token, Host/Origin checks, strict `'self'` CSP, CSV formula neutralization, redacted diagnostics, signed updater verification |

---

## 4. Why a Full DPA, Cookie Banner, and Cloud TOMs Are Not Included

A Data Processing Agreement (GDPR Art. 28), Standard Contractual Clauses (SCCs), WAF, cloud MFA/RBAC, and multi-region encrypted backups apply when an **external vendor processes personal data on a client's behalf on remote servers**.

If Digital Wellbeing ever adds **optional cloud sync**, **hosted dashboards**, or **managed enterprise deployments**, you should:
1. Introduce a formal **DPA + Annex 1 (cloud TOMs) + Annex 2 (sub-processors)** and **SCCs/TIA** where data crosses outside the EEA.
2. Add TLS 1.3, encryption at rest (AES-256 / SQLCipher), RBAC/MFA, immutable audit logs, and automated `pip-audit`/SAST checks before onboarding EU business customers.
