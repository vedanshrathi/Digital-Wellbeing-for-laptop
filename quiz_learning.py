"""Local topic preferences and reproducible Thompson sampling."""
from __future__ import annotations

import random

import db

TOPICS = {
    "india": "India", "world": "World", "science": "Science",
    "technology": "Technology", "sports": "Sports", "economy": "Economy",
}


def preferences() -> dict:
    with db.get_connection() as con:
        rows = {r["topic"]: dict(r) for r in con.execute("SELECT * FROM quiz_interests")}
    return {"topics": [{"id": key, "label": label, "selected": bool(rows.get(key, {}).get("selected")),
                        "positive": rows.get(key, {}).get("positive", 0),
                        "negative": rows.get(key, {}).get("negative", 0)}
                       for key, label in TOPICS.items()],
            "consent": bool(db.get_user_setting("affairs_consent", False))}


def configure(consent: bool, topics: list[str]) -> dict:
    if (not isinstance(consent, bool) or not isinstance(topics, list)
            or any(not isinstance(t, str) or t not in TOPICS for t in topics)):
        raise ValueError("Choose valid topics and a consent setting")
    if consent and not topics:
        raise ValueError("Choose at least one topic")
    with db.policy_transaction() as con:
        previous = {r[0] for r in con.execute("SELECT topic FROM quiz_interests WHERE selected=1")}
        con.execute("UPDATE quiz_interests SET selected=0")
        for topic in set(topics):
            con.execute("INSERT INTO quiz_interests(topic,selected,positive) VALUES(?,1,1) "
                        "ON CONFLICT(topic) DO UPDATE SET selected=1,positive=min(1000,positive+?)",
                        (topic, int(topic not in previous)))
        db.set_user_setting("affairs_consent", consent)
    return preferences()


def feedback(topic: str, signal: str) -> None:
    if not isinstance(topic, str) or not isinstance(signal, str) or topic not in TOPICS or signal not in {"like", "less", "skip"}:
        raise ValueError("Invalid topic feedback")
    with db.policy_transaction() as con:
        row = con.execute("SELECT selected FROM quiz_interests WHERE topic=?", (topic,)).fetchone()
        if not row or not row["selected"]:
            return
        column = "positive" if signal == "like" else "negative"
        con.execute(f"UPDATE quiz_interests SET {column}=min({column}+1,1000) WHERE topic=?", (topic,))


def reset(*, delete: bool = False) -> None:
    with db.policy_transaction() as con:
        if delete:
            con.execute("DELETE FROM quiz_interests")
            db.set_user_setting("affairs_consent", False)
        else:
            con.execute("UPDATE quiz_interests SET positive=0, negative=0")


def choose(available: set[str], rng: random.Random | None = None) -> tuple[str | None, str]:
    rng = rng or random.SystemRandom()
    topics = [t for t in preferences()["topics"] if t["selected"] and t["id"] in available]
    if not topics:
        return None, "No selected topic has a fresh question"
    if rng.random() < 0.2:
        return rng.choice(topics)["id"], "Exploring your selected topics"
    winner = max(topics, key=lambda t: rng.betavariate(1 + t["positive"], 1 + t["negative"]))
    return winner["id"], "Based on your selected topics and feedback"
