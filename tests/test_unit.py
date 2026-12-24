"""Unit tests for config, normalization, buffer, enforcement, security, and supervisor helpers."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import alerts
import config
import enforcement
import idle
import security
import services
import tracker
import wellbeing_service


class TestConfigAndNormalization(unittest.TestCase):
    def test_load_default_config_valid(self):
        cfg = config.load_config()
        self.assertEqual(cfg.server.host, "127.0.0.1")
        self.assertEqual(cfg.app.version, Path(config.VERSION_PATH).read_text(encoding="utf-8").strip())
        self.assertEqual(cfg.enforcement.default_mode, "notify")
        self.assertFalse(cfg.quiz.online_enabled)
        self.assertFalse(cfg.quiz.gemini_enabled)
        self.assertLess(cfg.notifications.warning_threshold, cfg.notifications.reminder_threshold)

    def test_config_version_must_match_canonical_version_file(self):
        with self.assertRaisesRegex(ValueError, "must match canonical VERSION"):
            config.parse_config({"app": {"version": "0.9.0"}})

    def test_reject_invalid_remote_host(self):
        with self.assertRaises(ValueError):
            config.parse_config({"server": {"host": "0.0.0.0"}})

    def test_loopback_port_environment_override_is_validated(self):
        with patch.dict("os.environ", {"WELLBEING_PORT": "54321"}):
            self.assertEqual(config.parse_config({}).server.port, 54321)
        with patch.dict("os.environ", {"WELLBEING_PORT": "70000"}), self.assertRaises(ValueError):
            config.parse_config({})

    def test_reject_invalid_thresholds(self):
        with self.assertRaises(ValueError):
            config.parse_config({"notifications": {"warning_threshold": 95, "reminder_threshold": 80}})

    def test_normalize_app_id_and_alias(self):
        self.assertEqual(config.normalize_app_id("Code.EXE"), "code")
        self.assertEqual(config.normalize_app_id("  chrome.exe  "), "chrome")
        self.assertEqual(config.normalize_app_id(""), "unknown")
        self.assertEqual(config.display_app_name("Code"), "Visual Studio Code")
        self.assertEqual(config.display_app_name("CustomTool.exe"), "CustomTool")

    def test_category_suggestion_neutral_for_browsers(self):
        self.assertEqual(config.suggest_category("chrome"), "Browsing")
        self.assertEqual(config.suggest_category("Code"), "Development")
        self.assertEqual(config.suggest_category("spotify"), "Entertainment")


class TestIdleAndBuffer(unittest.TestCase):
    def test_sample_interval_splits_at_midnight_and_hour(self):
        buf = tracker.SessionBuffer()
        buf.add_interval("Code", 4, datetime(2026, 12, 24, 0, 0, 2, 500000))
        self.assertEqual(buf.pending_seconds_for("Code", "2026-12-23"), 2)
        self.assertEqual(buf.pending_seconds_for("Code", "2026-12-24"), 2)
        buf.add_interval("Code", 3, datetime(2026, 12, 24, 1, 0, 1))
        self.assertEqual(buf.pending_seconds_for("Code", "2026-12-24"), 5)
        self.assertEqual(buf._data[("Code", "2026-12-24", 0)], 4)
        self.assertEqual(buf._data[("Code", "2026-12-24", 1)], 1)

    def test_clamp_elapsed_discards_sleep_gap(self):
        self.assertEqual(idle.clamp_elapsed_seconds(2.1, 15), 2)
        self.assertEqual(idle.clamp_elapsed_seconds(3600.0, 15), 0)
        self.assertEqual(idle.clamp_elapsed_seconds(-1.0, 15), 0)

    def test_session_buffer_midnight_rollover(self):
        import db

        with tempfile.TemporaryDirectory() as tmp:
            db.set_db_path(Path(tmp) / "buf.db")
            db.init_db()

            buf = tracker.SessionBuffer(flush_interval=10)
            before_midnight = datetime(2026, 12, 23, 23, 59, 50)
            after_midnight = datetime(2026, 12, 24, 0, 0, 5)
            buf.add("Code", 10, when=before_midnight)
            buf.add("Code", 5, when=after_midnight)

            self.assertEqual(buf.pending_seconds_for("code.exe", "2026-12-23"), 10)
            self.assertEqual(buf.pending_seconds_for("CODE", "2026-12-24"), 5)

            buf.flush()
            with db.get_connection() as con:
                rows = con.execute("SELECT date, seconds FROM usage ORDER BY date").fetchall()
                hrows = con.execute("SELECT date, hour, seconds FROM usage_hourly ORDER BY date, hour").fetchall()
            self.assertEqual([(r["date"], r["seconds"]) for r in rows], [("2026-12-23", 10), ("2026-12-24", 5)])
            self.assertEqual(
                [(r["date"], r["hour"], r["seconds"]) for r in hrows],
                [("2026-12-23", 23, 10), ("2026-12-24", 0, 5)],
            )


class TestEnforcement(unittest.TestCase):
    def test_graceful_close_is_deferred_without_blocking_and_cancels_after_switch(self):
        active = tracker.ActiveApp("Chrome.exe", pid=101, hwnd=202)
        decision = enforcement.evaluate_limit("Chrome", 3600, 60, True, "graceful_close", grace_seconds=5)
        tracker._pending_graceful_close = None
        with patch.object(tracker, "_last_notice_at", {}), patch.object(tracker.db, "publish_event"), \
                patch.object(tracker.time, "monotonic", return_value=100), \
                patch.object(tracker.time, "sleep") as sleep, \
                patch.object(tracker, "request_graceful_close") as close:
            tracker._apply_enforcement(active, "Chrome", decision, config.load_config())
            sleep.assert_not_called()
            self.assertIsNotNone(tracker._pending_graceful_close)

            buffer = tracker.SessionBuffer(flush_interval=10)
            buffer.add_interval("Chrome", 2, datetime.now())
            self.assertTrue(buffer.has_data())
            with patch.object(tracker.time, "monotonic", return_value=104):
                tracker._process_pending_graceful_close(active)
            close.assert_not_called()

            with patch.object(tracker.time, "monotonic", return_value=105):
                tracker._process_pending_graceful_close(tracker.ActiveApp("Editor.exe", pid=303, hwnd=404))
            close.assert_not_called()
            self.assertIsNone(tracker._pending_graceful_close)

            with patch.object(tracker.time, "monotonic", return_value=200):
                tracker._apply_enforcement(active, "Chrome", decision, config.load_config())
            with patch.object(tracker.time, "monotonic", return_value=205):
                tracker._process_pending_graceful_close(active)
            close.assert_called_once_with(active.pid, active.hwnd)

    def test_windows_notification_uses_native_backend(self):
        with patch.object(alerts, "OS", "Windows"), patch.object(alerts, "_windows_balloon") as native:
            alerts._os_notify("Limit reached", "Time is up")
        native.assert_called_once_with("Limit reached", "Time is up")

    def test_close_never_signals_process_on_unsupported_platforms(self):
        from unittest.mock import patch

        for system in ("Linux", "Darwin"):
            with patch.object(enforcement, "OS", system), patch.object(enforcement.os, "kill") as kill:
                self.assertFalse(enforcement.request_graceful_close(12345))
                kill.assert_not_called()

    def test_exact_boundary_uses_gte(self):
        d_under = enforcement.evaluate_limit("chrome", 3599, 60, True, "notify")
        d_exact = enforcement.evaluate_limit("chrome", 3600, 60, True, "notify")
        self.assertEqual(d_under.action, "none")
        self.assertEqual(d_exact.action, "notify")

    def test_disabled_and_protected_and_snoozed(self):
        now = datetime.now(UTC)
        future = (now + timedelta(minutes=5)).isoformat()
        self.assertEqual(enforcement.evaluate_limit("chrome", 9999, 10, False, "graceful_close").action, "none")
        self.assertEqual(
            enforcement.evaluate_limit("explorer.exe", 9999, 10, True, "graceful_close", protected_apps=("explorer",)).action,
            "none",
        )
        self.assertEqual(
            enforcement.evaluate_limit("chrome", 9999, 10, True, "graceful_close", snoozed_until=future, now_utc=now).action,
            "none",
        )
        self.assertEqual(
            enforcement.evaluate_limit("chrome", 9999, 10, True, "graceful_close", override_until=future, now_utc=now).action,
            "none",
        )

    def test_graceful_close_sets_grace_seconds(self):
        d = enforcement.evaluate_limit("chrome", 3600, 60, True, "graceful_close", grace_seconds=7)
        self.assertEqual(d.action, "graceful_close")
        self.assertEqual(d.grace_seconds, 7)


class TestSecurityAndValidation(unittest.TestCase):
    def test_csv_formula_injection_neutralized(self):
        csv_text = security.rows_to_safe_csv(
            ["App", "Notes"],
            [["=SUM(A1:A2)", "normal, text"], ["+cmd", "@risk"], ["-1+2", "safe"]],
        )
        self.assertIn("'=SUM(A1:A2)", csv_text)
        self.assertIn("'+cmd", csv_text)
        self.assertIn("'@risk", csv_text)
        self.assertIn("'-1+2", csv_text)
        self.assertIn('"normal, text"', csv_text)

    def test_host_and_origin_validation(self):
        self.assertTrue(security.is_allowed_host("127.0.0.1:5000", 5000))
        self.assertTrue(security.is_allowed_host("localhost", None))
        self.assertTrue(security.is_allowed_host("[::1]:5000", 5000))
        self.assertFalse(security.is_allowed_host("evil.example:5000", 5000))
        self.assertTrue(security.is_allowed_origin("http://127.0.0.1:5000", 5000))
        self.assertFalse(security.is_allowed_origin("https://evil.example", 5000))

    def test_input_validators(self):
        self.assertEqual(security.validate_days("30"), 30)
        with self.assertRaises(security.ValidationError):
            security.validate_days("abc")
        with self.assertRaises(security.ValidationError):
            security.validate_days("999")
        with self.assertRaises(security.ValidationError):
            security.validate_date_range("2026-05-10", "2026-05-01")
        with self.assertRaises(security.ValidationError):
            security.validate_limit_mins(-5)
        with self.assertRaises(security.ValidationError):
            security.validate_limit_mins(2000)

    def test_supervisor_backoff(self):
        self.assertEqual(wellbeing_service._compute_backoff(0), 0)
        self.assertEqual(wellbeing_service._compute_backoff(1), 2)
        self.assertEqual(wellbeing_service._compute_backoff(2), 4)
        self.assertEqual(wellbeing_service._compute_backoff(10), 60)


class TestSchedulesBreaksAndRedaction(unittest.TestCase):
    def test_overnight_window_uses_start_day(self):
        sched = {"enabled": True, "schedule_type": "weekday_limit", "days_of_week": "fri",
                 "start_time": "22:00", "end_time": "07:00"}
        self.assertEqual(services.schedule_occurrence_date(sched, datetime(2026, 12, 26, 6, 59)).isoformat(),
                         "2026-12-25")
        self.assertIsNone(services.schedule_occurrence_date(sched, datetime(2026, 12, 26, 7, 0)))
        self.assertFalse(services.is_schedule_active(sched, datetime(2026, 12, 26, 23, 0)))
        self.assertFalse(services.is_schedule_active({**sched, "schedule_type": "weekend_limit"},
                                                     datetime(2026, 12, 25, 23, 0)))

    def test_scheduled_notices_respect_quiet_hours(self):
        focus = {"id": 1, "name": "Study", "enabled": True, "schedule_type": "work_focus",
                 "days_of_week": "mon", "start_time": "09:00", "end_time": "12:00"}
        quiet = {**focus, "id": 2, "schedule_type": "wind_down"}
        now = datetime(2026, 12, 28, 10, 0)
        notices = services.scheduled_notices([focus], now)
        self.assertEqual([(n["id"], n["occurrence"]) for n in notices], [(1, "2026-12-28")])
        self.assertEqual(services.scheduled_notices([focus, quiet], now), [])
        bedtime = services.bedtime_notices([focus, quiet], now)
        self.assertEqual([(n["id"], n["occurrence"]) for n in bedtime], [(2, "2026-12-28")])
        self.assertIn("Bedtime started", bedtime[0]["title"])

    def test_break_intervals_reset_on_quiet_and_config_change(self):
        br = services.BreakReminderTracker(eye_rest_mins=1, stretch_mins=0, hydration_mins=0)
        self.assertEqual(br.tick(40), [])
        self.assertEqual(br.tick(10, quiet_hours=True), [])
        self.assertEqual(br.tick(40), [])
        br.update_config({"eye_rest_mins": 2})
        self.assertEqual(br.tick(90), [])
        self.assertEqual([n["kind"] for n in br.tick(30)], ["eye_rest"])

    def test_overnight_quiet_hours_and_day_matching(self):
        sched = {
            "enabled": True,
            "schedule_type": "wind_down",
            "days_of_week": "mon,tue,wed,thu,fri,sat,sun",
            "start_time": "22:30",
            "end_time": "07:00",
        }
        late = datetime(2026, 12, 23, 23, 15)
        early = datetime(2026, 12, 24, 6, 30)
        noon = datetime(2026, 12, 24, 12, 0)
        self.assertTrue(services.is_in_quiet_hours([sched], late))
        self.assertTrue(services.is_in_quiet_hours([sched], early))
        self.assertFalse(services.is_in_quiet_hours([sched], noon))

    def test_scheduled_weekend_limit_override(self):
        sched = {
            "enabled": True,
            "schedule_type": "weekend_limit",
            "days_of_week": "sat,sun",
            "start_time": "00:00",
            "end_time": "23:59",
            "app_id": "chrome",
            "limit_mins": 180,
        }
        saturday = datetime(2026, 12, 26, 11, 0)
        monday = datetime(2026, 12, 28, 11, 0)
        self.assertEqual(services.get_scheduled_limit_override("Chrome.exe", [sched], saturday), 180)
        self.assertIsNone(services.get_scheduled_limit_override("Chrome.exe", [sched], monday))

    def test_break_reminders_respect_quiet_hours_and_reset(self):
        br = services.BreakReminderTracker(enabled=True, eye_rest_mins=1, stretch_mins=0, hydration_mins=0)
        self.assertEqual(br.tick(65, quiet_hours=True, now_mono=10.0), [])
        fired = br.tick(60, quiet_hours=False, now_mono=100.0)
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0]["kind"], "eye_rest")
        self.assertEqual(br.tick(10, quiet_hours=False, now_mono=110.0), [])
        fired_again = br.tick(60, quiet_hours=False, now_mono=170.0)
        self.assertEqual(len(fired_again), 1)
        br.reset()
        self.assertEqual(br.tick(30, quiet_hours=False, now_mono=300.0), [])

    def test_period_comparison_and_redaction(self):
        cmp_ok = services.compute_period_comparison(90, 100)
        self.assertEqual(cmp_ok["delta_pct"], -10.0)
        self.assertEqual(cmp_ok["direction"], "down")
        cmp_none = services.compute_period_comparison(50, 0)
        self.assertIsNone(cmp_none["delta_pct"])

        redacted = services.redact_sensitive_text(r"Opened C:\Users\Alice\wellbeing.db for alice@example.com")
        self.assertNotIn("Alice", redacted)
        self.assertNotIn("alice@example.com", redacted)
        self.assertIn("<redacted-path>", redacted)
        self.assertIn("<redacted-email>", redacted)


if __name__ == "__main__":
    unittest.main()
