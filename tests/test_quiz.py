"""Tests for offline questions, signed packs and local interest learning."""
import io
import json
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import api
import db
import question_sources as sources
import quiz
import quiz_learning as learning


class QuizSourcesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(db.set_db_path, db.DB_PATH)
        db.set_db_path(Path(self.tmp.name) / "quiz.db")
        db.init_db()

    def test_math_is_correct_unique_and_safe(self):
        for level in ("easy", "medium", "hard"):
            qs = quiz.generate_bodmas_questions(20, level, random.Random(42))
            self.assertEqual(len({sources.fingerprint(q) for q in qs}), 20)
            for q in qs:
                expression = q["question"].split(":", 1)[1].replace("= ?", "").strip()
                self.assertEqual(q["options"][q["correct_index"]], str(quiz.safe_eval_arith(expression)))
                self.assertEqual(len(set(q["options"])), 4)
        with self.assertRaises(ValueError):
            quiz.safe_eval_arith("__import__('os')")

    def test_signed_pack_rejects_tampering_and_old_questions(self):
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        q = {"id": "sample", "topic": "science", "question": "Which planet is closest to the Sun?",
             "options": ["Mercury", "Earth", "Mars", "Venus"], "correct_index": 0,
             "explanation": "Mercury orbits closest to the Sun.", "date": date.today().isoformat(),
             "source": "https://science.nasa.gov/mercury/"}
        payload = json.dumps({"version": 1, "published_at": date.today().isoformat(), "questions": [q]}).encode()
        self.assertEqual(len(sources.validate_pack(payload, key.sign(payload), public)), 1)
        with self.assertRaises(InvalidSignature):
            sources.validate_pack(payload + b" ", key.sign(payload), public)
        q["date"] = (date.today() - timedelta(days=31)).isoformat()
        payload = json.dumps({"version": 1, "published_at": date.today().isoformat(), "questions": [q]}).encode()
        self.assertEqual(sources.validate_pack(payload, key.sign(payload), public), [])
        q["date"] = date.today().isoformat()
        q["options"] = ["same"] * 4
        payload = json.dumps({"version": 1, "published_at": date.today().isoformat(), "questions": [q]}).encode()
        with self.assertRaises(ValueError):
            sources.validate_pack(payload, key.sign(payload), public)

    def test_default_offline_never_opens_network(self):
        with patch("urllib.request.build_opener") as opener:
            sources.refresh_async()
            self.assertEqual(sources.cached_questions(), [])
            self.assertEqual(sources.fresh_question(set(), [])["kind"], "bodmas")
            opener.assert_not_called()

    def test_refresh_validates_and_caches_then_falls_back_on_failure(self):
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        q = {"id": "q1", "topic": "science", "question": "Which planet is closest to the Sun?",
             "options": ["Mercury", "Earth", "Mars", "Venus"], "correct_index": 0,
             "explanation": "Mercury is closest.", "date": date.today().isoformat(),
             "source": "https://science.nasa.gov/mercury/"}
        payload = json.dumps({"version": 1, "published_at": date.today().isoformat(), "questions": [q]}).encode()
        validate = sources.validate_pack
        class ImmediateThread:
            def __init__(self, target, **_kwargs):
                self.target = target
            def start(self):
                self.target()
        def response(data):
            result = MagicMock()
            result.__enter__.return_value = io.BytesIO(data)
            return result
        learning.configure(True, ["science"])
        opener = MagicMock()
        opener.open.side_effect = [response(payload), response(key.sign(payload))]
        with (patch.multiple(sources, _running=False, _last_check=-1e9, _status="Not checked"),
              patch.object(sources.threading, "Thread", ImmediateThread),
              patch("urllib.request.build_opener", return_value=opener),
              patch.object(sources, "validate_pack", side_effect=lambda p, s: validate(p, s, public))):
            sources.refresh_async()
            self.assertEqual(sources.cached_questions()[0]["id"], "q1")
            with db.get_connection() as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM quiz_pack_questions").fetchone()[0], 1)
            sources._last_check = -1e9
            opener.open.side_effect = [response(payload), response(b"invalid")]
            sources.refresh_async()
            self.assertEqual(sources.cached_questions(), [])
            self.assertEqual(sources.fresh_question(set(), [])["kind"], "bodmas")

    def test_preferences_seeded_sampling_and_reset(self):
        learning.configure(True, ["science", "sports"])
        learning.feedback("science", "like")
        learning.feedback("sports", "less")
        before = learning.preferences()
        def sample():
            rng = random.Random(71)
            return [learning.choose({"science", "sports", "world"}, rng)[0] for _ in range(100)]
        self.assertEqual(sample(), sample())
        self.assertEqual(set(sample()), {"science", "sports"})
        self.assertEqual(before, learning.preferences())
        learning.reset()
        self.assertTrue(all(t["positive"] == t["negative"] == 0 for t in learning.preferences()["topics"]))
        learning.reset(delete=True)
        self.assertFalse(learning.preferences()["consent"])
        with self.assertRaises(ValueError):
            learning.configure(True, [[]])

    def test_legacy_routes_removed(self):
        client = api.create_app(enable_rate_limit=False, require_token=False).test_client()
        for path in ("/api/quiz/status", "/api/quiz/grant", "/api/quiz/generate"):
            self.assertEqual(client.get(path).status_code, 404)


if __name__ == "__main__":
    unittest.main()
