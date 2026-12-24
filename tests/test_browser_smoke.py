"""Dev-only Playwright browser smoke test exercising all sections, dialogs, and main controls."""

from __future__ import annotations

import logging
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
    raise unittest.SkipTest("No headless Chromium/Edge/Chrome browser available: " + " | ".join(errors))


@unittest.skipUnless(sync_playwright is not None, "playwright dev dependency is not installed")
class TestBrowserSmoke(unittest.TestCase):
    def setUp(self):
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
        db.upsert_limit("Google Chrome", 60, True, "notify", "Browsing")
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

                # 1. Onboarding modal opens automatically on first run and saves cleanly
                page.locator("#onboarding-modal.show").wait_for(state="visible", timeout=5000)
                page.fill("#ob-goal", "240")
                page.locator("#onboarding-modal button.btn-accent").click()
                page.locator("#onboarding-modal").wait_for(state="hidden", timeout=5000)

                # 2. Overview section & topbar controls
                page.locator("#sec-overview.active").wait_for(state="visible", timeout=5000)
                page.locator("#today-app-list .app-row").first.wait_for(state="visible", timeout=5000)
                page.locator("#ringChart").wait_for(state="visible", timeout=5000)
                page.locator("#hourlyChart").wait_for(state="visible", timeout=5000)

                page.locator("#pause-toggle-btn").click()
                page.locator("#pause-toggle-btn:has-text('Resume')").wait_for(state="visible", timeout=5000)
                page.locator("#pause-toggle-btn").click()
                page.locator("#pause-toggle-btn:has-text('Pause')").wait_for(state="visible", timeout=5000)

                page.locator("#export-dropdown > button").click()
                page.locator("#export-dropdown.open").wait_for(state="visible", timeout=3000)
                page.keyboard.press("Escape")
                page.locator("#overview-insight").click()

                # App detail modal opens and renders mini 14-day chart
                page.locator("#today-app-list .app-row").first.click()
                page.locator("#app-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#app-detail-chart").wait_for(state="visible", timeout=5000)
                page.locator("#app-modal button:has-text('Close')").click()
                page.locator("#app-modal").wait_for(state="hidden", timeout=5000)

                # 3. Analytics section
                page.locator("button.nav-item[data-sec='analytics']").click()
                page.locator("#sec-analytics.active").wait_for(state="visible", timeout=5000)
                page.select_option("#range-select", "30")
                page.locator("#trend-badge:has-text('30 days')").wait_for(state="visible", timeout=5000)
                page.locator("#dayChart").wait_for(state="visible", timeout=5000)
                page.locator("#heatmap-grid .hm-cell").first.wait_for(state="visible", timeout=5000)

                # 4. Focus section & timer lifecycle
                page.locator("button.nav-item[data-sec='focus']").click()
                page.locator("#sec-focus.active").wait_for(state="visible", timeout=5000)
                page.locator("#timer-start-btn").click()
                page.locator("#timer-pause-btn:enabled").wait_for(state="visible", timeout=5000)
                page.locator("#timer-pause-btn").click()
                page.locator("#timer-stop-btn").click()
                page.locator("#timer-stop-btn:disabled").wait_for(state="visible", timeout=5000)

                # 5. Limits section & adding/updating a limit
                page.locator("button.nav-item[data-sec='limits']").click()
                page.locator("#sec-limits.active").wait_for(state="visible", timeout=5000)
                page.locator("#limits-list .limit-item").first.wait_for(state="visible", timeout=5000)
                page.fill("#new-app-name", "notepad")
                page.locator("#sec-limits button:has-text('Add Limit')").click()
                notepad_row = page.locator("#limits-list .limit-item", has_text="notepad")
                notepad_row.wait_for(state="visible", timeout=5000)
                notepad_row.locator("button.preset-btn:has-text('30')").click()
                page.locator("#sec-limits button:has-text('Save All Limits')").click()

                # 6. Settings & Privacy section + Review setup modal reopen
                page.locator("button.nav-item[data-sec='settings']").click()
                page.locator("#sec-settings.active").wait_for(state="visible", timeout=5000)
                page.locator("#privacy-summary .kv-row").first.wait_for(state="visible", timeout=5000)
                page.locator("#sec-settings button:has-text('Save Goals')").click()
                page.locator("#sec-settings button:has-text('Review setup')").click()
                page.locator("#onboarding-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#onboarding-modal button:has-text('Skip')").click()
                page.locator("#onboarding-modal").wait_for(state="hidden", timeout=5000)

                # 7. Diagnostics section via status pill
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

                # 9. Quiz dialog (present on baseline phase-1-limits before Phase 2 removes quiz unlocks)
                page.evaluate("() => openQuizModal('Google Chrome')")
                page.locator("#quiz-modal.show").wait_for(state="visible", timeout=5000)
                page.locator("#quiz-modal button:has-text('Close')").click()
                page.locator("#quiz-modal").wait_for(state="hidden", timeout=3000)
            finally:
                browser.close()

        self.assertEqual(console_errors, [], f"Browser console errors: {console_errors}")
        self.assertEqual(page_errors, [], f"Uncaught page errors: {page_errors}")
        self.assertEqual(failed_requests, [], f"Failed requests: {failed_requests}")
        self.assertEqual(server_errors, [], f"HTTP 5xx responses: {server_errors}")
