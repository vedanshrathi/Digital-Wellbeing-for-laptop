"""Regression tests for daily quiz extensions and the limit window."""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import api
import db
import limit_overlay
import limit_policy as policy
import limit_quiz
import quiz
from security import LocalTokenManager


class TestDailyQuiz(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(db.set_db_path, db.DB_PATH)
        db.set_db_path(Path(self.tmp.name) / "test.db")
        db.init_db()
        db.upsert_limit("game", 1, True, "block", "Games")
        policy.record_seconds("game", 65, datetime.now())
        self.client = api.create_app(token_manager=LocalTokenManager("test"),
                                     enable_rate_limit=False, require_token=True).test_client()
        self.headers = {"X-Wellbeing-Token": "test"}

    def post(self, path, data=None):
        return self.client.post("/api/limits/quiz/" + path, json=data or {}, headers=self.headers)

    def start(self):
        response = self.post("start", {"app_name": "game", "scope": "app", "target": "game",
                                       "requested_extra_mins": 10})
        self.assertEqual(response.status_code, 201, response.get_json())
        return response.get_json()

    def complete(self, attempt, correct_count):
        with db.get_connection() as con:
            questions = json.loads(con.execute("SELECT questions_json FROM limit_quiz_attempts WHERE id=?",
                                               (attempt["attempt_id"],)).fetchone()[0])
        for index, question in enumerate(questions):
            correct = question["correct_index"]
            selected = correct if index < correct_count else (correct + 1) % len(question["options"])
            response = self.post(f"{attempt['attempt_id']}/answer", {"index": index, "selected": selected})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["correct_index"], correct)
        return self.post(f"{attempt['attempt_id']}/finish")

    def test_fail_retry_pass_and_expire_at_usage_limit(self):
        attempt = self.start()
        self.assertEqual(attempt["pass_threshold"], 6)
        self.assertTrue(all("correct_index" not in q for q in attempt["questions"]))
        self.assertEqual(self.post(f"{attempt['attempt_id']}/finish").status_code, 409)
        failed = self.complete(attempt, 5).get_json()
        self.assertFalse(failed["passed"])
        self.assertTrue(policy.decisions_for("game"))
        self.assertEqual(self.post(f"{attempt['attempt_id']}/finish").status_code, 409)
        retry = self.start()
        self.assertNotEqual(retry["attempt_id"], attempt["attempt_id"])
        passed = self.complete(retry, 6).get_json()
        self.assertTrue(passed["passed"])
        self.assertEqual(passed["applied_extra_mins"], 10)
        self.assertFalse(policy.decisions_for("game"))
        self.assertFalse(self.client.get("/api/today").get_json()[0]["limit_reached"] if
                         self.client.get("/api/today").get_json() else False)
        policy.record_seconds("game", 601, datetime.now())
        self.assertTrue(policy.decisions_for("game"))

    def test_answer_cannot_be_changed_and_scope_must_match(self):
        self.assertEqual(self.post("start", {"app_name": "game", "scope": "app", "target": "other", "requested_extra_mins": 10}).status_code, 409)
        attempt = self.start()
        self.assertEqual(self.post(f"{attempt['attempt_id']}/answer", {"index": 0, "selected": 0}).status_code, 200)
        self.assertEqual(self.post(f"{attempt['attempt_id']}/answer", {"index": 0, "selected": 1}).status_code, 409)

    def test_export_does_not_reveal_unanswered_quiz_keys(self):
        self.start()
        exported = db.export_all_user_data()["data"]["limit_quiz_attempts"]
        questions = json.loads(exported[0]["questions_json"])
        self.assertTrue(all(set(q) == {"question", "options"} for q in questions))

    def test_restore_keeps_extension_and_invalidates_pending_quiz(self):
        backup = Path(self.tmp.name) / "old.db"
        db.backup_database(backup)
        pending = limit_quiz.start("game", "app", "game", 10, quiz.generate_bodmas_questions())
        self.complete(self.start(), 6)
        db.restore_database(backup, Path(self.tmp.name) / "backups")
        self.assertFalse(policy.decisions_for("game"))
        self.assertEqual(self.post(f"{pending['attempt_id']}/answer", {"index": 0, "selected": 0}).status_code, 409)

    def test_v7_migration_creates_backup(self):
        with db.get_connection() as con:
            con.execute("DROP TABLE limit_extensions")
            con.execute("DROP TABLE limit_quiz_attempts")
            con.execute("PRAGMA user_version=7")
        db.init_db()
        self.assertEqual(db.get_schema_version(), db.LATEST_SCHEMA_VERSION)
        self.assertTrue(list((Path(self.tmp.name) / "backups").glob("*.db")))
        self.assertTrue(policy.decisions_for("game"))

    def test_privacy_deletes_quiz_answers_but_keeps_limit_state(self):
        self.complete(self.start(), 6)
        db.delete_all_history()
        with db.get_connection() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM limit_quiz_attempts").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM limit_extensions").fetchone()[0], 1)

    def test_retry_questions_are_fresh_and_report_replaces_without_penalty(self):
        first, second = self.start(), self.start()
        self.assertTrue({q["question"] for q in first["questions"]}.isdisjoint(
            q["question"] for q in second["questions"]))
        aid = second["attempt_id"]
        old = second["questions"][0]["question"]
        replacement = self.post(f"{aid}/report", {"index": 0, "reason": "Unclear question"}).get_json()
        self.assertNotEqual(replacement["question"], old)
        self.assertEqual(self.post(f"{aid}/finish").status_code, 409)
        self.assertEqual(self.post(f"{aid}/skip", {"index": 1}).status_code, 200)
        self.assertEqual(self.post(f"{aid}/skip", {"index": 2}).status_code, 200)
        self.assertEqual(self.post(f"{aid}/skip", {"index": 3}).status_code, 409)
        self.assertEqual(self.post(f"{aid}/answer", {"index": 1, "selected": 0}).status_code, 409)

    def test_daily_cap_rechecked_and_preserved_on_delete_and_restore(self):
        db.set_user_setting("quiz_cap_enabled", True)
        db.set_user_setting("quiz_cap_minutes", 10)
        backup = Path(self.tmp.name) / "before.db"
        db.backup_database(backup)
        db.upsert_limit("other", 1, True, "block", "Games")
        policy.record_seconds("other", 65, datetime.now())
        a, b = self.start(), limit_quiz.start("other", "app", "other", 10)
        self.assertTrue(self.complete(a, 6).get_json()["passed"])
        self.assertEqual(limit_quiz.allowance()["remaining_minutes"], 0)
        self.assertEqual(self.complete(b, 6).status_code, 409)
        db.delete_all_history()
        self.assertEqual(limit_quiz.allowance()["earned_minutes"], 10)
        db.restore_database(backup, Path(self.tmp.name) / "backups")
        self.assertEqual(limit_quiz.allowance()["earned_minutes"], 10)
        self.assertEqual(limit_quiz.allowance()["choices"], [])

    def test_simultaneous_attempt_cannot_be_claimed_after_first_grant(self):
        first, second = self.start(), self.start()
        self.assertTrue(self.complete(first, 6).get_json()["passed"])
        self.assertEqual(self.post(f"{second['attempt_id']}/answer", {"index": 0, "selected": 0}).status_code, 409)

    def test_midnight_expires_pending_quiz(self):
        from datetime import date, timedelta

        attempt = self.start()
        class Tomorrow(date):
            @classmethod
            def today(cls):
                return date.today() + timedelta(days=1)
        with patch.object(limit_quiz, "date", Tomorrow):
            self.assertEqual(self.post(f"{attempt['attempt_id']}/answer", {"index": 0, "selected": 0}).status_code, 409)


class TestLimitWindow(unittest.TestCase):
    def test_emergency_click_starts_countdown_and_errors_are_visible(self):
        win = limit_overlay.LimitWindow.__new__(limit_overlay.LimitWindow)
        win.key, win.token = ("app", "game", "block"), None
        win.progress, win.exit_button = MagicMock(), MagicMock()
        with patch.object(policy, "emergency_start", return_value="token") as start:
            win.emergency()
            start.assert_called_once_with("app", "game")
            self.assertEqual(win.token, "token")
            win.exit_button.config.assert_called_with(text="Emergency exit in 60 seconds", state="disabled")
        win.token = None
        with patch.object(policy, "emergency_start", side_effect=ValueError("expired")):
            win.emergency()
            win.progress.config.assert_called_with(text="Could not start emergency exit: expired")

    def test_visible_window_is_not_reactivated_on_every_tick(self):
        win = limit_overlay.LimitWindow.__new__(limit_overlay.LimitWindow)
        win.root, win.heading, win.message = MagicMock(), MagicMock(), MagicMock()
        win.progress, win.uses, win.exit_button = MagicMock(), MagicMock(), MagicMock()
        win.root.state.return_value = "normal"
        win.exit_button.cget.return_value = "Emergency exit · wait 60 seconds"
        win.exit_button.instate.return_value = False
        win.key = ("app", "game", "block")
        win.token = None
        win.position = MagicMock()
        req = {"parent": os.getpid(), "updated": time.time(), "scope": "app", "target": "game",
               "level": "block", "app": "Game", "hwnd": 123}
        with (patch.object(db, "get_runtime_state", return_value=json.dumps(req)),
              patch.object(limit_overlay, "foreground_pid", return_value=os.getpid())):
            win.tick()
        win.root.deiconify.assert_not_called()
        win.root.withdraw.assert_not_called()
        win.root.after.assert_called_once()


if __name__ == "__main__":
    unittest.main()
