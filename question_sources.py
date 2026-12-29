"""Signed, opt-in current-affairs packs and local arithmetic fallback."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import sqlite3
import threading
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import db
import quiz
import quiz_learning

ROOT = Path(__file__).resolve().parent
RELEASE = "https://github.com/vedanshrathi/Digital-Wellbeing-for-laptop/releases/latest/download/"
PACK = "wellbeing-current-affairs-v1.json"
MAX_BYTES = 2 * 1024 * 1024
MAX_AGE = 24 * 3600
_lock = threading.Lock()
_running = False
_status = "Not checked"
_last_check = 0.0
log = logging.getLogger("question-sources")


def fingerprint(question: dict) -> str:
    text = " ".join(question["question"].casefold().split())
    return hashlib.sha256(text.encode()).hexdigest()


def validate_pack(payload: bytes, signature: bytes, public_key: bytes | None = None) -> list[dict]:
    if len(payload) > MAX_BYTES:
        raise ValueError("Question pack is too large")
    key = public_key or base64.b64decode((ROOT / "pack-public-key.txt").read_text().strip(), validate=True)
    Ed25519PublicKey.from_public_bytes(key).verify(signature, payload)
    pack = json.loads(payload)
    if not isinstance(pack, dict) or pack.get("version") != 1 or not isinstance(pack.get("questions"), list):
        raise ValueError("Unsupported question pack")
    published_at = date.fromisoformat(pack["published_at"])
    if published_at > date.today():
        raise ValueError("Question pack is dated in the future")
    result, ids, texts = [], set(), set()
    today = date.today()
    for q in pack["questions"]:
        if not isinstance(q, dict):
            raise TypeError("Invalid question")
        opts = q.get("options")
        if (not isinstance(q.get("id"), str) or not q["id"] or q["id"] in ids
                or q.get("topic") not in quiz_learning.TOPICS
                or not isinstance(q.get("question"), str) or not q["question"].strip()
                or not isinstance(opts, list) or len(opts) != 4
                or any(not isinstance(o, str) or not o.strip() for o in opts)
                or len({o.strip().casefold() for o in opts}) != 4
                or type(q.get("correct_index")) is not int or not 0 <= q["correct_index"] < 4
                or not isinstance(q.get("explanation"), str) or not q["explanation"].strip()):
            raise ValueError("Invalid question fields")
        published = date.fromisoformat(q["date"])
        url = urlparse(q["source"])
        if published > today or published < today - timedelta(days=30):
            continue
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError("Source must be an HTTPS link")
        fp = fingerprint(q)
        if fp in texts:
            raise ValueError("Duplicate question")
        ids.add(q["id"])
        texts.add(fp)
        result.append({**q, "fingerprint": fp, "kind": "current_affairs"})
    return result


class _ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, deadline):
        self.deadline = deadline

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname not in {
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
            "github-releases.githubusercontent.com",
        }:
            raise ValueError("Unexpected release redirect")
        req.timeout = self.deadline - time.monotonic()
        if req.timeout <= 0:
            raise TimeoutError()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def refresh_async() -> None:
    """Start at most one bounded background fetch after explicit consent."""
    global _running, _status, _last_check
    if not db.get_user_setting("affairs_consent", False):
        return
    with _lock:
        if _running or time.monotonic() - _last_check < 60:
            return
        _running = True
        if _status != "Question pack ready":
            _status = "Checking for a question pack"
        _last_check = time.monotonic()

    def work():
        global _running, _status
        try:
            deadline = time.monotonic() + 4
            opener = urllib.request.build_opener(_ReleaseRedirect(deadline))
            def fetch(name):
                if not db.get_user_setting("affairs_consent", False):
                    raise ValueError("Consent was turned off")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                req = urllib.request.Request(RELEASE + name, headers={"User-Agent": "DigitalWellbeing-QuestionPack"})
                with opener.open(req, timeout=remaining) as response:
                    chunks, size = [], 0
                    while size <= MAX_BYTES:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError()
                        sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
                        if sock is not None:
                            sock.settimeout(remaining)
                        chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        size += len(chunk)
                    return b"".join(chunks)
            payload, signature = fetch(PACK), fetch(PACK + ".sig")
            questions = validate_pack(payload, signature)
            if time.monotonic() > deadline:
                raise TimeoutError()
            with db.policy_transaction() as con:
                if not db.get_user_setting("affairs_consent", False):
                    return
                con.execute("INSERT OR REPLACE INTO quiz_pack_cache VALUES(1,?,?,?,?,?)",
                            (payload, signature, time.time(), 1, json.loads(payload)["published_at"]))
                con.execute("DELETE FROM quiz_pack_questions")
                con.executemany("INSERT INTO quiz_pack_questions VALUES(?,?,?,?,?,?,?,?,?)",
                                [(q["id"], q["fingerprint"], q["topic"], q["question"], json.dumps(q["options"]),
                                  q["correct_index"], q["explanation"], q["source"], q["date"]) for q in questions])
            _status = "Question pack ready"
        except (OSError, ValueError, TypeError, KeyError, InvalidSignature, sqlite3.Error,
                http.client.HTTPException) as exc:
            log.info("Question pack unavailable: %s", type(exc).__name__)
            _status = "Question pack unavailable; using offline math"
            with db.get_connection() as con:
                con.execute("DELETE FROM quiz_pack_cache")
                con.execute("DELETE FROM quiz_pack_questions")
        finally:
            with _lock:
                _running = False

    threading.Thread(target=work, name="question-pack-refresh", daemon=True).start()


def status() -> str:
    return _status if db.get_user_setting("affairs_consent", False) else "Current affairs are off"


def cached_questions() -> list[dict]:
    if not db.get_user_setting("affairs_consent", False):
        return []
    with db.get_connection() as con:
        row = con.execute("SELECT * FROM quiz_pack_cache WHERE id=1").fetchone()
    if _status != "Question pack ready" or not row or not 0 <= time.time() - row["fetched_at"] < MAX_AGE:
        return []
    try:
        return validate_pack(row["payload"], row["signature"])
    except (ValueError, TypeError, KeyError, InvalidSignature, OSError):
        return []


def math_question() -> dict:
    q = quiz.generate_bodmas_questions(count=1)[0]
    q.update(kind="bodmas", date=date.today().isoformat(),
             source="https://en.wikipedia.org/wiki/Order_of_operations")
    q["fingerprint"] = fingerprint(q)
    return q


def fresh_question(excluded: set[str], pack: list[dict], rng=None) -> dict:
    available = [q for q in pack if fingerprint(q) not in excluded]
    topic, why = quiz_learning.choose({q["topic"] for q in available}, rng)
    if topic:
        picker = rng or __import__("random").SystemRandom()
        q = picker.choice([q for q in available if q["topic"] == topic])
        return {**q, "fingerprint": fingerprint(q), "why": why}
    for _ in range(1000):
        q = math_question()
        if q["fingerprint"] not in excluded:
            return {**q, "why": "Offline arithmetic"}
    raise ValueError("No fresh questions are available. Reset quiz history to try again.")
