"""Phase 1 policy, privacy, migration and timing regression tests."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import api
import db
import limit_policy as policy
from security import LocalTokenManager


class TestLimitPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.counter = 0
        self.headers = {"X-Wellbeing-Token": "policy-test"}
        self.client = api.create_app(token_manager=LocalTokenManager("policy-test"),
                                     enable_rate_limit=False, require_token=True).test_client()
        self.reset()

    def reset(self, mode="block"):
        self.counter += 1
        db.set_db_path(Path(self.tmp.name) / f"policy-{self.counter}.db")
        db.init_db()
        db.upsert_limit("game", 1, True, mode, "Games")
        db.upsert_category_limit("Games", 1, True, mode)
        with db.get_connection() as con:
            con.execute("INSERT INTO usage(app_name,date,seconds) VALUES(?,?,?)",
                        ("game", date.today().isoformat(), 65))
        policy.refresh()

    def post(self, path, data):
        return self.client.post("/api" + path, json=data, headers=self.headers)

    def assert_latched(self):
        locks = {(r["scope"], r["target"], r["level"]) for r in policy.refresh()}
        self.assertTrue(any(s == "app" and t == "game" for s, t, _ in locks))
        self.assertTrue(any(s == "category" and t == "games" for s, t, _ in locks))

    def test_all_mutation_routes_keep_reached_decisions_at_each_level(self):
        for mode in ("notify", "wait", "block"):
            with self.subTest(mode=mode):
                self.reset(mode)
                schedule = db.create_schedule("Daily", "weekday_limit", "mon,tue,wed,thu,fri",
                                              "00:00", "23:59", app_name="game", limit_mins=1, enabled=True)
                db.upsert_category_rule("game", "Games")
                rule = db.get_category_rules()[0]
                actions = [
                    ("post", "/limits", {"app_name": "game", "limit_mins": 120, "enabled": False}),
                    ("delete", "/limits/game", None),
                    ("post", "/category-limits", {"category": "Games", "limit_mins": 120, "enabled": False}),
                    ("delete", "/category-limits/Games", None),
                    ("post", "/schedules", {"name": "New", "schedule_type": "weekday_limit", "app_name": "game",
                                             "limit_mins": 120, "level": "notify"}),
                    ("patch", f"/schedules/{schedule['id']}", {"enabled": False}),
                    ("delete", f"/schedules/{schedule['id']}", None),
                    ("post", "/category-rules", {"pattern": "game", "category": "Other"}),
                    ("delete", f"/category-rules/{rule['id']}", None),
                    ("post", "/apps/game/metadata", {"category": "Other", "enforcement_mode": "notify"}),
                    ("post", "/settings", {"excluded_apps": ["game"]}),
                    ("post", "/tracking/pause", {"minutes": 15}),
                    ("post", "/tracking/resume", {}),
                    ("post", "/privacy/delete-all", {"confirm": "DELETE_ALL"}),
                ]
                for method, path, data in actions:
                    response = getattr(self.client, method)("/api" + path, json=data, headers=self.headers)
                    self.assertLess(response.status_code, 300, (path, response.get_json()))
                    self.assert_latched()
                for route in ("snooze", "override"):
                    self.assertEqual(self.post(f"/limits/game/{route}", {"minutes": 5}).status_code, 423)
                self.assertEqual({r["level"] for r in policy.decisions_for("game")}, {mode})

    def test_stricter_changes_apply_immediately_weaker_changes_wait(self):
        self.reset("notify")
        self.post("/limits", {"app_name": "game", "limit_mins": 1, "enforcement_mode": "block"})
        self.assertEqual(next(r for r in policy.decisions_for("game") if r["scope"] == "app")["level"], "block")
        self.post("/limits", {"app_name": "game", "limit_mins": 120, "enforcement_mode": "notify"})
        self.assertEqual(next(r for r in policy.decisions_for("game") if r["scope"] == "app")["level"], "block")

    def test_scheduled_limit_alone_stays_latched_after_schedule_deletion(self):
        kind = "weekday_limit" if date.today().weekday() < 5 else "weekend_limit"
        response = self.post("/schedules", {"name": "Scheduled", "schedule_type": kind,
                                           "app_name": "reader", "limit_mins": 1, "level": "block",
                                           "days_of_week": "mon,tue,wed,thu,fri,sat,sun",
                                           "start_time": "00:00", "end_time": "00:00"})
        self.assertEqual(response.status_code, 201)
        with db.get_connection() as con:
            con.execute("INSERT INTO usage(app_name,date,seconds) VALUES(?,?,?)",
                        ("reader", date.today().isoformat(), 65))
        self.assertEqual(policy.decisions_for("reader")[0]["level"], "block")
        schedule_id = response.get_json()["id"]
        self.client.delete(f"/api/schedules/{schedule_id}", headers=self.headers)
        self.assertEqual(policy.decisions_for("reader")[0]["level"], "block")

    def test_privacy_pause_and_exclusion_keep_only_required_counters(self):
        self.post("/tracking/pause", {"minutes": 15})
        self.post("/settings", {"excluded_apps": ["game"]})
        self.assertFalse(policy.excluded_from_limits("game", {"game"}))
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        with patch.object(policy, "_day", return_value=tomorrow):
            self.assertTrue(policy.excluded_from_limits("game", {"game"}))
        policy.record_seconds("game", 5, datetime.now())
        response = self.post("/privacy/delete-range", {"start": date.today().isoformat(), "end": date.today().isoformat()})
        self.assertIn("counters", response.get_json()["privacy_notice"])
        with db.get_connection() as con:
            self.assertEqual(con.execute("SELECT SUM(seconds) FROM usage").fetchone()[0], None)
            self.assertEqual(con.execute("SELECT seconds FROM limit_daily WHERE app_id='game'").fetchone()[0], 70)
        self.assert_latched()

    def test_wait_sleep_restart_and_emergency_scope(self):
        self.reset("wait")
        stamp = datetime.now().timestamp()
        self.assertFalse(policy.wait_step("app", "game", stamp=stamp)["completed"])
        self.assertEqual(policy.wait_step("app", "game", stamp=stamp + 100)["remaining"], 10)
        for i in range(1, 11):
            state = policy.wait_step("app", "game", stamp=stamp + 100 + i)
        self.assertTrue(state["completed"])
        self.assertTrue(policy.wait_step("app", "game", stamp=stamp + 111)["completed"])
        token = policy.emergency_start("app", "game", stamp=stamp + 120)
        with self.assertRaises(ValueError):
            policy.emergency_step(token, finish=True, stamp=stamp + 121)
        policy.emergency_step(token, stamp=stamp + 180)
        for i in range(1, 61):
            policy.emergency_step(token, stamp=stamp + 180 + i)
        result = policy.emergency_step(token, finish=True, stamp=stamp + 240)
        self.assertEqual(result["expires_at"], stamp + 240 + 900)
        with self.assertRaises(ValueError):
            policy.emergency_step(token, finish=True, stamp=stamp + 241)
        self.assertEqual([r["scope"] for r in policy.decisions_for("game", datetime.fromtimestamp(stamp + 241))],
                         ["category"])
        self.assertEqual(len(policy.decisions_for("game", datetime.fromtimestamp(stamp + 1141))), 2)
        with db.get_connection() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM limit_audit").fetchone()[0], 2)

    def test_midnight_splits_counters_and_clears_old_locks(self):
        tomorrow = datetime.combine(date.today() + timedelta(days=1), datetime.min.time())
        policy.record_seconds("other", 10, tomorrow + timedelta(seconds=4))
        with db.get_connection() as con:
            rows = con.execute("SELECT day,seconds FROM limit_daily WHERE app_id='other' ORDER BY day").fetchall()
        self.assertEqual([r["seconds"] for r in rows], [6, 4])
        self.assertEqual(policy.refresh(tomorrow + timedelta(seconds=5)), [])

    def test_close_opt_in_is_separate_and_revocable(self):
        self.reset("block")
        self.assertFalse(next(r for r in policy.decisions_for("game") if r["scope"] == "app")["close_opt_in"])
        self.post("/limits", {"app_name": "game", "limit_mins": 1, "enforcement_mode": "block", "close_opt_in": True})
        self.assertTrue(next(r for r in policy.decisions_for("game") if r["scope"] == "app")["close_opt_in"])
        self.post("/limits", {"app_name": "game", "limit_mins": 1, "enforcement_mode": "block", "close_opt_in": False})
        self.assertFalse(next(r for r in policy.decisions_for("game") if r["scope"] == "app")["close_opt_in"])

    def test_v5_migration_backs_up_and_maps_legacy_modes(self):
        db.upsert_limit("reader", 10, True, "focus_restriction")
        db.create_schedule("Reader", "weekday_limit", "mon,tue,wed,thu,fri", "00:00", "00:00",
                           app_name="reader", limit_mins=10)
        with db.get_connection() as con:
            for table in ("limit_daily", "limit_locks", "limit_waits", "limit_emergencies", "limit_grants", "limit_audit"):
                con.execute(f"DROP TABLE {table}")
            con.execute("ALTER TABLE limits DROP COLUMN close_opt_in")
            con.execute("ALTER TABLE category_limits DROP COLUMN level")
            con.execute("ALTER TABLE schedules DROP COLUMN level")
            con.execute("UPDATE limits SET enforcement_mode='graceful_close' WHERE app_id='game'")
            con.execute("UPDATE app_settings SET enforcement_mode='graceful_close' WHERE app_id='game'")
            con.execute("PRAGMA user_version=5")
        db.init_db()
        self.assertEqual(db.get_schema_version(), db.LATEST_SCHEMA_VERSION)
        limit = db.get_all_limits()[0]
        self.assertEqual(limit["enforcement_mode"], "block")
        self.assertTrue(limit["close_opt_in"])
        self.assertEqual(next(x for x in db.get_all_limits() if x["app_id"] == "reader")["enforcement_mode"], "notify")
        self.assertEqual(next(x for x in db.get_schedules() if x["app_id"] == "reader")["level"], "notify")
        backups = list((Path(self.tmp.name) / "backups").glob("*"))
        self.assertTrue(backups)
        with closing(sqlite3.connect(backups[-1])) as con:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)

    def test_quiz_is_off_by_default_and_cannot_unlock(self):
        self.assertFalse(self.client.get("/api/settings").get_json()["limit_quiz_enabled"])
        self.assertEqual(self.post("/settings", {"limit_quiz_enabled": True}).status_code, 200)
        self.assertTrue(self.client.get("/api/settings").get_json()["limit_quiz_enabled"])
        self.assert_latched()

    def test_focus_restrictions_migrate_to_reminders_including_schedules(self):
        db.create_schedule("Focus", "weekday_limit", "mon,tue,wed,thu,fri", "00:00", "00:00",
                           app_name="game", limit_mins=1)
        with db.get_connection() as con:
            con.execute("UPDATE limits SET enforcement_mode='focus_restriction'")
            con.execute("UPDATE app_settings SET enforcement_mode='focus_restriction'")
            con.execute("UPDATE schedules SET level='focus_restriction' WHERE app_id='game'")
            con.execute("UPDATE category_limits SET level='focus_restriction'")
            con.execute("UPDATE limit_locks SET level='focus_restriction'")
            con.execute("PRAGMA user_version=6")
        db.init_db()
        self.assertEqual(db.get_all_limits()[0]["enforcement_mode"], "notify")
        self.assertEqual(next(s for s in db.get_schedules() if s["app_id"] == "game")["level"], "notify")
        self.assertEqual(db.get_category_limits()[0]["level"], "notify")
        self.assertEqual({r["level"] for r in policy.refresh()}, {"notify"})

    def test_normal_restore_preserves_today_counters_locks_and_emergency_count(self):
        backup = Path(self.tmp.name) / "before.db"
        db.backup_database(backup)
        policy.record_seconds("game", 30, datetime.now())
        token = policy.emergency_start("app", "game")
        with db.get_connection() as con:
            con.execute("UPDATE limit_emergencies SET progress=60 WHERE token=?", (token,))
        policy.emergency_step(token, finish=True)
        self.assertEqual(policy.emergency_uses_today(), 1)
        self.post("/limits", {"app_name": "game", "limit_mins": 120, "enforcement_mode": "notify"})
        db.restore_database(backup, Path(self.tmp.name) / "safety")
        with db.get_connection() as con:
            self.assertEqual(con.execute("SELECT seconds FROM limit_daily WHERE app_id='game'").fetchone()[0], 95)
            self.assertEqual(con.execute("SELECT level FROM limit_locks WHERE scope='app' AND target='game'").fetchone()[0],
                             "block")
        self.assertEqual(policy.emergency_uses_today(), 1)
        self.assertTrue((Path(self.tmp.name) / "safety").is_dir())

    def test_explicit_v5_rollback_restores_exact_old_schema(self):
        backup = Path(self.tmp.name) / "v5.db"
        db.backup_database(backup)
        with closing(sqlite3.connect(backup)) as con:
            for table in ("limit_daily", "limit_locks", "limit_waits", "limit_emergencies", "limit_grants", "limit_audit"):
                con.execute(f"DROP TABLE {table}")
            con.execute("ALTER TABLE limits DROP COLUMN close_opt_in")
            con.execute("ALTER TABLE category_limits DROP COLUMN level")
            con.execute("ALTER TABLE schedules DROP COLUMN level")
            con.execute("PRAGMA user_version=5")
            con.commit()
        db.restore_database(backup, Path(self.tmp.name) / "safety")
        self.assertEqual(db.get_schema_version(), db.LATEST_SCHEMA_VERSION)
        self.assertEqual(next(r for r in policy.decisions_for("game") if r["scope"] == "app")["level"], "block")
        db.restore_database(backup, Path(self.tmp.name) / "safety", rollback_to_v5=True)
        self.assertEqual(db.get_schema_version(), 5)
        with db.get_connection() as con:
            self.assertIsNone(con.execute("SELECT name FROM sqlite_master WHERE name='limit_locks'").fetchone())
        with self.assertRaises(ValueError):
            db.restore_database(Path(self.tmp.name) / "safety" / next(
                (Path(self.tmp.name) / "safety").glob("*.db")).name, Path(self.tmp.name) / "safety", rollback_to_v5=True)

    def test_emergency_can_repeat_and_dashboard_shows_count_and_failed_tracker(self):
        for _ in range(2):
            token = policy.emergency_start("app", "game")
            with db.get_connection() as con:
                con.execute("UPDATE limit_emergencies SET progress=60 WHERE token=?", (token,))
            policy.emergency_step(token, finish=True)
        self.assertEqual(policy.emergency_uses_today(), 2)
        runtime = Path(self.tmp.name) / "runtime"
        runtime.mkdir()
        (runtime / "service-state.json").write_text('{"services":{"tracker":{"status":"failed"}}}', encoding="utf-8")
        with patch.object(api, "RUNTIME_DIR", runtime):
            health = self.client.get("/api/health").get_json()
        self.assertIn("not being enforced", health["limits_warning"])
        self.assertEqual(health["emergency_uses_today"], 2)


if __name__ == "__main__":
    unittest.main()
