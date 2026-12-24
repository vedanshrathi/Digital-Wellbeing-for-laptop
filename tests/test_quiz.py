"""Unit and integration tests for the App Limit Quiz Gate (current affairs online / BODMAS offline)."""

from __future__ import annotations

import random
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import api
import db
import enforcement
import quiz
import security
from security import LocalTokenManager

SAMPLE_RSS_SPORTS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Sports</title>
<item><title>India wins dramatic final championship match against Australia - Reuters</title><source>Reuters</source></item>
<item><title>Manchester City clinches late victory in Premier League thriller - BBC Sport</title><source>BBC Sport</source></item>
<item><title>Wimbledon announces record prize money for upcoming grass season - ESPN</title><source>ESPN</source></item>
<item><title>Formula One unveils next generation hybrid power unit regulations - The Guardian</title><source>The Guardian</source></item>
<item><title>Novak Djokovic advances smoothly into semifinal showdown in Paris - Associated Press</title><source>Associated Press</source></item>
<item><title>Olympic committee confirms expanded athletics schedule for Los Angeles - Bloomberg</title><source>Bloomberg</source></item>
<item><title>Barcelona completes transfer signing of rising midfield prodigy - Marca</title><source>Marca</source></item>
<item><title>NBA introduces revised tournament format ahead of winter showcase - CBS Sports</title><source>CBS Sports</source></item>
<item><title>Kenya sweeps marathon podium during thrilling city race weekend - Al Jazeera</title><source>Al Jazeera</source></item>
<item><title>Tokyo baseball club breaks decades old attendance milestone - Kyodo News</title><source>Kyodo News</source></item>
<item><title>Real Madrid secures crucial European group stage away victory - Sky Sports</title><source>Sky Sports</source></item>
<item><title>Sydney hosts packed international rugby test match on Saturday - ABC News</title><source>ABC News</source></item>
</channel></rss>"""

SAMPLE_RSS_OTHER = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Space</title>
<item><title>Astronomers detect distant rocky exoplanet orbiting red dwarf star - NASA</title><source>NASA</source></item>
<item><title>European space probe captures sharp images of icy Jupiter moon - ESA</title><source>ESA</source></item>
<item><title>Telescope observatory discovers rare galaxy cluster forming early - Space.com</title><source>Space.com</source></item>
<item><title>Solar flare forecast upgraded as active sunspot rotates earthward - Nature</title><source>Nature</source></item>
</channel></rss>"""


class TestQuizUnit(unittest.TestCase):
    def test_bodmas_questions_exact_and_unique_across_difficulties(self):
        rng = random.Random(1234)
        for level in ("easy", "medium", "hard"):
            qs = quiz.generate_bodmas_questions(count=20, difficulty=level, rng=rng)
            self.assertEqual(len(qs), 20)
            for q in qs:
                self.assertEqual(len(q["options"]), 4)
                self.assertEqual(len(set(q["options"])), 4, f"Duplicate options in {q}")
                expr = q["question"].split(":", 1)[1].replace("= ?", "").strip()
                expected = quiz.safe_eval_arith(expr)
                self.assertEqual(q["options"][q["correct_index"]], str(expected))

    def test_rss_parsing_and_current_affairs_generation(self):
        sports = quiz.parse_rss_items(SAMPLE_RSS_SPORTS)
        other = quiz.parse_rss_items(SAMPLE_RSS_OTHER)
        self.assertGreaterEqual(len(sports), 10)
        self.assertFalse(sports[0]["title"].endswith("Reuters"))

        qs = quiz.build_questions_from_rss_items(
            sports, other, topic_label="Sports", count=10, rng=random.Random(7)
        )
        self.assertEqual(len(qs), 10)
        for q in qs:
            self.assertEqual(len(q["options"]), 4)
            self.assertEqual(len(set(q["options"])), 4)
            self.assertTrue(0 <= q["correct_index"] <= 3)

    def test_malformed_rss_and_offline_fallback(self):
        self.assertEqual(quiz.parse_rss_items(b"<not valid xml"), [])
        with patch.object(quiz, "is_internet_connected", return_value=True), patch.object(
            quiz, "fetch_rss_items", return_value=[]
        ):
            res = quiz.generate_quiz(topic="finance", count=10, online_enabled=True)
        self.assertEqual(res["mode"], "offline_bodmas")
        self.assertEqual(len(res["questions"]), 10)
        self.assertIsNotNone(res["fallback_reason"])

    def test_default_quiz_is_offline_without_connectivity_check(self):
        with patch.object(quiz, "is_internet_connected") as check, patch.object(
            quiz, "fetch_rss_items"
        ) as fetch:
            res = quiz.generate_quiz(count=3)
        self.assertEqual(res["mode"], "offline_bodmas")
        self.assertFalse(res["online"])
        check.assert_not_called()
        fetch.assert_not_called()

    def test_gemini_generation_requires_separate_opt_in(self):
        items = [{"title": "A recent headline with enough details for quiz questions", "source": "Test"}]
        with patch.object(quiz, "fetch_rss_items", side_effect=[items, items, items, items]), patch.object(
            quiz, "_optional_llm_questions", return_value=None
        ) as llm, patch.object(quiz, "build_questions_from_rss_items", return_value=[]):
            quiz.generate_current_affairs_questions("sports", count=2, gemini_enabled=False)
            llm.assert_not_called()
            quiz.generate_current_affairs_questions("sports", count=2, gemini_enabled=True)
            llm.assert_called_once()

    def test_grading_and_validators(self):
        qs = [{"question": f"Q{i}", "options": ["0", "1", "2", "3"], "correct_index": 2} for i in range(10)]
        ans_pass = [2] * 7 + [0] * 3
        ans_fail = [2] * 6 + [0] * 4
        self.assertTrue(quiz.grade_attempt(qs, ans_pass, 7)["passed"])
        self.assertFalse(quiz.grade_attempt(qs, ans_fail, 7)["passed"])

        with self.assertRaises(security.ValidationError):
            security.validate_country_name("<script>alert(1)</script>")
        with self.assertRaises(security.ValidationError):
            security.validate_quiz_answers([0, 1], 10)
        self.assertEqual(security.validate_country_name("  United  Kingdom "), "United Kingdom")


class TestQuizIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "quiz_test.db"
        db.set_db_path(self.db_path)
        db.init_db()
        self.tokens = LocalTokenManager("quiz-test-token")
        self.app = api.create_app(token_manager=self.tokens, enable_rate_limit=False, require_token=True)
        self.client = self.app.test_client()
        self.headers = {"X-Wellbeing-Token": "quiz-test-token"}

        # Seed an already-reached 60m limit on Chrome (65m used)
        today = date.today().isoformat()
        with db.get_connection() as con:
            con.execute(
                "INSERT INTO usage (app_name, date, seconds, last_seen) VALUES (?, ?, ?, ?)",
                ("chrome", today, 65 * 60, f"{today}T12:00:00"),
            )
        db.upsert_limit("chrome", 60, True, enforcement_mode="notify")

    def tearDown(self):
        self._tmp.cleanup()

    def test_exhausted_limit_blocks_bypass_with_423(self):
        self.assertEqual(db.get_schema_version(), db.LATEST_SCHEMA_VERSION)

        # Raise, disable, set 0, delete, snooze, override must all return 423
        for payload in (
            [{"app_name": "chrome", "limit_mins": 90, "enabled": True}],
            [{"app_name": "chrome", "limit_mins": 60, "enabled": False}],
            [{"app_name": "chrome", "limit_mins": 0, "enabled": True}],
        ):
            r = self.client.post("/api/limits", json=payload, headers=self.headers)
            self.assertEqual(r.status_code, 423)
            self.assertTrue(r.get_json()["quiz_required"])

        self.assertEqual(self.client.delete("/api/limits/chrome", headers=self.headers).status_code, 423)
        self.assertEqual(self.client.post("/api/limits/chrome/snooze", json={"minutes": 5}, headers=self.headers).status_code, 423)
        self.assertEqual(self.client.post("/api/limits/chrome/override", json={"minutes": 15}, headers=self.headers).status_code, 423)

        # Lowering or changing enforcement mode stays allowed without a quiz
        r_ok = self.client.post(
            "/api/limits",
            json=[{"app_name": "chrome", "limit_mins": 45, "enabled": True, "enforcement_mode": "gentle_reminder"}],
            headers=self.headers,
        )
        self.assertEqual(r_ok.status_code, 200)

    def test_connectivity_check_requires_explicit_online_quiz_opt_in(self):
        with patch.object(quiz, "is_internet_connected", return_value=False) as connectivity, patch.object(
            quiz, "fetch_rss_items"
        ) as fetch:
            status = self.client.get("/api/quiz/status").get_json()
            self.assertFalse(status["online_enabled"])
            self.assertFalse(status["network_checked"])
            connectivity.assert_not_called()
            offline = self.client.post(
                "/api/quiz/start", json={"app_name": "chrome"}, headers=self.headers
            )
            self.assertEqual(offline.status_code, 201)
            self.assertEqual(offline.get_json()["mode"], "offline_bodmas")
            connectivity.assert_not_called()
            fetch.assert_not_called()

            saved = self.client.post(
                "/api/settings", json={"online_quizzes_enabled": True}, headers=self.headers
            )
            self.assertEqual(saved.status_code, 200)
            status = self.client.get("/api/quiz/status").get_json()
            self.assertTrue(status["online_enabled"])
            self.assertFalse(status["network_checked"])
            connectivity.assert_not_called()

            started = self.client.post(
                "/api/quiz/start", json={"app_name": "chrome"}, headers=self.headers
            )
            self.assertEqual(started.status_code, 201)
            self.assertIsNotNone(started.get_json()["fallback_reason"])
            connectivity.assert_called_once()

    def test_gemini_opt_in_requires_online_quizzes_and_an_api_key(self):
        with patch.object(quiz, "has_llm_api_key", return_value=False):
            no_online = self.client.post(
                "/api/settings", json={"gemini_quiz_enabled": True}, headers=self.headers
            )
            self.assertEqual(no_online.status_code, 400)
            self.assertFalse(db.get_user_setting("gemini_quiz_enabled", False))

            db.set_user_setting("online_quizzes_enabled", True)
            no_key = self.client.post(
                "/api/settings", json={"gemini_quiz_enabled": True}, headers=self.headers
            )
            self.assertEqual(no_key.status_code, 400)
            self.assertFalse(db.get_user_setting("gemini_quiz_enabled", False))

        with patch.object(quiz, "has_llm_api_key", return_value=True):
            accepted = self.client.post(
                "/api/settings", json={"gemini_quiz_enabled": True}, headers=self.headers
            )
            self.assertEqual(accepted.status_code, 200)
            self.assertTrue(db.get_user_setting("gemini_quiz_enabled", False))

    def test_offline_bodmas_pass_extends_today_temp_limit_and_fail_does_not(self):
        with patch.object(quiz, "is_internet_connected", return_value=False):
            st = self.client.get("/api/quiz/status").get_json()
            self.assertFalse(st["online"])
            self.assertFalse(st["network_checked"])
            self.assertEqual(st["mode"], "offline_bodmas")

            started = self.client.post(
                "/api/quiz/start",
                json={"app_name": "chrome", "requested_extra_mins": 15, "difficulty": "easy"},
                headers=self.headers,
            )
            self.assertEqual(started.status_code, 201)
            payload = started.get_json()
            self.assertEqual(payload["mode"], "offline_bodmas")
            self.assertEqual(len(payload["questions"]), 10)
            for q in payload["questions"]:
                self.assertNotIn("correct_index", q)

            # Fail submission: submit wrong answers
            stored = db.get_quiz_attempt(payload["attempt_id"])
            wrong = [(q["correct_index"] + 1) % 4 for q in stored["questions"]]
            fail_resp = self.client.post(
                f"/api/quiz/{payload['attempt_id']}/submit",
                json={"answers": wrong},
                headers=self.headers,
            )
            self.assertEqual(fail_resp.status_code, 200)
            self.assertFalse(fail_resp.get_json()["passed"])
            self.assertTrue(db.is_app_limit_reached("chrome")["reached"])

            # Start a fresh quiz and pass it
            started2 = self.client.post(
                "/api/quiz/start",
                json={"app_name": "chrome", "requested_extra_mins": 15, "difficulty": "easy"},
                headers=self.headers,
            ).get_json()
            stored2 = db.get_quiz_attempt(started2["attempt_id"])
            correct = [q["correct_index"] for q in stored2["questions"]]

            pass_resp = self.client.post(
                f"/api/quiz/{started2['attempt_id']}/submit",
                json={"answers": correct, "auto_apply": True},
                headers=self.headers,
            )
            self.assertEqual(pass_resp.status_code, 200)
            pdata = pass_resp.get_json()
            self.assertTrue(pdata["passed"])
            self.assertEqual(pdata["score"], 10)
            self.assertEqual(pdata["new_limit_mins"], 80)  # 65 used + 15 extra

            # Duplicate submit rejected
            dup = self.client.post(
                f"/api/quiz/{started2['attempt_id']}/submit",
                json={"answers": correct},
                headers=self.headers,
            )
            self.assertEqual(dup.status_code, 409)

            # Tracker limit evaluation now sees Chrome as under its extended temp limit!
            lim_status = db.get_limit_status("chrome")
            decision = enforcement.evaluate_limit(
                "chrome",
                lim_status["seconds"],
                lim_status["limit_mins"],
                lim_status["enabled"],
                "notify",
            )
            self.assertEqual(decision.action, "none")

    def test_online_current_affairs_and_single_use_grant_token(self):
        db.set_user_setting("online_quizzes_enabled", True)
        with patch.object(quiz, "is_internet_connected", return_value=True), patch.object(
            quiz,
            "fetch_rss_items",
            side_effect=lambda q, **kw: quiz.parse_rss_items(
                SAMPLE_RSS_OTHER if "space" in q else SAMPLE_RSS_SPORTS
            ),
        ):
            started = self.client.post(
                "/api/quiz/start",
                json={"app_name": "chrome", "requested_extra_mins": 20, "topic": "country", "country": "India"},
                headers=self.headers,
            )
            self.assertEqual(started.status_code, 201)
            payload = started.get_json()
            self.assertEqual(payload["mode"], "online_current_affairs")
            self.assertEqual(payload["topic"], "country:India")
            self.assertEqual(len(payload["questions"]), 10)

            stored = db.get_quiz_attempt(payload["attempt_id"])
            correct = [q["correct_index"] for q in stored["questions"]]
            sub = self.client.post(
                f"/api/quiz/{payload['attempt_id']}/submit",
                json={"answers": correct, "auto_apply": False},
                headers=self.headers,
            ).get_json()
            self.assertTrue(sub["passed"])
            grant = sub["grant_token"]
            self.assertTrue(grant)

            # First use of single-use grant unlocks snooze
            ok = self.client.post(
                "/api/limits/chrome/snooze",
                json={"minutes": 5, "quiz_grant_token": grant},
                headers=self.headers,
            )
            self.assertEqual(ok.status_code, 200)

            # Replay of same grant is rejected with 423
            replay = self.client.post(
                "/api/limits/chrome/override",
                json={"minutes": 15, "quiz_grant_token": grant},
                headers=self.headers,
            )
            self.assertEqual(replay.status_code, 423)


if __name__ == "__main__":
    unittest.main()
