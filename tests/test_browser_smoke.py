"""Dev-only Playwright browser smoke test exercising all sections, dialogs, and main controls."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import make_server

import api
import db
from security import LocalTokenManager

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:
    PlaywrightError = Exception
    sync_playwright = None


def _browser_smoke_required() -> bool:
    return (
        os.environ.get("CI", "").strip().lower() in {"1", "true", "yes"}
        or os.environ.get("REQUIRE_BROWSER_SMOKE", "").strip().lower() in {"1", "true", "yes"}
    )


def _launch_browser(pw):
    """Launch headless Chromium using Playwright's browser or local Edge/Chrome fallback."""
    errors: list[str] = []
    for channel in (None, "msedge", "chrome"):
        opts = {"headless": True}
        if channel:
            opts["channel"] = channel
        try:
            return pw.chromium.launch(**opts)
        except PlaywrightError as exc:
            errors.append(f"{channel or 'chromium'}: {exc}")
    msg = "No headless Chromium/Edge/Chrome browser available: " + " | ".join(errors)
    if _browser_smoke_required():
        raise RuntimeError(msg)
    raise unittest.SkipTest(msg)


class TestBrowserSmoke(unittest.TestCase):
    def setUp(self):
        if sync_playwright is None:
            msg = "playwright dev dependency is not installed"
            if _browser_smoke_required():
                self.fail(msg)
            self.skipTest(msg)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

        runtime_dir = Path(self._tmp.name) / "runtime"
        self.runtime_patch = patch.object(api, "RUNTIME_DIR", runtime_dir)
        self.runtime_patch.start()
        self.addCleanup(self.runtime_patch.stop)

        self.logging_patch = patch.object(api, "setup_logging", return_value=logging.getLogger("test-browser-api"))
        self.logging_patch.start()
        self.addCleanup(self.logging_patch.stop)

        db_path = Path(self._tmp.name) / "smoke.db"
        db.set_db_path(db_path)
        db.init_db()
        self._seed_sample_data()

        self.tokens = LocalTokenManager("smoke-test-token")
        # Bind ephemeral port first via WSGI server, then enforce that exact port in app guards.
        self.flask_app = api.create_app(
            token_manager=self.tokens,
            enable_rate_limit=False,
            require_token=True,
            expected_port=None,
        )
        self.server = make_server("127.0.0.1", 0, self.flask_app, threaded=True)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        stop_ev = self.flask_app.config.get("WELLBEING_STOP_EVENT")
        if stop_ev is not None:
            stop_ev.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _seed_sample_data(self):
        today = date.today()
        yesterday = (today - timedelta(days=1)).isoformat()
        today_str = today.isoformat()
        with db.get_connection() as con:
            con.execute(
                "INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)",
                ("Google Chrome", today_str, 1200),
            )
            con.execute(
                "INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)",
                ("Code", today_str, 900),
            )
            con.execute(
                "INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)",
                ("Google Chrome", yesterday, 1800),
            )
            con.execute(
                "INSERT INTO usage_hourly (app_name, date, hour, seconds) VALUES (?, ?, ?, ?)",
                ("Google Chrome", today_str, 10, 1200),
            )
        db.upsert_limit("Google Chrome", 10, True, "notify", "Browsing")
        db.set_user_setting("onboarding_done", False)

    def test_all_sections_dialogs_and_main_controls_without_console_errors(self):
        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_requests: list[str] = []
        server_errors: list[str] = []

        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                page = context.new_page()

                def _on_console(msg):
                    if msg.type != "error":
                        return
                    loc_url = (msg.location or {}).get("url", "")
                    if loc_url.endswith("/favicon.ico"):
                        return
                    console_errors.append(f"{msg.text} ({loc_url})" if loc_url else msg.text)

                page.on("console", _on_console)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "requestfailed",
                    lambda req: failed_requests.append(f"{req.url}: {req.failure}")
                    if "/api/alerts/stream" not in req.url
                    else None,
                )
                page.on(
                    "response",
                    lambda resp: server_errors.append(f"{resp.status} {resp.url}") if resp.status >= 500 else None,
                )

                doc_resp = page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
                csp = (doc_resp.headers or {}).get("content-security-policy", "")
                self.assertIn("script-src 'self'", csp)
                self.assertIn("script-src-attr 'none'", csp)
                self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)

                # 1. Onboarding modal opens automatically on Step 1, walks through 3 steps, lists detected apps only
                page.locator("#onboarding-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#ob-step-1").wait_for(state="visible", timeout=3000)
                page.locator("#ob-next-btn").click()
                page.locator("#ob-step-2").wait_for(state="visible", timeout=3000)
                page.fill("#ob-goal", "240")
                page.locator("#ob-next-btn").click()
                page.locator("#ob-step-3").wait_for(state="visible", timeout=3000)
                ob_apps_text = page.locator("#ob-apps-list").inner_text()
                self.assertIn("Code", ob_apps_text)
                self.assertNotIn("YouTube", ob_apps_text)
                page.locator("#ob-finish-btn:has-text('Finish with 0 timers')").wait_for(state="visible", timeout=3000)
                page.locator("#ob-finish-btn").click()
                page.locator("#onboarding-modal").wait_for(state="hidden", timeout=5000)

                # 2. Phone-style Home: Goal Ring, Focus & Bedtime toggles, Weekly chart, Top Apps + Timer sheet
                page.locator("#sec-overview.active").wait_for(state="visible", timeout=5000)
                page.locator("#home-goal-progress").wait_for(state="visible", timeout=5000)
                page.locator("#homeWeeklyChart").wait_for(state="visible", timeout=5000)
                page.locator("#today-app-list .home-app-row").first.wait_for(state="visible", timeout=5000)

                page.locator("#pause-toggle-btn").click()
                page.locator("#pause-toggle-btn:has-text('Resume')").wait_for(state="visible", timeout=5000)
                page.locator("#pause-toggle-btn").click()
                page.locator("#pause-toggle-btn:has-text('Pause')").wait_for(state="visible", timeout=5000)

                # Home Focus quick toggle
                page.locator("#home-focus-toggle").click()
                page.locator("#home-focus-end").wait_for(state="visible", timeout=5000)
                page.locator("#home-focus-toggle").click()  # Pause
                page.locator("#home-focus-toggle:has-text('Resume')").wait_for(state="visible", timeout=5000)
                page.locator("#home-focus-end").click()
                page.locator("#home-focus-end").wait_for(state="hidden", timeout=5000)

                # Home Bedtime toggle & editable times
                page.fill("#home-bedtime-start", "23:00")
                page.fill("#home-bedtime-end", "06:30")
                if not page.locator("#home-bedtime-toggle").is_checked():
                    page.locator("label:has(#home-bedtime-toggle)").click()
                page.locator("#home-bedtime-save").click()
                page.locator("#home-bedtime-status:has-text('On · 23:00 to 06:30')").wait_for(state="visible", timeout=5000)

                # Reached limits offer the desktop quiz and explain emergency access.
                chrome_reached_btn = page.locator("#today-app-list button[data-action='open-reached-info'][data-app='Google Chrome']")
                chrome_reached_btn.wait_for(state="visible", timeout=5000)
                chrome_reached_btn.click()
                page.locator("#timer-sheet-modal.show").wait_for(state="visible", timeout=5000)
                sheet_text = page.locator("#timer-sheet-body").inner_text()
                self.assertIn("Midnight", sheet_text)
                self.assertIn("emergency exit", sheet_text.lower())
                page.locator("#timer-sheet-body button:has-text('Increase time today')").click()
                page.locator("#quiz-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("[data-quiz-extra='10']").click()
                page.locator("[data-quiz-action='start']").click()
                page.locator("[data-quiz-opt='0']").first.wait_for(state="visible", timeout=5000)
                page.keyboard.press("Tab")
                self.assertTrue(page.evaluate("document.querySelector('#quiz-modal').contains(document.activeElement)"))
                page.keyboard.press("1")
                page.locator("#quiz-modal-body:has-text('Correct answer:')").wait_for(state="visible", timeout=5000)
                page.locator("#quiz-modal button:has-text('Close')").click()
                page.locator("#timer-sheet-modal").wait_for(state="hidden", timeout=3000)

                # Unreached app ("Code") gets Set timer sheet with Phase 1 names
                page.locator("#today-app-list button[data-action='open-timer-sheet'][data-app='Code']").click()
                page.locator("#timer-sheet-modal.show").wait_for(state="visible", timeout=5000)
                mode_labels = page.locator("#timer-sheet-mode option").all_inner_texts()
                self.assertEqual(mode_labels, ["Remind me", "Make me wait", "Block"])
                page.locator("#timer-sheet-body button[data-timer-preset='30']").click()
                page.locator("#timer-sheet-body button:has-text('Save timer')").click()
                page.locator("#timer-sheet-modal").wait_for(state="hidden", timeout=5000)

                page.locator("#export-dropdown > button").click()
                page.locator("#export-dropdown.open").wait_for(state="visible", timeout=3000)
                page.keyboard.press("Escape")

                # App detail modal opens and renders mini 14-day chart
                page.locator("#today-app-list button[data-app-detail]").first.click()
                page.locator("#app-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#app-detail-chart").wait_for(state="visible", timeout=5000)
                page.locator("#app-modal button:has-text('Close')").click()
                page.locator("#app-modal").wait_for(state="hidden", timeout=5000)

                # 3. Stats section (Daily Trend, Hourly Activity, Heatmap)
                page.locator("button.nav-item[data-sec='analytics']").click()
                page.locator("#sec-analytics.active").wait_for(state="visible", timeout=5000)
                page.select_option("#range-select", "30")
                page.locator("#trend-badge:has-text('30 days')").wait_for(state="visible", timeout=5000)
                page.locator("#dayChart").wait_for(state="visible", timeout=5000)
                page.locator("#hourlyChart").wait_for(state="visible", timeout=5000)
                page.locator("#heatmap-grid .hm-cell").first.wait_for(state="visible", timeout=5000)

                # 4. Full Focus section (reached via Home Focus card link) & timer lifecycle
                page.locator("button.nav-item[data-sec='overview']").click()
                page.locator("#sec-overview button[data-sec='focus']").click()
                page.locator("#sec-focus.active").wait_for(state="visible", timeout=5000)
                page.locator("#timer-start-btn").click()
                page.locator("#timer-pause-btn:enabled").wait_for(state="visible", timeout=5000)
                page.locator("#timer-pause-btn").click()
                page.locator("#timer-stop-btn").click()
                page.locator("#timer-stop-btn:disabled").wait_for(state="visible", timeout=5000)

                # 5. App Timers section & adding/updating a timer
                page.locator("button.nav-item[data-sec='limits']").click()
                page.locator("#sec-limits.active").wait_for(state="visible", timeout=5000)
                page.locator("#limits-list .limit-item").first.wait_for(state="visible", timeout=5000)
                page.fill("#new-app-name", "notepad")
                page.locator("#sec-limits button:has-text('Add Limit')").click()
                notepad_row = page.locator("#limits-list .limit-item", has_text="notepad")
                notepad_row.wait_for(state="visible", timeout=5000)
                notepad_row.locator("button.preset-btn:has-text('30')").click()
                page.locator("#sec-limits button:has-text('Save All Limits')").click()

                # 6. Settings section, Advanced drawer, & Review setup modal reopen
                page.locator("button.nav-item[data-sec='settings']").click()
                page.locator("#sec-settings.active").wait_for(state="visible", timeout=5000)
                page.locator("#sec-settings button:has-text('Save Goals')").click()
                page.locator("#advanced-settings-drawer summary").click()
                page.locator("#privacy-summary .kv-row").first.wait_for(state="visible", timeout=5000)
                page.locator("#sec-settings button:has-text('Review setup')").click()
                page.locator("#onboarding-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#onboarding-modal button:has-text('Skip')").click()
                page.locator("#onboarding-modal").wait_for(state="hidden", timeout=5000)

                # 7. App Health section via status pill
                page.locator("#status-pill").click()
                page.locator("#sec-diagnostics.active").wait_for(state="visible", timeout=5000)
                page.locator("#diag-body .kv-row").first.wait_for(state="visible", timeout=5000)

                # 8. Command palette dialog & theme toggle
                page.locator("button[aria-label='Open command palette']").click()
                page.locator("#cmdk-modal.show").wait_for(state="visible", timeout=3000)
                page.fill("#cmdk-input", "Focus")
                page.keyboard.press("Escape")
                page.locator("#cmdk-modal").wait_for(state="hidden", timeout=3000)

                initial_theme = page.locator("html").get_attribute("data-theme")
                page.locator("#theme-btn").click()
                flipped_theme = page.locator("html").get_attribute("data-theme")
                self.assertNotEqual(initial_theme, flipped_theme)
                page.locator("#theme-btn").click()
                self.assertEqual(page.locator("html").get_attribute("data-theme"), initial_theme)

                # 9. Motion pauses ONLY on page hidden (visibilitychange), never on window blur
                hidden_after_blur = page.evaluate("""() => {
                  window.dispatchEvent(new Event('blur'));
                  return document.documentElement.classList.contains('page-hidden');
                }""")
                self.assertFalse(hidden_after_blur)
                visibility_states = page.evaluate("""() => {
                  let mockHidden = true;
                  Object.defineProperty(document, 'hidden', { configurable: true, get: () => mockHidden });
                  document.dispatchEvent(new Event('visibilitychange'));
                  const whileHidden = document.documentElement.classList.contains('page-hidden');
                  mockHidden = false;
                  document.dispatchEvent(new Event('visibilitychange'));
                  const afterVisible = document.documentElement.classList.contains('page-hidden');
                  return { whileHidden, afterVisible };
                }""")
                self.assertTrue(visibility_states["whileHidden"])
                self.assertFalse(visibility_states["afterVisible"])
            finally:
                browser.close()

        self.assertEqual(console_errors, [], f"Browser console errors: {console_errors}")
        self.assertEqual(page_errors, [], f"Uncaught page errors: {page_errors}")
        self.assertEqual(failed_requests, [], f"Failed requests: {failed_requests}")
        self.assertEqual(server_errors, [], f"HTTP 5xx responses: {server_errors}")

    def test_onboarding_first_run_empty_state_and_zero_default_limits(self):
        with db.get_connection() as con:
            con.execute("DELETE FROM usage")
            con.execute("DELETE FROM usage_hourly")
            con.execute("DELETE FROM limits")
            con.execute("DELETE FROM events")
        db.set_user_setting("onboarding_done", False)

        console_errors: list[str] = []
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            try:
                page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error" and not ((msg.location or {}).get("url", "").endswith("/favicon.ico"))
                    else None,
                )
                page.goto(f"http://127.0.0.1:{self.port}/", wait_until="domcontentloaded")
                page.locator("#onboarding-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#ob-next-btn").click()
                page.locator("#ob-step-2").wait_for(state="visible", timeout=3000)
                page.locator("#ob-next-btn").click()
                page.locator("#ob-step-3").wait_for(state="visible", timeout=3000)
                empty_msg = page.locator("#ob-apps-empty").inner_text()
                self.assertIn("No apps have been detected", empty_msg)
                self.assertNotIn("YouTube", empty_msg)
                page.locator("#ob-finish-btn:has-text('Finish with 0 timers')").wait_for(state="visible", timeout=3000)
                page.locator("#ob-finish-btn").click()
                page.locator("#onboarding-modal").wait_for(state="hidden", timeout=5000)
            finally:
                browser.close()

        self.assertEqual(console_errors, [])
        self.assertEqual(db.get_all_limits(), [])


class TestBrowserSmokeCIStrictness(unittest.TestCase):
    def test_missing_browser_or_playwright_fails_instead_of_skipping_in_ci(self):
        with (patch.dict("os.environ", {"REQUIRE_BROWSER_SMOKE": "1"}, clear=False),
              patch.object(sys.modules[__name__], "sync_playwright", None)):
            inst = TestBrowserSmoke("test_all_sections_dialogs_and_main_controls_without_console_errors")
            with self.assertRaises(AssertionError):
                inst.setUp()
