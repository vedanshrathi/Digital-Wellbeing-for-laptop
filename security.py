"""
security.py — Input Validation, Local Auth Token, Rate Limiting & CSV Safety
============================================================================
Centralizes API and export security safeguards for the local desktop backend.
"""

from __future__ import annotations

import csv
import hmac
import io
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import date
from typing import Any
from urllib.parse import urlparse

from config import VALID_ENFORCEMENT_MODES

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_APP_NAME_LEN = 120
MAX_LIMIT_MINS = 1440  # 24 hours
MAX_DAYS = 365
MAX_CATEGORY_LEN = 40
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(ValueError):
    """Raised when client input fails schema/range validation."""


# ── Local Session Token (CSRF / Unauthorized Local Site Protection) ──────────


class LocalTokenManager:
    """Generates and validates a per-process local CSRF/session token."""

    def __init__(self, initial_token: str | None = None):
        self._token = initial_token or secrets.token_urlsafe(32)

    @property
    def token(self) -> str:
        return self._token

    def verify(self, candidate: str | None) -> bool:
        if not candidate or not isinstance(candidate, str):
            return False
        return hmac.compare_digest(self._token, candidate.strip())


# ── Host & Origin Validation ──────────────────────────────────────────────────


def is_allowed_host(host_header: str | None, expected_port: int | None = None) -> bool:
    """Accept only loopback hosts to prevent DNS rebinding attacks."""
    if not host_header:
        return False
    raw = host_header.strip().lower()
    if raw.startswith("["):
        # IPv6 literal, e.g. [::1]:5000
        end = raw.find("]")
        if end == -1:
            return False
        hostname = raw[1:end]
        rest = raw[end + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
        port = int(rest[1:]) if rest.startswith(":") and rest[1:].isdigit() else None
    elif ":" in raw:
        hostname, port_str = raw.rsplit(":", 1)
        if not port_str.isdigit():
            return False
        port = int(port_str)
    else:
        hostname = raw
        port = None

    if hostname not in LOOPBACK_HOSTS:
        return False
    if expected_port is not None and port is not None and port != expected_port:
        return False
    return True


def is_allowed_origin(origin_header: str | None, expected_port: int | None = None) -> bool:
    """Allow requests with no Origin header (non-browser/same-origin) or loopback origins."""
    if not origin_header:
        return True
    try:
        parsed = urlparse(origin_header.strip())
        hostname = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path or parsed.query or parsed.fragment:
        return False
    if hostname not in LOOPBACK_HOSTS:
        return False
    effective_port = port if port is not None else (443 if parsed.scheme == "https" else 80)
    if expected_port is not None and effective_port != expected_port:
        return False
    return True


# ── Sliding-Window Rate Limiter ──────────────────────────────────────────────


class RateLimiter:
    """Thread-safe sliding window rate limiter keyed by client address."""

    def __init__(self, max_requests: int = 240, window_seconds: int = 60):
        self._max = max(1, int(max_requests))
        self._window = max(1, int(window_seconds))
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, client_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self._window
        with self._lock:
            bucket = self._hits[client_key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._max:
                return False
            bucket.append(now)
            return True


# ── Input Validators ──────────────────────────────────────────────────────────


def validate_days(raw: Any, default: int = 7) -> int:
    if raw is None or raw == "":
        return default
    try:
        days = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Query parameter 'days' must be an integer") from exc
    if days < 1 or days > MAX_DAYS:
        raise ValidationError(f"Query parameter 'days' must be between 1 and {MAX_DAYS}")
    return days


def validate_iso_date(raw: Any, field_name: str = "date") -> str:
    if not isinstance(raw, str) or not _ISO_DATE_RE.match(raw.strip()):
        raise ValidationError(f"Field '{field_name}' must use YYYY-MM-DD format")
    cleaned = raw.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"Field '{field_name}' is not a valid calendar date") from exc
    return cleaned


def validate_date_range(start_raw: Any, end_raw: Any) -> tuple[str, str]:
    start = validate_iso_date(start_raw, "start")
    end = validate_iso_date(end_raw, "end")
    if start > end:
        raise ValidationError("Start date must be on or before end date")
    return start, end


def validate_app_name(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValidationError("Field 'app_name' must be a string")
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        raise ValidationError("Field 'app_name' must not be empty")
    if len(cleaned) > MAX_APP_NAME_LEN:
        raise ValidationError(f"Field 'app_name' exceeds {MAX_APP_NAME_LEN} characters")
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValidationError("Field 'app_name' contains invalid control characters")
    return cleaned


def validate_limit_mins(raw: Any) -> int:
    if isinstance(raw, bool) or raw is None:
        raise ValidationError("Field 'limit_mins' must be an integer")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Field 'limit_mins' must be an integer") from exc
    if val < 0 or val > MAX_LIMIT_MINS:
        raise ValidationError(f"Field 'limit_mins' must be between 0 and {MAX_LIMIT_MINS}")
    return val


def validate_enforcement_mode(raw: Any, default: str = "notify") -> str:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str) or raw.strip() not in VALID_ENFORCEMENT_MODES:
        raise ValidationError(
            f"Field 'enforcement_mode' must be one of {sorted(VALID_ENFORCEMENT_MODES)}"
        )
    return raw.strip()


def validate_category(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValidationError("Field 'category' must be a string")
    cleaned = " ".join(raw.strip().split())
    if len(cleaned) > MAX_CATEGORY_LEN:
        raise ValidationError(f"Field 'category' exceeds {MAX_CATEGORY_LEN} characters")
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValidationError("Field 'category' contains invalid control characters")
    return cleaned or None


def validate_limit_item(item: Any, default_mode: str = "notify") -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValidationError("Each limit entry must be a JSON object")
    app_name = validate_app_name(item.get("app_name"))
    limit_mins = validate_limit_mins(item.get("limit_mins"))
    enabled = item.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValidationError("Field 'enabled' must be a boolean")
    mode = validate_enforcement_mode(item.get("enforcement_mode"), default=default_mode)
    category = validate_category(item.get("category"))
    return {
        "app_name": app_name,
        "limit_mins": limit_mins,
        "enabled": enabled,
        "enforcement_mode": mode,
        "category": category,
    }


def validate_int_range(raw: Any, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(raw, bool) or raw is None:
        raise ValidationError(f"Field '{field_name}' must be an integer")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"Field '{field_name}' must be an integer") from exc
    if val < minimum or val > maximum:
        raise ValidationError(f"Field '{field_name}' must be between {minimum} and {maximum}")
    return val


_COUNTRY_RE = re.compile(r"^[A-Za-z][A-Za-z .,'-]{1,59}$")
VALID_QUIZ_DIFFICULTIES = frozenset({"easy", "medium", "hard"})


def validate_quiz_topic(raw: Any, valid_topics: frozenset[str]) -> str:
    if raw is None or raw == "":
        return "world"
    if not isinstance(raw, str):
        raise ValidationError("Field 'topic' must be a string")
    cleaned = raw.strip().lower()
    if cleaned not in valid_topics:
        raise ValidationError(f"Field 'topic' must be one of {sorted(valid_topics)}")
    return cleaned


def validate_country_name(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValidationError("Field 'country' must be a string")
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return None
    if not _COUNTRY_RE.match(cleaned):
        raise ValidationError("Field 'country' must contain letters and basic punctuation only (2–60 chars)")
    return cleaned


def validate_quiz_difficulty(raw: Any, default: str = "medium") -> str:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str) or raw.strip().lower() not in VALID_QUIZ_DIFFICULTIES:
        raise ValidationError(f"Field 'difficulty' must be one of {sorted(VALID_QUIZ_DIFFICULTIES)}")
    return raw.strip().lower()


def validate_quiz_answers(raw: Any, expected_count: int) -> list[int]:
    if not isinstance(raw, list) or len(raw) != expected_count:
        raise ValidationError(f"Field 'answers' must be a list of exactly {expected_count} integers")
    out: list[int] = []
    for idx, val in enumerate(raw):
        if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val > 3:
            raise ValidationError(f"Answer at index {idx} must be an integer between 0 and 3")
        out.append(val)
    return out


# ── Safe CSV Serialization ────────────────────────────────────────────────────


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize spreadsheet formula injection (=, +, -, @, tab, CR)."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def rows_to_safe_csv(headers: list[str], rows: list[list[Any]]) -> str:
    """Serialize tabular data as RFC 4180 CSV with formula-injection protection."""
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow([sanitize_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue()
