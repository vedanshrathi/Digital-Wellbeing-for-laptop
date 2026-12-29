# Digital Wellbeing implementation report

## Summary

The Windows desktop host, increase-time quiz, signed current-affairs pack support, and local interest learning are implemented on `desktop-quiz-learning`. The work remains local and has not been pushed. The application version remains 1.6.0.

## Desktop application

- The executable opens a pywebview window using Microsoft Edge WebView2. It does not automatically open a browser.
- Closing the window leaves tracking and enforcement running. The first close explains this behavior. Settings offers a graceful quit.
- A named Windows mutex and local events coordinate activation. A second launch restores and focuses the existing window.
- The desktop host verifies the loopback service using a per-instance challenge response. The tracker excludes the verified desktop UI process and its WebView2 descendants.
- The dashboard uses a strict content security policy and no Python `js_api` bridge. Local downloads remain enabled.
- The installer requests a graceful stop before replacement or uninstall and preserves user data. Shutdown failure is surfaced without force-closing processes.

## Quiz and limit policy

- A reached app or category timer offers **Increase time today**. The quiz opens in the desktop window.
- Choose 10, 15, 30, or 60 minutes. Six correct answers out of ten grant the selected time to that timer until local midnight. Five or fewer grant no time.
- The server locks each answer and returns the correct answer, explanation, date, and source after submission. Pending quiz answers are redacted from the structured privacy export.
- Retries use fresh question fingerprints. Reporting replaces a question without penalty. Up to two skips count as incorrect.
- A transactional grant ledger prevents duplicate claims. A successful attempt invalidates other pending attempts for the same timer.
- The optional daily earned-time cap is off by default and starts at 60 minutes when enabled. The server rechecks the allowance at grant time.
- The separate 60-second emergency exit remains available under the existing limit policy.

## Current affairs and interests

Current affairs are off by default. Users can consent and select India, world, science, technology, sports, or economy in Settings. The app fetches signed GitHub Release assets in the background after consent. It validates the Ed25519 signature, question fields, dates, and HTTPS source links. Questions older than 30 days are excluded.

If a verified recent pack is unavailable, the quiz uses generated offline BODMAS questions. Starting a quiz never waits for a network request. The old Google News and Gemini generation paths and legacy quiz grant routes were removed.

Local Thompson sampling uses selected topics, explicit likes and dislikes, and skips. It explores selected topics 20% of the time. Answer correctness does not influence interests. Settings provides reset and delete controls.

No reviewed current-affairs pack has been published as part of this work. Publishing instructions and the signing command are in [README](../README.md#publishing-reviewed-question-packs).

## Data and recovery

Schema v9 adds the signed-pack cache and question records, fingerprints, reports, interest preferences, and the earned-time ledger. Existing quiz attempts and known successful grants are migrated. An existing database is backed up before migration in the database's sibling `backups` directory.

Normal restore preserves today's higher counters, reached locks, extensions, and earned-time ledger. Pending quizzes are invalidated. The explicit v5 rollback remains available for the older application and discards newer limit state. Restore creates a safety backup first.

## Verification

| Check | Result |
| --- | --- |
| Full test suite with browser smoke required | 94 passed |
| Ruff | Passed |
| Browser interaction and quiz keyboard navigation | Passed |
| Windows packaged desktop lifecycle | Passed, including second-launch focus, minimize, close, reopen, and graceful quit |
| Packaged service smoke | Passed, including version, assets, API, backups, limit window, and fresh data paths |
| Inno Setup 6.7.3 compilation | Passed |

Tests cover 5/10 and 6/10 outcomes, repeat claims, retries, reporting, skips, cap enforcement, midnight expiry, restore, migration, offline defaults, signed-pack validation and fallback, and seeded interest sampling. Desktop lifecycle checks used isolated app data on Windows. Physical multi-monitor and exclusive full-screen scenarios were not manually verified.

## Build artifacts

| Artifact | Size |
| --- | --- |
| [DigitalWellbeing.exe](../build/desktop-dist/DigitalWellbeing.exe) | 23.38 MiB |
| [DigitalWellbeingSetup.exe](../build/desktop-installer/DigitalWellbeingSetup.exe) | 24.81 MiB |

The builds are local and unsigned. A production release needs the configured Authenticode signing certificate and checksum assets. WebView2 Evergreen Runtime must be available on the target Windows device.

## Commits

| Commit | Change |
| --- | --- |
| `1ea473e` | Preserved the existing daily quiz and supervisor work as the baseline |
| `f9d0b93` | Added signed packs and transactional earned-time policy |
| `b76efba` | Added the verified Windows desktop host |
| `5fb4ff7` | Integrated quiz and interest settings into the dashboard |
| `a281bea` | Updated documentation |
| `fe0df8a` | Redacted pending quiz exports and improved Inno Setup discovery in CI |
| `003b886` | Added desktop activation and quiz keyboard checks |

## Release readiness

Before distributing publicly, sign the Windows executable and installer, verify the installer on a clean Windows device, and publish a reviewed signed question pack if current affairs are desired. Keep the publisher signing key secure. Without a valid pack, quizzes continue to work offline.
