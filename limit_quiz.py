"""Server-graded, single-use quizzes for today's reached limits."""
from __future__ import annotations

import json
import uuid
from datetime import date

import db
import limit_policy
import question_sources as sources
import quiz
import quiz_learning

QUESTION_COUNT = 10
PASS_SCORE = 6
MINUTES = (10, 15, 30, 60)
MAX_SKIPS = 2


def allowance() -> dict:
    enabled = bool(db.get_user_setting("quiz_cap_enabled", False))
    cap = int(db.get_user_setting("quiz_cap_minutes", 60))
    with db.get_connection() as con:
        used = int(con.execute("SELECT COALESCE(SUM(minutes),0) FROM quiz_grants WHERE day=?",
                               (date.today().isoformat(),)).fetchone()[0])
    remaining = max(0, cap - used) if enabled else None
    return {"enabled": enabled, "cap_minutes": cap, "earned_minutes": used,
            "remaining_minutes": remaining,
            "choices": [m for m in MINUTES if remaining is None or m <= remaining]}


def options(app: str) -> list[dict]:
    return [{"scope": r["scope"], "target": r["target"], "level": r["level"]}
            for r in limit_policy.decisions_for(app)]


def _check_minutes(minutes: int) -> None:
    if type(minutes) is not int or minutes not in allowance()["choices"]:
        raise ValueError("Choose an available amount of time within today's allowance")


def _excluded(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT fingerprint FROM quiz_seen UNION SELECT fingerprint FROM quiz_reports")}


def start(app: str, scope: str, target: str, minutes: int, questions: list[dict] | None = None) -> dict:
    with db.policy_transaction() as con:
        _check_minutes(minutes)
        if not any(r["scope"] == scope and r["target"] == target for r in options(app)):
            raise ValueError("This limit is no longer reached")
        excluded = _excluded(con)
        if questions is None:
            pack = sources.cached_questions()
            questions = []
            for _ in range(QUESTION_COUNT):
                q = sources.fresh_question(excluded, pack)
                excluded.add(sources.fingerprint(q))
                questions.append(q)
        if len(questions) != QUESTION_COUNT:
            raise ValueError("A limit quiz must contain ten questions")
        for q in questions:
            q["fingerprint"] = sources.fingerprint(q)
            q.setdefault("date", date.today().isoformat())
            q.setdefault("source", "https://en.wikipedia.org/wiki/Order_of_operations")
            q.setdefault("kind", "bodmas")
        if len({q["fingerprint"] for q in questions}) != QUESTION_COUNT:
            raise ValueError("Questions must be unique")
        for q in questions:
            con.execute("INSERT OR IGNORE INTO quiz_seen VALUES(?,?)",
                        (q["fingerprint"], date.today().isoformat()))
        grant_id = str(uuid.uuid4())
        cur = con.execute(
            "INSERT INTO limit_quiz_attempts(day,created_at,app_id,scope,target,minutes,questions_json,"
            "answers_json,grant_id) VALUES(?,?,?,?,?,?,?,?,?)",
            (date.today().isoformat(), db._utc_now_iso(), app, scope, target, minutes,
             json.dumps(questions), json.dumps([None] * QUESTION_COUNT), grant_id))
        return {"attempt_id": cur.lastrowid, "total_questions": QUESTION_COUNT, "pass_threshold": PASS_SCORE,
                "requested_extra_mins": minutes, "scope": scope, "target": target,
                "questions": [{"question": q["question"], "options": q["options"]} for q in questions]}


def _attempt(con, attempt_id: int):
    row = con.execute("SELECT * FROM limit_quiz_attempts WHERE id=? AND day=?",
                      (attempt_id, date.today().isoformat())).fetchone()
    if not row or row["submitted"]:
        raise ValueError("This quiz has expired or has already been submitted")
    return row


def _save(con, attempt_id, questions, answers):
    con.execute("UPDATE limit_quiz_attempts SET questions_json=?,answers_json=? WHERE id=?",
                (json.dumps(questions), json.dumps(answers), attempt_id))


def answer(attempt_id: int, index: int, selected: int) -> dict:
    with db.policy_transaction() as con:
        row = _attempt(con, attempt_id)
        questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
        if not 0 <= index < len(questions) or not 0 <= selected < len(questions[index]["options"]):
            raise ValueError("Invalid question or answer")
        if answers[index] is not None and answers[index] != selected:
            raise ValueError("This answer has already been locked in")
        answers[index] = selected
        _save(con, attempt_id, questions, answers)
        q = questions[index]
        return {"selected": selected, "correct_index": q["correct_index"],
                "is_correct": selected == q["correct_index"], "explanation": q.get("explanation", ""),
                "date": q.get("date"), "source": q.get("source"), "why": q.get("why"),
                "topic": q.get("topic")}


def skip(attempt_id: int, index: int) -> dict:
    with db.policy_transaction() as con:
        row = _attempt(con, attempt_id)
        questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
        if not 0 <= index < QUESTION_COUNT or answers[index] is not None or answers.count(-1) >= MAX_SKIPS:
            raise ValueError("You can skip at most two unanswered questions")
        answers[index] = -1
        _save(con, attempt_id, questions, answers)
        topic = questions[index].get("topic")
        if topic:
            quiz_learning.feedback(topic, "skip")
        return {"skips_remaining": MAX_SKIPS - answers.count(-1)}


def report(attempt_id: int, index: int, reason: str) -> dict:
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
        raise ValueError("Enter a short reason for reporting this question")
    with db.policy_transaction() as con:
        row = _attempt(con, attempt_id)
        questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
        if not 0 <= index < QUESTION_COUNT:
            raise ValueError("Invalid question")
        fp = sources.fingerprint(questions[index])
        con.execute("INSERT OR REPLACE INTO quiz_reports VALUES(?,?,?)", (fp, reason.strip(), date.today().isoformat()))
        excluded = _excluded(con) | {sources.fingerprint(q) for q in questions}
        replacement = sources.fresh_question(excluded, sources.cached_questions())
        questions[index], answers[index] = replacement, None
        con.execute("INSERT OR IGNORE INTO quiz_seen VALUES(?,?)",
                    (sources.fingerprint(replacement), date.today().isoformat()))
        _save(con, attempt_id, questions, answers)
        return {"question": replacement["question"], "options": replacement["options"]}


def finish(attempt_id: int) -> dict:
    with db.policy_transaction() as con:
        row = _attempt(con, attempt_id)
        questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
        if any(a is None for a in answers):
            raise ValueError("Answer or skip all ten questions first")
        result = quiz.grade_attempt(questions, answers, PASS_SCORE)
        if result["passed"]:
            _check_minutes(row["minutes"])
            limit_policy.grant_quiz_time(row["app_id"], row["scope"], row["target"], row["minutes"])
            con.execute("INSERT INTO quiz_grants VALUES(?,?,?,?,?)",
                        (row["grant_id"], row["day"], row["scope"], row["target"], row["minutes"]))
            # Other attempts for the same timer cannot be saved and claimed later.
            con.execute("UPDATE limit_quiz_attempts SET submitted=1 WHERE day=? AND scope=? AND target=? "
                        "AND id != ? AND submitted=0", (row["day"], row["scope"], row["target"], attempt_id))
        con.execute("UPDATE limit_quiz_attempts SET submitted=1 WHERE id=?", (attempt_id,))
        for review, q in zip(result["review"], questions, strict=True):
            review.update(date=q.get("date"), source=q.get("source"), why=q.get("why"))
        return {**result, "applied_extra_mins": row["minutes"] if result["passed"] else 0,
                "scope": row["scope"], "target": row["target"]}
