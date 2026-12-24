"""Integration tests covering migrations, cross-process alerts, API security, privacy, and reports."""

from __future__ import annotations

import logging
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import alerts
import api
import db
from security import LocalTokenManager


class TestIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.runtime_patch = patch.object(api, "RUNTIME_DIR", Path(self._tmp.name) / "runtime")
        self.runtime_patch.start()
        self.logging_patch = patch.object(api, "setup_logging", return_value=logging.getLogger("test-api"))
        self.logging_patch.start()
        self.db_path = Path(self._tmp.name) / "test_wellbeing.db"
        db.set_db_path(self.db_path)
        db.init_db()
        self.tokens = LocalTokenManager("test-token-123")
        self.app = api.create_app(token_manager=self.tokens, enable_rate_limit=False, require_token=True)
        self.client = self.app.test_client()
        self.auth_headers = {"X-Wellbeing-Token": "test-token-123"}

    def tearDown(self):
        self.logging_patch.stop()
        self.runtime_patch.stop()
        self._tmp.cleanup()

    def test_verified_backup_download_and_offline_restore(self):
        headers = self.auth_headers
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("First", today, 60))
        first = self.client.post("/api/privacy/backup", headers=headers).get_json()
        second = self.client.post("/api/privacy/backup", headers=headers).get_json()
        self.assertTrue(first["verified"])
        self.assertNotEqual(first["filename"], second["filename"])
        self.assertEqual(len(self.client.get("/api/privacy/backups").get_json()), 2)
        response = self.client.get("/api/privacy/backups/" + first["filename"])
        self.assertEqual(response.status_code, 200)
        response.close()
        with db.get_connection() as con:
            con.execute("DELETE FROM usage")
        backup = Path(self._tmp.name) / "runtime" / "backups" / first["filename"]
        safety = db.restore_database(backup, Path(self._tmp.name) / "safety")
        self.assertTrue(safety.is_file())
        self.assertEqual(db.get_today_usage()[0]["app_name"], "First")
        invalid = Path(self._tmp.name) / "invalid.db"
        invalid.write_text("invalid", encoding="utf-8")
        with self.assertRaises(sqlite3.Error):
            db.restore_database(invalid, Path(self._tmp.name) / "safety")
        self.assertEqual(len(db.get_today_usage()), 1)

    def test_diagnostics_download_omits_private_event_content(self):
        db.publish_event("alert", "PrivateApp", "warn", "PrivateApp", "C:/Users/Person/secret")
        data = self.client.get("/api/diagnostics/download").get_data(as_text=True)
        self.assertNotIn("PrivateApp", data)
        self.assertNotIn("secret", data)
        self.assertIn('"alert"', data)

    def test_range_deletion_removes_related_history(self):
        today = date.today().isoformat()
        db.publish_event("alert", "PrivateApp")
        db.start_focus_session(25, label="Private label")
        attempt = db.create_quiz_attempt(
            "Google Chrome",
            mode="bodmas",
            topic="bodmas",
            difficulty="easy",
            requested_extra_mins=15,
            questions=[{"question": "1+1", "options": ["1", "2", "3", "4"], "correct_index": 1, "kind": "bodmas"}],
            pass_threshold=1,
        )
        result = self.client.post("/api/privacy/delete-range", json={"start": today, "end": today},
                                  headers=self.auth_headers).get_json()
        self.assertEqual(result["events_deleted"], 1)
        self.assertEqual(result["focus_deleted"], 1)
        self.assertEqual(result["quiz_deleted"], 1)
        self.assertEqual(db.get_focus_sessions(), [])
        self.assertIsNone(db.get_quiz_attempt(attempt["attempt_id"]))

    def test_full_privacy_export_and_erasure_and_summary(self):
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("Chrome", today, 120))
        attempt = db.create_quiz_attempt(
            "Google Chrome",
            mode="bodmas",
            topic="bodmas",
            difficulty="easy",
            requested_extra_mins=15,
            questions=[{"question": "2+2", "options": ["3", "4", "5", "6"], "correct_index": 1, "kind": "bodmas"}],
            pass_threshold=1,
        )
        db.finalize_quiz_attempt(
            attempt["attempt_id"],
            answers=[1],
            score=1,
            passed=True,
            grant_token="secret-grant-xyz",
            grant_expires_at=today + "T23:59:59Z",
        )

        summary = self.client.get("/api/privacy/summary").get_json()
        self.assertIn("outbound_network", summary)
        self.assertTrue(any("Quiz Gate" in item for item in summary["collected_data"]))

        resp = self.client.get("/api/privacy/export")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
        raw = resp.get_data(as_text=True)
        self.assertNotIn("secret-grant-xyz", raw)
        payload = resp.get_json()
        self.assertEqual(len(payload["data"]["usage"]), 1)
        self.assertEqual(len(payload["data"]["quiz_attempts"]), 1)
        self.assertNotIn("grant_token", payload["data"]["quiz_attempts"][0])

        deleted = self.client.post("/api/privacy/delete-all", json={"confirm": "DELETE_ALL"},
                                   headers=self.auth_headers).get_json()
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["quiz_deleted"], 1)
        self.assertEqual(db.export_all_user_data()["data"]["quiz_attempts"], [])

    def test_retention_keeps_today_and_removes_older_sessions(self):
        old = (date.today() - timedelta(days=3)).isoformat()
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("Old", old, 60))
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("New", today, 60))
            con.execute("INSERT INTO focus_sessions (mode, duration_mins, started_at, ended_at) VALUES (?, ?, ?, ?)",
                        ("custom", 10, old + "T12:00:00Z", old + "T12:10:00Z"))
            con.execute(
                """INSERT INTO quiz_attempts
                   (app_id, app_name, mode, topic, difficulty, requested_extra_mins, questions_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                ("oldapp", "OldApp", "bodmas", "bodmas", "easy", 15, "[]", old + "T12:00:00Z"),
            )
        counts = db.prune_old_data(1)
        self.assertEqual(counts["usage_deleted"], 1)
        self.assertEqual(counts["focus_deleted"], 1)
        self.assertEqual(counts["quiz_deleted"], 1)
        self.assertEqual(db.get_today_usage()[0]["app_name"], "New")

    def test_backup_download_rejects_invalid_names_and_corrupt_files(self):
        root = Path(self._tmp.name) / "runtime" / "backups"
        root.mkdir(parents=True)
        name = "wellbeing-backup-20250101-120000.db"
        (root / name).write_text("invalid", encoding="utf-8")
        self.assertEqual(self.client.get("/api/privacy/backups/other.db").status_code, 400)
        self.assertEqual(self.client.get("/api/privacy/backups/" + name).status_code, 409)

    def test_category_rules_apply_to_today_and_history(self):
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("demoapp.exe", today, 600))
        db.upsert_category_rule("demo", "Study")
        db.upsert_category_rule("demoapp", "Research")
        db.upsert_limit("demoapp", 60, True)
        self.assertEqual(db.get_today_usage()[0]["category"], "Research")
        self.assertEqual(db.get_usage_range(today, today)[0]["category"], "Research")
        self.assertEqual(db.get_all_limits()[0]["category"], "Research")
        db.update_app_metadata("demoapp", category="Personal")
        self.assertEqual(db.resolve_category("demoapp"), "Personal")
        self.assertEqual(db.get_usage_range(today, today)[0]["category"], "Personal")

    def test_analytics_insights_and_heatmap_use_selected_dates(self):
        with db.get_connection() as con:
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("Archive", "2025-01-02", 120))
            con.execute("INSERT INTO usage_hourly (app_name, date, hour, seconds) VALUES (?, ?, ?, ?)",
                        ("Archive", "2025-01-02", 2, 120))
        query = "start=2025-01-01&end=2025-01-03"
        data = self.client.get(f"/api/analytics?{query}").get_json()
        self.assertEqual(data["total_seconds"], 120)
        self.assertTrue(any("Archive" in s for s in data["insights"]))
        self.assertTrue(all("today" not in s for s in data["insights"]))
        grid = self.client.get(f"/api/heatmap?{query}").get_json()
        self.assertEqual(len(grid), 72)
        self.assertEqual(next(c["seconds"] for c in grid if c["date"] == "2025-01-02" and c["hour"] == 2), 120)
        self.assertEqual(self.client.get("/api/analytics?start=2025-01-01").status_code, 400)
        self.assertEqual(self.client.get("/api/heatmap?start=2020-01-01&end=2025-01-01").status_code, 400)

    def test_category_budget_names_are_case_insensitive(self):
        db.upsert_category_limit("Study", 60)
        db.upsert_category_limit("study", 90, False)
        limits = db.get_category_limits()
        self.assertEqual(len(limits), 1)
        self.assertEqual(limits[0]["limit_mins"], 90)
        self.assertFalse(limits[0]["enabled"])

    def test_schedule_validation_and_persistent_notice_claim(self):
        headers = self.auth_headers
        body = {"name": "Weekend", "schedule_type": "weekend_limit", "days_of_week": "sat,sun",
                "start_time": "00:00", "end_time": "00:00"}
        self.assertEqual(self.client.post("/api/schedules", json=body, headers=headers).status_code, 400)
        response = self.client.post("/api/schedules", json={**body, "app_name": "Chrome", "limit_mins": 90},
                                    headers=headers)
        self.assertEqual(response.status_code, 201)
        sid = response.get_json()["id"]
        self.assertEqual(self.client.patch(f"/api/schedules/{sid}", json={"enabled": "false"},
                                           headers=headers).status_code, 400)
        self.assertTrue(db.claim_schedule_notice(sid, "2026-12-26"))
        self.assertFalse(db.claim_schedule_notice(sid, "2026-12-26"))
        self.assertTrue(db.claim_schedule_notice(sid, "2026-12-27"))

    def test_legacy_v0_migration_deduplicates_alerts(self):
        legacy_path = Path(self._tmp.name) / "legacy.db"
        con = sqlite3.connect(legacy_path)
        con.executescript(
            """
            CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, app_name TEXT NOT NULL, date TEXT NOT NULL, seconds INTEGER NOT NULL DEFAULT 0, last_seen TEXT, UNIQUE(app_name, date));
            CREATE TABLE usage_hourly (id INTEGER PRIMARY KEY AUTOINCREMENT, app_name TEXT NOT NULL, date TEXT NOT NULL, hour INTEGER NOT NULL, seconds INTEGER NOT NULL DEFAULT 0, UNIQUE(app_name, date, hour));
            CREATE TABLE limits (id INTEGER PRIMARY KEY AUTOINCREMENT, app_name TEXT NOT NULL UNIQUE, limit_mins INTEGER NOT NULL DEFAULT 60, enabled INTEGER NOT NULL DEFAULT 1, updated_at TEXT);
            CREATE TABLE alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, app_name TEXT NOT NULL, date TEXT NOT NULL, level TEXT NOT NULL, fired_at TEXT NOT NULL);
            INSERT INTO alerts (app_name, date, level, fired_at) VALUES ('Chrome', '2026-01-01', 'warn', '2026-01-01T10:00:00');
            INSERT INTO alerts (app_name, date, level, fired_at) VALUES ('chrome.exe', '2026-01-01', 'warn', '2026-01-01T10:05:00');
            INSERT INTO limits (app_name, limit_mins, enabled) VALUES ('Code', 60, 1);
            INSERT INTO limits (app_name, limit_mins, enabled) VALUES ('code', 120, 1);
            """
        )
        con.commit()
        con.close()

        db.set_db_path(legacy_path)
        db.init_db()
        self.assertEqual(db.get_schema_version(), db.LATEST_SCHEMA_VERSION)
        with db.get_connection() as c:
            alert_cnt = c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
            limit_cnt = c.execute("SELECT COUNT(*) FROM limits").fetchone()[0]
        self.assertEqual(alert_cnt, 1)
        self.assertEqual(limit_cnt, 1)

    def test_security_blocks_mutating_without_token_and_blocks_source_files(self):
        r = self.client.post("/api/limits", json=[{"app_name": "chrome", "limit_mins": 60, "enabled": True}])
        self.assertEqual(r.status_code, 401)

        r_origin = self.client.get("/api/today", headers={"Origin": "https://attacker.example"})
        self.assertEqual(r_origin.status_code, 403)

        r_host = self.client.get("/api/today", headers={"Host": "evil.example"})
        self.assertEqual(r_host.status_code, 403)
        for origin in ("http://localhost:bad", "http://[::1", "http://user@localhost:5000", "http://localhost:5000/path"):
            response = self.client.get("/api/today", headers={"Origin": origin})
            self.assertEqual(response.status_code, 403, origin)

        for secret_path in ("/api.py", "/wellbeing.db", "/config.toml", "/assets/../api.py"):
            resp = self.client.get(secret_path)
            self.assertEqual(resp.status_code, 404, f"{secret_path} must not be served")

    def test_disabled_limit_not_counted_and_real_heatmap(self):
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute(
                "INSERT INTO usage (app_name, date, seconds, last_seen) VALUES (?, ?, ?, ?)",
                ("Code", today, 7200, f"{today}T14:00:00"),
            )
            con.execute(
                "INSERT INTO usage_hourly (app_name, date, hour, seconds) VALUES (?, ?, ?, ?)",
                ("Code", today, 14, 7200),
            )

        # Disabled limit of 30m should NOT count as exceeded
        db.upsert_limit("code.exe", 30, False, enforcement_mode="notify")
        stats = self.client.get("/api/stats").get_json()
        self.assertEqual(stats["today"]["limits_exceeded"], 0)

        # Heatmap must reflect real recorded hour 14 = 120.0 mins and hour 10 = 0
        grid = self.client.get("/api/heatmap?days=1").get_json()
        by_hour = {c["hour"]: c["minutes"] for c in grid}
        self.assertEqual(by_hour[14], 120.0)
        self.assertEqual(by_hour[10], 0.0)

    def test_cross_process_alerts_emit_event_and_deduplicate(self):
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute(
                "INSERT INTO usage (app_name, date, seconds, last_seen) VALUES (?, ?, ?, ?)",
                ("chrome", today, 3600, f"{today}T12:00:00"),
            )
        db.upsert_limit("Chrome", 60, True, enforcement_mode="notify")

        with patch.object(alerts, "_os_notify") as mock_os:
            first = alerts.check_and_fire_alerts()
            second = alerts.check_and_fire_alerts()
            mock_os.assert_called_once()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["level"], "exceeded")
        self.assertEqual(len(second), 0)

        events = db.get_events_since(0)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "alert")
        self.assertEqual(events[0]["level"], "exceeded")

    def test_health_pause_resume_and_diagnostics(self):
        db.record_heartbeat(status="active", pid=12345)
        h = self.client.get("/api/health").get_json()
        self.assertEqual(h["tracker"], "running")
        self.assertEqual(h["tracking"], "active")

        p = self.client.post("/api/tracking/pause", json={"minutes": 15}, headers=self.auth_headers)
        self.assertEqual(p.status_code, 200)
        self.assertEqual(self.client.get("/api/health").get_json()["tracking"], "paused")

        res = self.client.post("/api/tracking/resume", headers=self.auth_headers)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.client.get("/api/health").get_json()["tracking"], "active")

        diag = self.client.get("/api/diagnostics").get_json()
        self.assertTrue(diag["database"]["integrity"]["ok"])

    def test_privacy_export_backup_delete_and_validation(self):
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute(
                "INSERT INTO usage (app_name, date, seconds, last_seen) VALUES (?, ?, ?, ?)",
                ("=HYPERLINK(1)", today, 600, f"{today}T09:00:00"),
            )

        csv_resp = self.client.get("/api/export?format=csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("'=HYPERLINK(1)", csv_resp.get_data(as_text=True))

        # Validation returns 400 not 500
        self.assertEqual(self.client.get("/api/weekly?days=abc").status_code, 400)
        self.assertEqual(
            self.client.post("/api/limits", json=[{"app_name": "x", "limit_mins": -1}], headers=self.auth_headers).status_code,
            400,
        )

        # Backup succeeds
        bkp = self.client.post("/api/privacy/backup", headers=self.auth_headers)
        self.assertEqual(bkp.status_code, 200)
        self.assertTrue(bkp.get_json()["created"])

        # Delete all requires confirmation
        self.assertEqual(
            self.client.post("/api/privacy/delete-all", json={}, headers=self.auth_headers).status_code,
            400,
        )
        ok = self.client.post("/api/privacy/delete-all", json={"confirm": "DELETE_ALL"}, headers=self.auth_headers)
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.get("/api/today").get_json(), [])

    def test_focus_session_lifecycle_and_snooze_budget(self):
        start = self.client.post("/api/focus/start", json={"mode": "pomodoro", "duration_mins": 25}, headers=self.auth_headers)
        self.assertEqual(start.status_code, 201)
        sid = start.get_json()["id"]

        done = self.client.post(f"/api/focus/{sid}/complete", json={"completed": True}, headers=self.auth_headers)
        self.assertEqual(done.status_code, 200)
        focus_info = self.client.get("/api/focus").get_json()
        self.assertEqual(focus_info["today_focus_mins"], 25)

        # Default daily snooze limit is 3
        for _ in range(3):
            s = self.client.post("/api/limits/chrome/snooze", json={"minutes": 5}, headers=self.auth_headers)
            self.assertEqual(s.status_code, 200)
        s4 = self.client.post("/api/limits/chrome/snooze", json={"minutes": 5}, headers=self.auth_headers)
        self.assertEqual(s4.status_code, 429)

    def test_focus_pause_resume_and_expiration(self):
        start = self.client.post("/api/focus/start", json={"duration_mins": 1}, headers=self.auth_headers)
        sid = start.get_json()["id"]
        self.assertEqual(self.client.post("/api/focus/start", json={}, headers=self.auth_headers).status_code, 409)
        paused = self.client.post(f"/api/focus/{sid}/pause", headers=self.auth_headers)
        self.assertIsNotNone(paused.get_json()["paused_at"])
        resumed = self.client.post(f"/api/focus/{sid}/resume", headers=self.auth_headers)
        self.assertIsNone(resumed.get_json()["paused_at"])
        with db.get_connection() as con:
            con.execute("UPDATE focus_sessions SET started_at = '2000-01-01T00:00:00Z' WHERE id = ?", (sid,))
        state = self.client.get("/api/focus").get_json()
        self.assertIsNone(state["active"])
        self.assertTrue(state["sessions"][0]["completed"])

    def test_deletion_invalidates_pending_tracker_writes(self):
        from tracker import SessionBuffer

        buf = SessionBuffer()
        buf.sync_history_generation(db.get_history_generation())
        buf.add("PrivateApp", 10)
        db.delete_all_history()
        buf.flush()
        self.assertEqual(db.get_today_usage(), [])
        self.assertFalse(buf.has_data())
        buf.add("NewApp", 2)
        buf.flush()
        self.assertEqual(db.get_today_usage()[0]["app_name"], "NewApp")

    def test_schedules_categories_app_detail_and_redacted_diagnostics(self):
        # Create, toggle, list, and delete a schedule
        created = self.client.post(
            "/api/schedules",
            json={
                "name": "Weekend Chrome",
                "schedule_type": "weekend_limit",
                "days_of_week": "sat,sun",
                "start_time": "08:00",
                "end_time": "22:00",
                "app_name": "chrome",
                "limit_mins": 180,
            },
            headers=self.auth_headers,
        )
        self.assertEqual(created.status_code, 201)
        sid = created.get_json()["id"]
        self.assertEqual(self.client.patch(f"/api/schedules/{sid}", json={"enabled": False}, headers=self.auth_headers).status_code, 200)
        self.assertEqual(self.client.delete(f"/api/schedules/{sid}", headers=self.auth_headers).status_code, 200)

        # Category limit + app usage check
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute(
                "INSERT INTO usage (app_name, date, seconds, last_seen) VALUES (?, ?, ?, ?)",
                ("spotify", today, 4200, f"{today}T20:00:00"),
            )
            con.execute(
                "INSERT INTO usage_hourly (app_name, date, hour, seconds) VALUES (?, ?, ?, ?)",
                ("spotify", today, 20, 4200),
            )
        cl = self.client.post(
            "/api/category-limits",
            json={"category": "Entertainment", "limit_mins": 60, "enabled": True},
            headers=self.auth_headers,
        )
        self.assertEqual(cl.status_code, 200)
        cat_status = self.client.get("/api/category-limits").get_json()
        self.assertTrue(any(c["category"] == "Entertainment" and c["over_limit"] for c in cat_status))

        # App drill-down & metadata update
        meta = self.client.post(
            "/api/apps/spotify/metadata",
            json={"display_name": "Spotify Music", "category": "Entertainment", "enforcement_mode": "gentle_reminder"},
            headers=self.auth_headers,
        )
        self.assertEqual(meta.status_code, 200)
        detail = self.client.get("/api/apps/spotify/detail?days=7").get_json()
        self.assertEqual(detail["app_name"], "Spotify Music")
        self.assertEqual(detail["peak_hour"], 20)

        # Redacted diagnostics download + offline local asset + strict CSP check
        diag_dl = self.client.get("/api/diagnostics/download")
        self.assertEqual(diag_dl.status_code, 200)
        self.assertTrue(diag_dl.get_json()["redacted"])

        js_resp = self.client.get("/assets/charts.js")
        self.assertEqual(js_resp.status_code, 200)
        csp = js_resp.headers.get("Content-Security-Policy", "")
        self.assertNotIn("cloudflare", csp)
        self.assertNotIn("googleapis", csp)
        js_resp.close()

        css_resp = self.client.get("/assets/motion.css")
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn("text/css", css_resp.content_type)
        self.assertIn("prefers-reduced-motion", css_resp.get_data(as_text=True))
        css_resp.close()

        html_resp = self.client.get("/")
        self.assertEqual(html_resp.status_code, 200)
        html_csp = html_resp.headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'self';", html_csp)
        self.assertIn("script-src-attr 'none';", html_csp)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", html_csp)
        html = html_resp.get_data(as_text=True)
        self.assertIn("assets/motion.css", html)
        self.assertIn("assets/dashboard.css", html)
        self.assertIn("assets/charts.js", html)
        self.assertIn("assets/js/app.js", html)
        self.assertNotIn("cdnjs.cloudflare.com", html)
        self.assertNotIn("fonts.googleapis.com", html)
        html_resp.close()

        for asset_path in (
            "/assets/dashboard.css",
            "/assets/js/state.js",
            "/assets/js/theme.js",
            "/assets/js/overview.js",
            "/assets/js/analytics.js",
            "/assets/js/limits.js",
            "/assets/js/focus.js",
            "/assets/js/settings.js",
            "/assets/js/modals.js",
            "/assets/js/app.js",
        ):
            asset_resp = self.client.get(asset_path)
            self.assertEqual(asset_resp.status_code, 200, f"Missing asset {asset_path}")
            asset_resp.close()


    def test_bedtime_schedule_times_update_and_reached_limit_status(self):
        sched = self.client.post(
            "/api/schedules",
            json={
                "name": "Bedtime",
                "schedule_type": "wind_down",
                "days_of_week": "mon,tue,wed,thu,fri,sat,sun",
                "start_time": "22:30",
                "end_time": "07:00",
                "enabled": True,
            },
            headers=self.auth_headers,
        )
        self.assertEqual(sched.status_code, 201)
        sid = sched.get_json()["id"]
        bad = self.client.patch(f"/api/schedules/{sid}", json={"start_time": "99:99"}, headers=self.auth_headers)
        self.assertEqual(bad.status_code, 400)
        upd = self.client.patch(
            f"/api/schedules/{sid}",
            json={"enabled": False, "start_time": "23:00", "end_time": "06:30"},
            headers=self.auth_headers,
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.get_json()["start_time"], "23:00")
        self.assertEqual(upd.get_json()["end_time"], "06:30")
        self.assertFalse(upd.get_json()["enabled"])

        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute("INSERT INTO usage (app_name, date, seconds) VALUES (?, ?, ?)", ("Chrome", today, 1800))
        db.upsert_limit("Chrome", 30, True, "block", "Browsing")
        today_rows = self.client.get("/api/today").get_json()
        self.assertTrue(today_rows[0]["limit_reached"])
        self.assertEqual(today_rows[0]["reset_at"], "midnight")
        limits_rows = self.client.get("/api/limits").get_json()
        self.assertTrue(limits_rows[0]["limit_reached"])
        self.assertEqual(limits_rows[0]["reset_at"], "midnight")


if __name__ == "__main__":
    unittest.main()
