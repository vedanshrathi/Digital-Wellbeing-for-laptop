"""
quiz.py — App Limit Quiz Gate Engine
====================================
Generates 10-question MCQs when an app's daily time limit is reached:
  - Online: Live current affairs on the user's chosen topic/country via
    Google News RSS (zero API keys required, optional LLM upgrade via env var).
  - Offline (or if live news fails): Exact integer BODMAS arithmetic with
    plausible non-BODMAS distractors verified by a safe AST evaluator.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import random
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

log = logging.getLogger("quiz")

MAX_RSS_BYTES = 512 * 1024  # 512 KiB safety cap
USER_AGENT = "DigitalWellbeing/1.0 (+local desktop app)"

TOPICS: list[dict[str, str]] = [
    {"id": "sports", "label": "Sports", "query": "sports championship match tournament"},
    {"id": "finance", "label": "Finance", "query": "finance stock market banking economy"},
    {"id": "politics", "label": "Politics", "query": "politics government election policy"},
    {"id": "film", "label": "Film Industry", "query": "film cinema movie box office hollywood bollywood"},
    {"id": "trade", "label": "Trade", "query": "global trade tariff export import commerce"},
    {"id": "world", "label": "World Affairs", "query": "international world news diplomacy"},
    {"id": "science_tech", "label": "Science & Tech", "query": "science technology AI space discovery"},
    {"id": "country", "label": "Country Affairs", "query": "current affairs national news"},
]
TOPIC_IDS = frozenset(t["id"] for t in TOPICS)
TOPIC_MAP = {t["id"]: t for t in TOPICS}

SUGGESTED_COUNTRIES: list[str] = [
    "India",
    "United States",
    "United Kingdom",
    "Japan",
    "Germany",
    "Australia",
    "Canada",
    "France",
    "Singapore",
    "Brazil",
]

FALLBACK_SOURCES: tuple[str, ...] = (
    "Reuters",
    "Associated Press",
    "BBC News",
    "The Guardian",
    "Financial Times",
    "Bloomberg",
    "CNBC",
    "ESPN",
    "Al Jazeera",
    "The Hindu",
    "Variety",
    "TechCrunch",
)

STOP_WORDS = frozenset(
    {
        "about", "after", "again", "against", "among", "around", "because", "before",
        "being", "between", "could", "during", "first", "found", "great", "having",
        "https", "into", "makes", "might", "more", "most", "other", "over", "report",
        "reports", "says", "said", "should", "since", "state", "still", "their",
        "there", "these", "thing", "think", "those", "three", "through", "today",
        "under", "until", "using", "watch", "where", "which", "while", "with", "within",
        "without", "would", "years", "latest", "breaking", "update", "updates", "live",
        "news", "video", "photos", "review", "analysis", "opinion", "morning", "evening",
        "amid", "from", "that", "this", "will", "have", "been", "were", "what", "when",
    }
)

# ── Connectivity Check ────────────────────────────────────────────────────────


def is_internet_connected(timeout: float = 2.5) -> bool:
    """Quick, non-blocking HTTPS check confirming live internet connectivity."""
    url = "https://news.google.com/rss"
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 500
    except (OSError, urllib.error.URLError, ValueError, TimeoutError):
        # Some proxies reject HEAD; try a tiny ranged GET
        try:
            get_req = urllib.request.Request(
                url,
                method="GET",
                headers={"User-Agent": USER_AGENT, "Range": "bytes=0-128"},
            )
            with urllib.request.urlopen(get_req, timeout=timeout) as resp:
                return 200 <= getattr(resp, "status", 200) < 500
        except (OSError, urllib.error.URLError, ValueError, TimeoutError):
            return False


# ── Safe Arithmetic Evaluator (NO eval()) ─────────────────────────────────────

_ALLOWED_BINOPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Pow: lambda a, b: a ** b,
}


def safe_eval_arith(expr: str) -> int:
    """Safely evaluate an integer arithmetic expression using Python's AST."""
    normalized = (
        expr.replace("×", "*")
        .replace("÷", "//")
        .replace("²", "**2")
        .replace("−", "-")
    )
    tree = ast.parse(normalized, mode="eval")

    def _eval(node: ast.AST) -> int:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            return int(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -_eval(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.FloorDiv) and (right == 0 or left % right != 0):
                raise ValueError("Non-exact division in BODMAS generator")
            if isinstance(node.op, ast.Pow) and (right < 0 or right > 3):
                raise ValueError("Unsupported exponent")
            return int(_ALLOWED_BINOPS[type(node.op)](left, right))
        raise ValueError(f"Unsupported AST node: {type(node).__name__}")

    return _eval(tree)


def _left_to_right_eval(tokens: list[Any]) -> int | None:
    """Simulate the classic non-BODMAS mistake: evaluating strictly left-to-right."""
    if not tokens or len(tokens) % 2 == 0:
        return None
    try:
        acc = int(tokens[0])
        for i in range(1, len(tokens), 2):
            op = tokens[i]
            val = int(tokens[i + 1])
            if op == "+":
                acc += val
            elif op == "-":
                acc -= val
            elif op == "*":
                acc *= val
            elif op == "//":
                if val == 0:
                    return None
                acc = int(acc / val)
        return acc
    except (ValueError, TypeError, OverflowError, ZeroDivisionError):
        return None


def _build_math_options(correct: int, mistakes: list[int | None], rng: random.Random) -> tuple[list[str], int]:
    """Assemble 4 unique plausible integer options around the correct answer."""
    pool: list[int] = []
    for m in mistakes:
        if m is not None and m != correct and m not in pool:
            pool.append(m)
    offsets = [-12, -10, -8, -6, -4, -3, -2, -1, 1, 2, 3, 4, 6, 8, 10, 12]
    rng.shuffle(offsets)
    for off in offsets:
        if len(pool) >= 3:
            break
        cand = correct + off
        if cand != correct and cand not in pool:
            pool.append(cand)
    chosen = pool[:3] + [correct]
    rng.shuffle(chosen)
    return [str(x) for x in chosen], chosen.index(correct)


# ── Offline BODMAS Generator ──────────────────────────────────────────────────


def generate_bodmas_questions(
    count: int = 10,
    difficulty: str = "medium",
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """Generate `count` unique exact-integer BODMAS MCQ questions."""
    gen = rng or random.Random()
    level = difficulty if difficulty in {"easy", "medium", "hard"} else "medium"
    questions: list[dict[str, Any]] = []
    seen_exprs: set[str] = set()
    attempts = 0

    while len(questions) < count and attempts < count * 40:
        attempts += 1
        mistakes: list[int | None] = []

        if level == "easy":
            pat = gen.randint(0, 3)
            if pat == 0:
                a, b, c = gen.randint(3, 18), gen.randint(2, 9), gen.randint(2, 8)
                expr = f"{a} + {b} × {c}"
                mistakes = [_left_to_right_eval([a, "+", b, "*", c]), a + b + c]
                exp = f"Multiply first: {b} × {c} = {b*c}, then {a} + {b*c} = {a + b*c}."
            elif pat == 1:
                a, b, c = gen.randint(15, 40), gen.randint(2, 8), gen.randint(2, 5)
                expr = f"{a} - {b} × {c}"
                mistakes = [_left_to_right_eval([a, "-", b, "*", c]), a - b - c]
                exp = f"Multiply first: {b} × {c} = {b*c}, then {a} - {b*c} = {a - b*c}."
            elif pat == 2:
                div = gen.randint(2, 8)
                q = gen.randint(2, 10)
                a = div * q
                b = gen.randint(2, 12)
                expr = f"{b} + {a} ÷ {div}"
                mistakes = [(b + a) // div, b + q + div]
                exp = f"Divide first: {a} ÷ {div} = {q}, then {b} + {q} = {b + q}."
            else:
                div = gen.randint(2, 6)
                q = gen.randint(2, 9)
                total = div * q
                b = gen.randint(1, total - 1)
                a = total - b
                expr = f"({a} + {b}) ÷ {div}"
                mistakes = [a + b // div if b % div == 0 else total - div, a + q]
                exp = f"Brackets first: {a} + {b} = {total}, then {total} ÷ {div} = {q}."

        elif level == "hard":
            pat = gen.randint(0, 3)
            if pat == 0:
                div = gen.randint(2, 6)
                q = gen.randint(2, 8)
                a = div * q
                base = gen.randint(2, 6)
                mult = gen.randint(2, 5)
                expr = f"({a} ÷ {div}) + {base}² × {mult}"
                mistakes = [q + (base * 2) * mult, (q + base * base) * mult]
                exp = f"Brackets: {q}; Order: {base}² = {base*base}; Multiply: {base*base} × {mult} = {base*base*mult}; Add: {q + base*base*mult}."
            elif pat == 1:
                m = gen.randint(2, 6)
                a = gen.randint(2, 7)
                base = gen.randint(2, 4)
                div = gen.randint(2, 6)
                q = gen.randint(2, 8)
                d = div * q
                expr = f"{m} × ({a} + {base}²) - {d} ÷ {div}"
                inner = a + base * base
                mistakes = [m * inner - q * 2, m * a + base * base - q]
                exp = f"Inside brackets: {a} + {base*base} = {inner}. Multiply: {m*inner}. Divide: {q}. Subtract: {m*inner - q}."
            elif pat == 2:
                div = gen.randint(2, 5)
                q = gen.randint(2, 8)
                a = div * q
                b = gen.randint(2, 5)
                c = gen.randint(2, 5)
                expr = f"{a} ÷ {div} × ({b} + {c}) - {base_s(gen)}"
                tail = int(expr.rsplit("- ", 1)[1])
                mistakes = [q * b + c - tail, q + b + c - tail]
                exp = f"Brackets: {b+c}. Then left-to-right ÷ and ×: {q} × {b+c} = {q*(b+c)}. Subtract {tail}."
            else:
                b1, b2 = gen.randint(2, 5), gen.randint(2, 5)
                c = gen.randint(2, 5)
                div = gen.randint(2, 4)
                q = gen.randint(2, 7)
                d = div * q
                expr = f"({b1} + {b2})² - {d} ÷ {div} + {c}"
                s = b1 + b2
                mistakes = [b1 * b1 + b2 * b2 - q + c, s * 2 - q + c]
                exp = f"Brackets: {s}; Square: {s*s}; Divide: {q}; Then {s*s} - {q} + {c} = {s*s - q + c}."

        else:  # medium
            pat = gen.randint(0, 3)
            if pat == 0:
                a = gen.randint(6, 20)
                b = gen.randint(2, 7)
                c = gen.randint(4, 12)
                d = gen.randint(1, c - 1)
                expr = f"{a} + {b} × ({c} - {d})"
                mistakes = [(a + b) * (c - d), a + b * c - d]
                exp = f"Brackets: {c} - {d} = {c-d}; Multiply: {b} × {c-d} = {b*(c-d)}; Add: {a + b*(c-d)}."
            elif pat == 1:
                div = gen.randint(2, 7)
                q = gen.randint(2, 9)
                b = div * q
                c = gen.randint(2, 6)
                a = gen.randint(q * c + 2, q * c + 35)
                expr = f"{a} - {b} ÷ {div} × {c}"
                mistakes = [a - b // (div * c) if (div * c) and b % (div * c) == 0 else a - q - c, _left_to_right_eval([a, "-", b, "//", div, "*", c])]
                exp = f"Left-to-right ÷ and ×: {b} ÷ {div} = {q}, {q} × {c} = {q*c}, then {a} - {q*c} = {a - q*c}."
            elif pat == 2:
                m = gen.randint(2, 6)
                a = gen.randint(2, 9)
                b = gen.randint(2, 9)
                div = gen.randint(2, 6)
                q = gen.randint(2, 8)
                d = div * q
                expr = f"{m} × ({a} + {b}) - {d} ÷ {div}"
                mistakes = [m * a + b - q, (m * (a + b) - d) // div]
                exp = f"Brackets: {a+b}; Multiply: {m*(a+b)}; Divide: {q}; Subtract: {m*(a+b) - q}."
            else:
                div = gen.randint(2, 6)
                q = gen.randint(2, 9)
                a = div * q
                b = gen.randint(2, 8)
                c = gen.randint(2, 6)
                expr = f"{a} ÷ {div} + {b} × {c}"
                mistakes = [_left_to_right_eval([a, "//", div, "+", b, "*", c]), q + b + c]
                exp = f"Divide & multiply first: {q} + {b*c} = {q + b*c}."

        if expr in seen_exprs:
            continue
        try:
            answer = safe_eval_arith(expr)
        except ValueError:
            continue

        seen_exprs.add(expr)
        options, correct_idx = _build_math_options(answer, mistakes, gen)
        questions.append(
            {
                "question": f"Solve using BODMAS:  {expr} = ?",
                "options": options,
                "correct_index": correct_idx,
                "explanation": exp,
                "kind": "bodmas",
            }
        )

    return questions


def base_s(gen: random.Random) -> int:
    return gen.randint(2, 12)


# ── Online Current Affairs RSS Engine ─────────────────────────────────────────


def _google_news_rss_url(query: str) -> str:
    encoded = urllib.parse.quote_plus(query)
    return f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"


def parse_rss_items(xml_bytes: bytes, max_items: int = 30) -> list[dict[str, str]]:
    """Parse RSS XML bytes into clean {title, source, pub_date} dicts."""
    if not xml_bytes:
        return []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []

    items: list[dict[str, str]] = []
    seen_titles: set[str] = set()
    for elem in root.findall(".//item"):
        raw_title = (elem.findtext("title") or "").strip()
        if not raw_title:
            continue
        source_el = elem.find("source")
        source = (source_el.text or "").strip() if source_el is not None else ""
        # Strip trailing " - Source" suffix added by Google News RSS
        title = raw_title
        if source and title.endswith(f" - {source}"):
            title = title[: -(len(source) + 3)].strip()
        elif " - " in title:
            left, right = title.rsplit(" - ", 1)
            if len(right) <= 36 and len(left) >= 24:
                title = left.strip()
                if not source:
                    source = right.strip()

        norm = title.lower()
        if len(title) < 24 or norm in seen_titles:
            continue
        seen_titles.add(norm)
        items.append(
            {
                "title": title,
                "source": source or "News Desk",
                "pub_date": (elem.findtext("pubDate") or "").strip(),
            }
        )
        if len(items) >= max_items:
            break
    return items


def fetch_rss_items(query: str, timeout: float = 4.0, max_items: int = 30) -> list[dict[str, str]]:
    url = _google_news_rss_url(query)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_RSS_BYTES)
        return parse_rss_items(data, max_items=max_items)
    except (OSError, urllib.error.URLError, ValueError, ET.ParseError) as exc:
        log.debug("RSS fetch failed for query='%s': %s", query, exc)
        return []


def _extract_cloze_word(title: str, rng: random.Random) -> tuple[str, str] | None:
    """Select an informative capitalized word or number inside a headline for cloze MCQs."""
    words = re.findall(r"[A-Za-z][A-Za-z'-]{3,}", title)
    candidates = [w for w in words if w.lower() not in STOP_WORDS]
    if not candidates:
        return None
    # Prefer proper nouns (capitalized not at index 0) or longer informative words
    preferred = [w for w in candidates if w[0].isupper() and not title.startswith(w)]
    choice = rng.choice(preferred or candidates)
    masked = re.sub(rf"\b{re.escape(choice)}\b", "_____", title, count=1)
    if masked == title:
        return None
    return masked, choice


def _optional_llm_questions(
    items: list[dict[str, str]],
    topic_label: str,
    count: int,
    timeout: float,
) -> list[dict[str, Any]] | None:
    """
    Optional hook: call only when the user enabled Gemini and an API key is present.
    """
    api_key = get_llm_api_key()
    if not api_key or not items:
        return None
    headlines = "\n".join(f"- {it['title']} ({it['source']})" for it in items[:18])
    prompt = (
        f"Create exactly {count} factual multiple-choice current affairs questions about {topic_label} "
        "based ONLY on these recent headlines. Return ONLY a JSON array of objects with keys: "
        '"question" (string), "options" (array of 4 unique strings), "correct_index" (int 0-3), "explanation" (short string).\n'
        f"Headlines:\n{headlines}"
    )
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.0-flash:generateContent?key={urllib.parse.quote(api_key)}"
    )
    payload = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=max(timeout, 8.0)) as resp:
            raw = json.loads(resp.read(MAX_RSS_BYTES).decode("utf-8"))
        text = raw["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        if not isinstance(parsed, list) or len(parsed) < count:
            return None
        clean: list[dict[str, Any]] = []
        for q in parsed[:count]:
            opts = q.get("options")
            ci = q.get("correct_index")
            if (
                isinstance(q.get("question"), str)
                and isinstance(opts, list)
                and len(opts) == 4
                and len({str(o) for o in opts}) == 4
                and isinstance(ci, int)
                and 0 <= ci <= 3
            ):
                clean.append(
                    {
                        "question": q["question"].strip(),
                        "options": [str(o).strip() for o in opts],
                        "correct_index": ci,
                        "explanation": str(q.get("explanation") or f"Based on recent {topic_label} news.").strip(),
                        "kind": "current_affairs",
                    }
                )
        return clean if len(clean) == count else None
    except (OSError, urllib.error.URLError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        log.debug("Optional LLM MCQ upgrade failed (falling back to RSS): %s", exc)
        return None


def get_llm_api_key() -> str | None:
    return os.environ.get("WELLBEING_LLM_API_KEY") or os.environ.get("GEMINI_API_KEY")


def has_llm_api_key() -> bool:
    return bool(get_llm_api_key())


def build_questions_from_rss_items(
    topic_items: list[dict[str, str]],
    other_items: list[dict[str, str]],
    topic_label: str,
    count: int = 10,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """Construct up to `count` varied 4-option MCQs from fetched RSS headlines."""
    gen = rng or random.Random()
    if len(topic_items) < 4:
        return []

    pool = list(topic_items)
    gen.shuffle(pool)

    all_sources = list({it["source"] for it in topic_items + other_items if it.get("source")})
    for s in FALLBACK_SOURCES:
        if s not in all_sources:
            all_sources.append(s)

    all_words: list[str] = []
    for it in topic_items:
        for w in re.findall(r"[A-Za-z][A-Za-z'-]{3,}", it["title"]):
            if w.lower() not in STOP_WORDS and w not in all_words:
                all_words.append(w)

    other_titles = [it["title"] for it in other_items if it["title"] not in {t["title"] for t in topic_items}]

    questions: list[dict[str, Any]] = []
    for idx, item in enumerate(pool):
        if len(questions) >= count:
            break
        fmt = idx % 3

        # Format 0: Headline fill-in-the-blank (cloze)
        if fmt == 0 and len(all_words) >= 8:
            cloze = _extract_cloze_word(item["title"], gen)
            if cloze:
                masked, answer_word = cloze
                distractors = [w for w in all_words if w.lower() != answer_word.lower()]
                gen.shuffle(distractors)
                if len(distractors) >= 3:
                    opts = distractors[:3] + [answer_word]
                    gen.shuffle(opts)
                    questions.append(
                        {
                            "question": f"Complete this recent {topic_label} headline:\n\"{masked}\"",
                            "options": opts,
                            "correct_index": opts.index(answer_word),
                            "explanation": f"Full headline ({item['source']}): {item['title']}",
                            "source_hint": topic_label,
                            "kind": "current_affairs",
                        }
                    )
                    continue

        # Format 1: Topic matching (1 real topic headline vs 3 from unrelated topic)
        if fmt == 1 and len(other_titles) >= 3:
            distractors = gen.sample(other_titles, 3)
            opts = distractors + [item["title"]]
            gen.shuffle(opts)
            questions.append(
                {
                    "question": f"Which of the following is a recent {topic_label} headline?",
                    "options": opts,
                    "correct_index": opts.index(item["title"]),
                    "explanation": f"Reported by {item['source']}: {item['title']}",
                    "source_hint": topic_label,
                    "kind": "current_affairs",
                }
            )
            continue

        # Format 2 (or fallback): Source attribution
        other_src = [s for s in all_sources if s.lower() != item["source"].lower()]
        gen.shuffle(other_src)
        if len(other_src) >= 3:
            opts = other_src[:3] + [item["source"]]
            gen.shuffle(opts)
            questions.append(
                {
                    "question": f"Which outlet published this recent {topic_label} report?\n\"{item['title']}\"",
                    "options": opts,
                    "correct_index": opts.index(item["source"]),
                    "explanation": f"Published by {item['source']}.",
                    "source_hint": topic_label,
                    "kind": "current_affairs",
                }
            )

    return questions


def generate_current_affairs_questions(
    topic: str,
    country: str | None = None,
    count: int = 10,
    timeout: float = 4.0,
    gemini_enabled: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """
    Fetch live headlines for the selected topic/country and produce `count` MCQs.
    Returns (questions, label).
    """
    topic_key = topic if topic in TOPIC_IDS else "world"
    if topic_key == "country" and country:
        query = f"{country.strip()} latest national news current affairs"
        label = f"{country.strip()} Current Affairs"
        other_query = "astronomy space telescope discovery"
    else:
        info = TOPIC_MAP[topic_key]
        query = info["query"]
        label = info["label"]
        other_query = "space telescope galaxy" if topic_key != "science_tech" else "cricket tennis championship"

    topic_items = fetch_rss_items(query, timeout=timeout, max_items=30)
    if not topic_items:
        return [], label

    # Optional LLM upgrade if user configured an API key
    llm_qs = (
        _optional_llm_questions(topic_items, label, count=count, timeout=timeout)
        if gemini_enabled
        else None
    )
    if llm_qs:
        return llm_qs, label

    other_items = fetch_rss_items(other_query, timeout=timeout, max_items=15)
    questions = build_questions_from_rss_items(topic_items, other_items, topic_label=label, count=count)
    return questions, label


def generate_quiz(
    *,
    topic: str = "world",
    country: str | None = None,
    difficulty: str = "medium",
    count: int = 10,
    timeout: float = 4.0,
    online_enabled: bool = False,
    gemini_enabled: bool = False,
) -> dict[str, Any]:
    """
    Top-level quiz generator. Network access is impossible unless online_enabled is true.
    Gemini is used only when gemini_enabled is true and an API key is present.
    """
    online = bool(online_enabled) and is_internet_connected(timeout=min(2.5, timeout))
    fallback_reason: str | None = (
        "Online questions were unavailable, so this quiz stayed offline."
        if online_enabled and not online else None
    )

    if online:
        questions, label = generate_current_affairs_questions(
            topic=topic,
            country=country,
            count=count,
            timeout=timeout,
            gemini_enabled=gemini_enabled,
        )
        if len(questions) >= count:
            return {
                "mode": "online_current_affairs",
                "topic": f"country:{country.strip()}" if (topic == "country" and country) else topic,
                "topic_label": label,
                "difficulty": difficulty,
                "online": True,
                "fallback_reason": None,
                "questions": questions[:count],
            }
        fallback_reason = "Live current-affairs feed returned too few headlines; switched to offline BODMAS math."

    math_qs = generate_bodmas_questions(count=count, difficulty=difficulty)
    return {
        "mode": "offline_bodmas",
        "topic": "bodmas",
        "topic_label": f"BODMAS Math ({difficulty.title()})",
        "difficulty": difficulty,
        "online": online,
        "fallback_reason": fallback_reason,
        "questions": math_qs,
    }


def grade_attempt(
    questions: list[dict[str, Any]],
    submitted_answers: list[int],
    pass_threshold: int,
) -> dict[str, Any]:
    """Grade user MCQ answers strictly server-side and build review feedback."""
    total = len(questions)
    if len(submitted_answers) != total:
        raise ValueError(f"Expected exactly {total} answers, got {len(submitted_answers)}")

    score = 0
    review: list[dict[str, Any]] = []
    for i, (q, ans) in enumerate(zip(questions, submitted_answers, strict=True)):
        correct_idx = int(q["correct_index"])
        is_correct = int(ans) == correct_idx
        if is_correct:
            score += 1
        review.append(
            {
                "index": i,
                "question": q["question"],
                "options": q["options"],
                "selected": int(ans),
                "correct_index": correct_idx,
                "is_correct": is_correct,
                "explanation": q.get("explanation", ""),
            }
        )

    return {
        "score": score,
        "total_questions": total,
        "pass_threshold": int(pass_threshold),
        "passed": score >= int(pass_threshold),
        "review": review,
    }
