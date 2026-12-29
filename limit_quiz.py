"""Server-graded, single-use quizzes for today's reached limits."""
from __future__ import annotations

import json
from datetime import date

import db
import limit_policy
import quiz

QUESTION_COUNT = 10
PASS_SCORE = 6


def options(app: str) -> list[dict]:
    return [{"scope": r["scope"], "target": r["target"], "level": r["level"]}
            for r in limit_policy.decisions_for(app)]


def start(app: str, scope: str, target: str, minutes: int, questions: list[dict]) -> dict:
    if len(questions) != QUESTION_COUNT:
        raise ValueError("A limit quiz must contain ten questions")
    with db.policy_transaction() as con:
        if not any(r["scope"] == scope and r["target"] == target for r in options(app)):
            raise ValueError("This limit is no longer reached")
        cur = con.execute(
            "INSERT INTO limit_quiz_attempts(day,created_at,app_id,scope,target,minutes,questions_json,answers_json) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (date.today().isoformat(), db._utc_now_iso(), app, scope, target, minutes,
             json.dumps(questions), json.dumps([None] * QUESTION_COUNT)),
        )
        return {"attempt_id": cur.lastrowid, "total_questions": QUESTION_COUNT, "pass_threshold": PASS_SCORE,
                "requested_extra_mins": minutes, "scope": scope, "target": target,
                "questions": [{"question": q["question"], "options": q["options"]} for q in questions]}


def _attempt(con, attempt_id: int):
    row = con.execute("SELECT * FROM limit_quiz_attempts WHERE id=? AND day=?",
                      (attempt_id, date.today().isoformat())).fetchone()
    if not row or row["submitted"]:
        raise ValueError("This quiz has expired or has already been submitted")
    return row


def answer(attempt_id: int, index: int, selected: int) -> dict:
    with db.policy_transaction() as con:
        row = _attempt(con, attempt_id)
        questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
        if not 0 <= index < len(questions) or not 0 <= selected < len(questions[index]["options"]):
            raise ValueError("Invalid question or answer")
        if answers[index] is not None and answers[index] != selected:
            raise ValueError("This answer has already been locked in")
        answers[index] = selected
        con.execute("UPDATE limit_quiz_attempts SET answers_json=? WHERE id=?", (json.dumps(answers), attempt_id))
        q = questions[index]
        return {"selected": selected, "correct_index": q["correct_index"],
                "is_correct": selected == q["correct_index"], "explanation": q.get("explanation", "")}


def finish(attempt_id: int) -> dict:
    with db.policy_transaction() as con:
        row = _attempt(con, attempt_id)
        questions, answers = json.loads(row["questions_json"]), json.loads(row["answers_json"])
        if any(a is None for a in answers):
            raise ValueError("Answer all ten questions first")
        result = quiz.grade_attempt(questions, answers, PASS_SCORE)
        if result["passed"]:
            limit_policy.grant_quiz_time(row["app_id"], row["scope"], row["target"], row["minutes"])
        con.execute("UPDATE limit_quiz_attempts SET submitted=1 WHERE id=?", (attempt_id,))
        return {**result, "applied_extra_mins": row["minutes"] if result["passed"] else 0,
                "scope": row["scope"], "target": row["target"]}
