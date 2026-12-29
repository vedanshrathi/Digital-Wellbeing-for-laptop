"""Offline arithmetic and server-side quiz grading."""
from __future__ import annotations

import ast
import random
from typing import Any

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
