"""
config.py — Configuration, Logging, and App Normalization Helpers
=================================================================
Single source of truth for validated settings, UTF-8 safe rotating logging,
and consistent application identity normalization across all modules.
"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import re
import sys
import tomllib
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.toml"
VERSION_PATH = BASE_DIR / "VERSION"
APP_VERSION = VERSION_PATH.read_text(encoding="utf-8").strip()
if not re.fullmatch(r"\d+\.\d+\.\d+", APP_VERSION):
    raise ValueError(f"Version file must contain MAJOR.MINOR.PATCH: {VERSION_PATH}")
FROZEN = bool(getattr(sys, "frozen", False))

VALID_ENFORCEMENT_MODES = frozenset(
    {"notify", "wait", "block", "gentle_reminder", "snooze", "focus_restriction", "graceful_close"}
)
VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

DEFAULT_ALIASES: dict[str, str] = {
    "code": "Visual Studio Code",
    "msedge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "winword": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpnt": "Microsoft PowerPoint",
    "windowsterminal": "Windows Terminal",
    "pwsh": "PowerShell",
}

DEFAULT_PROTECTED_APPS: tuple[str, ...] = (
    "unknown",
    "system",
    "idle",
    "explorer",
    "finder",
    "python",
    "pythonw",
    "powershell",
    "pwsh",
    "cmd",
    "conhost",
    "windowsterminal",
    "terminal",
    "lockapp",
)

DEFAULT_CATEGORIES: dict[str, str] = {
    "code": "Development",
    "pycharm": "Development",
    "pycharm64": "Development",
    "idea": "Development",
    "idea64": "Development",
    "devenv": "Development",
    "windowsterminal": "Development",
    "powershell": "Development",
    "pwsh": "Development",
    "cmd": "Development",
    "wt": "Development",
    "gitbash": "Development",
    "winword": "Productivity",
    "excel": "Productivity",
    "powerpnt": "Productivity",
    "notion": "Productivity",
    "obsidian": "Productivity",
    "onenote": "Productivity",
    "slack": "Communication",
    "teams": "Communication",
    "ms-teams": "Communication",
    "discord": "Communication",
    "zoom": "Communication",
    "outlook": "Communication",
    "thunderbird": "Communication",
    "chrome": "Browsing",
    "brave": "Browsing",
    "firefox": "Browsing",
    "msedge": "Browsing",
    "edge": "Browsing",
    "safari": "Browsing",
    "opera": "Browsing",
    "spotify": "Entertainment",
    "vlc": "Entertainment",
    "netflix": "Entertainment",
    "mpv": "Entertainment",
    "wmplayer": "Entertainment",
    "steam": "Entertainment",
    "explorer": "Utilities",
    "finder": "Utilities",
    "notepad": "Utilities",
    "taskmgr": "Utilities",
    "settings": "Utilities",
    "systemsettings": "Utilities",
    "calculator": "Utilities",
}


@dataclass(frozen=True)
class AppConfig:
    name: str = "Digital Wellbeing"
    version: str = APP_VERSION


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 5000
    max_content_length_bytes: int = 1048576
    rate_limit_per_minute: int = 240
    require_local_token: bool = True


@dataclass(frozen=True)
class TrackingConfig:
    poll_interval: int = 2
    flush_interval: int = 10
    idle_timeout_minutes: int = 5
    max_poll_delta_seconds: int = 15
    heartbeat_interval: int = 5
    tracker_stale_seconds: int = 20
    excluded_apps: tuple[str, ...] = ("unknown", "system", "idle", "lockapp")
    aliases: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ALIASES))


@dataclass(frozen=True)
class NotificationConfig:
    enabled: bool = True
    warning_threshold: int = 80
    reminder_threshold: int = 95


@dataclass(frozen=True)
class EnforcementConfig:
    default_mode: str = "notify"
    grace_seconds: int = 5
    daily_snooze_limit: int = 3
    snooze_minutes: int = 5
    protected_apps: tuple[str, ...] = DEFAULT_PROTECTED_APPS


@dataclass(frozen=True)
class PrivacyConfig:
    retention_days: int = 90
    use_os_data_dir: bool = False
    db_filename: str = "wellbeing.db"


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    max_bytes: int = 2097152
    backup_count: int = 3


@dataclass(frozen=True)
class QuizConfig:
    enabled: bool = True
    online_enabled: bool = False
    gemini_enabled: bool = False
    question_count: int = 10
    pass_threshold: int = 7
    default_extra_mins: int = 15
    max_extra_mins: int = 60
    grant_ttl_minutes: int = 10
    network_timeout_seconds: int = 4
    retry_cooldown_seconds: int = 0


@dataclass(frozen=True)
class Config:
    app: AppConfig = field(default_factory=AppConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    tracking: TrackingConfig = field(default_factory=TrackingConfig)
    notifications: NotificationConfig = field(default_factory=NotificationConfig)
    enforcement: EnforcementConfig = field(default_factory=EnforcementConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    quiz: QuizConfig = field(default_factory=QuizConfig)


def _as_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"Config '{name}' must be an integer, got {type(value).__name__}")
    if value < minimum or value > maximum:
        raise ValueError(f"Config '{name}' must be between {minimum} and {maximum}, got {value}")
    return value


def _as_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"Config '{name}' must be a boolean, got {type(value).__name__}")
    return value


def _as_str(value: Any, name: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError(f"Config '{name}' must be a string, got {type(value).__name__}")
    stripped = value.strip()
    if not allow_empty and not stripped:
        raise ValueError(f"Config '{name}' must not be empty")
    return stripped


def _as_str_tuple(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(x, str) for x in value):
        raise ValueError(f"Config '{name}' must be a list of strings")
    return tuple(normalize_app_id(x) for x in value if x.strip())


def normalize_app_id(app_name: str) -> str:
    """Canonical lowercase identifier for cross-table and cross-platform matching."""
    if not app_name:
        return "unknown"
    cleaned = " ".join(app_name.strip().split()).lower()
    cleaned = cleaned.removesuffix(".exe")
    return cleaned or "unknown"


def display_app_name(app_name: str, aliases: dict[str, str] | None = None) -> str:
    """Return user-friendly display name while preserving unknown names cleanly."""
    raw = " ".join((app_name or "").strip().split())
    if raw.lower().endswith(".exe"):
        raw = raw[:-4]
    if not raw:
        return "Unknown"
    app_id = normalize_app_id(raw)
    lookup = aliases if aliases is not None else DEFAULT_ALIASES
    if app_id in lookup:
        return lookup[app_id]
    return raw


def suggest_category(app_name: str) -> str:
    """Suggest a sensible default category without labeling browsers unproductive."""
    app_id = normalize_app_id(app_name)
    if app_id in DEFAULT_CATEGORIES:
        return DEFAULT_CATEGORIES[app_id]
    if "code" in app_id or "studio" in app_id or "python" in app_id:
        return "Development"
    if "chrome" in app_id or "firefox" in app_id or "edge" in app_id or "brave" in app_id:
        return "Browsing"
    if "word" in app_id or "excel" in app_id or "office" in app_id or "docs" in app_id:
        return "Productivity"
    if "slack" in app_id or "team" in app_id or "discord" in app_id or "mail" in app_id:
        return "Communication"
    if "music" in app_id or "video" in app_id or "media" in app_id or "game" in app_id:
        return "Entertainment"
    return "Other"


def get_os_data_dir() -> Path:
    """Return the standard per-user application data directory for the current OS."""
    system = platform.system()
    if system == "Windows":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "DigitalWellbeing"
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "DigitalWellbeing"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "digital-wellbeing"


RUNTIME_DIR = Path(os.environ["WELLBEING_RUNTIME_DIR"]).expanduser().resolve() if os.environ.get("WELLBEING_RUNTIME_DIR") else (
    get_os_data_dir() / "runtime" if FROZEN else BASE_DIR / ".wellbeing-runtime"
)


def resolve_db_path(cfg: Config | None = None) -> Path:
    """Resolve SQLite path honoring optional env override and OS data directory setting."""
    env_path = os.environ.get("WELLBEING_DB_PATH")
    if env_path:
        path = Path(env_path).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    active = cfg or load_config()
    filename = Path(active.privacy.db_filename).name
    if FROZEN or active.privacy.use_os_data_dir:
        data_dir = get_os_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        return data_dir / filename
    return BASE_DIR / filename


def parse_config(raw: dict[str, Any]) -> Config:
    """Validate and convert a raw TOML dictionary into a typed Config instance."""
    app_raw = raw.get("app", {})
    srv_raw = raw.get("server", {})
    trk_raw = raw.get("tracking", {})
    ntf_raw = raw.get("notifications", {})
    enf_raw = raw.get("enforcement", {})
    prv_raw = raw.get("privacy", {})
    log_raw = raw.get("logging", {})
    quiz_raw = raw.get("quiz", {})

    configured_version = _as_str(app_raw.get("version", APP_VERSION), "app.version")
    if configured_version != APP_VERSION:
        raise ValueError(
            f"Config 'app.version' ({configured_version}) must match canonical VERSION ({APP_VERSION})"
        )
    app_cfg = AppConfig(
        name=_as_str(app_raw.get("name", "Digital Wellbeing"), "app.name"),
        version=APP_VERSION,
    )

    host = _as_str(srv_raw.get("host", "127.0.0.1"), "server.host")
    if host not in {"127.0.0.1", "localhost", "::1"} and os.environ.get("WELLBEING_ALLOW_REMOTE") != "1":
        raise ValueError(
            f"Config 'server.host' must be loopback (127.0.0.1/localhost/::1), got '{host}'"
        )
    port_raw: Any = srv_raw.get("port", 5000)
    if "WELLBEING_PORT" in os.environ:
        try:
            port_raw = int(os.environ["WELLBEING_PORT"])
        except ValueError as exc:
            raise ValueError("Environment variable WELLBEING_PORT must be an integer") from exc
    server_cfg = ServerConfig(
        host=host,
        port=_as_int(port_raw, "server.port", 1, 65535),
        max_content_length_bytes=_as_int(
            srv_raw.get("max_content_length_bytes", 1048576),
            "server.max_content_length_bytes",
            1024,
            16 * 1024 * 1024,
        ),
        rate_limit_per_minute=_as_int(
            srv_raw.get("rate_limit_per_minute", 240),
            "server.rate_limit_per_minute",
            10,
            10000,
        ),
        require_local_token=_as_bool(
            srv_raw.get("require_local_token", True), "server.require_local_token"
        ),
    )

    aliases_raw = trk_raw.get("aliases", DEFAULT_ALIASES)
    if not isinstance(aliases_raw, dict):
        raise TypeError("Config 'tracking.aliases' must be a table")
    aliases = {
        normalize_app_id(str(k)): _as_str(str(v), f"tracking.aliases.{k}")
        for k, v in aliases_raw.items()
        if str(k).strip()
    }

    tracking_cfg = TrackingConfig(
        poll_interval=_as_int(trk_raw.get("poll_interval", 2), "tracking.poll_interval", 1, 60),
        flush_interval=_as_int(trk_raw.get("flush_interval", 10), "tracking.flush_interval", 2, 300),
        idle_timeout_minutes=_as_int(
            trk_raw.get("idle_timeout_minutes", 5), "tracking.idle_timeout_minutes", 0, 120
        ),
        max_poll_delta_seconds=_as_int(
            trk_raw.get("max_poll_delta_seconds", 15), "tracking.max_poll_delta_seconds", 2, 300
        ),
        heartbeat_interval=_as_int(
            trk_raw.get("heartbeat_interval", 5), "tracking.heartbeat_interval", 1, 60
        ),
        tracker_stale_seconds=_as_int(
            trk_raw.get("tracker_stale_seconds", 20), "tracking.tracker_stale_seconds", 5, 300
        ),
        excluded_apps=_as_str_tuple(
            trk_raw.get("excluded_apps", ["unknown", "system", "idle", "lockapp"]),
            "tracking.excluded_apps",
        ),
        aliases=aliases,
    )

    warn = _as_int(ntf_raw.get("warning_threshold", 80), "notifications.warning_threshold", 1, 99)
    rem = _as_int(ntf_raw.get("reminder_threshold", 95), "notifications.reminder_threshold", 1, 99)
    if warn >= rem:
        raise ValueError(
            f"Config 'notifications.warning_threshold' ({warn}) must be < reminder_threshold ({rem})"
        )
    notif_cfg = NotificationConfig(
        enabled=_as_bool(ntf_raw.get("enabled", True), "notifications.enabled"),
        warning_threshold=warn,
        reminder_threshold=rem,
    )

    default_mode = _as_str(enf_raw.get("default_mode", "notify"), "enforcement.default_mode")
    if default_mode not in VALID_ENFORCEMENT_MODES:
        raise ValueError(
            f"Config 'enforcement.default_mode' must be one of {sorted(VALID_ENFORCEMENT_MODES)}"
        )
    enf_cfg = EnforcementConfig(
        default_mode=default_mode,
        grace_seconds=_as_int(enf_raw.get("grace_seconds", 5), "enforcement.grace_seconds", 0, 120),
        daily_snooze_limit=_as_int(
            enf_raw.get("daily_snooze_limit", 3), "enforcement.daily_snooze_limit", 0, 20
        ),
        snooze_minutes=_as_int(
            enf_raw.get("snooze_minutes", 5), "enforcement.snooze_minutes", 1, 60
        ),
        protected_apps=_as_str_tuple(
            enf_raw.get("protected_apps", list(DEFAULT_PROTECTED_APPS)),
            "enforcement.protected_apps",
        ),
    )

    db_filename = _as_str(prv_raw.get("db_filename", "wellbeing.db"), "privacy.db_filename")
    if Path(db_filename).name != db_filename or not db_filename.endswith(".db"):
        raise ValueError("Config 'privacy.db_filename' must be a simple .db filename")
    privacy_cfg = PrivacyConfig(
        retention_days=_as_int(prv_raw.get("retention_days", 90), "privacy.retention_days", 0, 3650),
        use_os_data_dir=_as_bool(prv_raw.get("use_os_data_dir", False), "privacy.use_os_data_dir"),
        db_filename=db_filename,
    )

    level = _as_str(log_raw.get("level", "INFO"), "logging.level").upper()
    if level not in VALID_LOG_LEVELS:
        raise ValueError(f"Config 'logging.level' must be one of {sorted(VALID_LOG_LEVELS)}")
    logging_cfg = LoggingConfig(
        level=level,
        max_bytes=_as_int(log_raw.get("max_bytes", 2097152), "logging.max_bytes", 65536, 52428800),
        backup_count=_as_int(log_raw.get("backup_count", 3), "logging.backup_count", 1, 20),
    )

    q_count = _as_int(quiz_raw.get("question_count", 10), "quiz.question_count", 1, 20)
    q_pass = _as_int(quiz_raw.get("pass_threshold", min(7, q_count)), "quiz.pass_threshold", 1, q_count)
    q_max_extra = _as_int(quiz_raw.get("max_extra_mins", 60), "quiz.max_extra_mins", 1, 240)
    q_def_extra = _as_int(quiz_raw.get("default_extra_mins", min(15, q_max_extra)), "quiz.default_extra_mins", 1, q_max_extra)
    quiz_cfg = QuizConfig(
        enabled=_as_bool(quiz_raw.get("enabled", True), "quiz.enabled"),
        online_enabled=_as_bool(quiz_raw.get("online_enabled", False), "quiz.online_enabled"),
        gemini_enabled=_as_bool(quiz_raw.get("gemini_enabled", False), "quiz.gemini_enabled"),
        question_count=q_count,
        pass_threshold=q_pass,
        default_extra_mins=q_def_extra,
        max_extra_mins=q_max_extra,
        grant_ttl_minutes=_as_int(quiz_raw.get("grant_ttl_minutes", 10), "quiz.grant_ttl_minutes", 1, 60),
        network_timeout_seconds=_as_int(quiz_raw.get("network_timeout_seconds", 4), "quiz.network_timeout_seconds", 1, 10),
        retry_cooldown_seconds=_as_int(quiz_raw.get("retry_cooldown_seconds", 0), "quiz.retry_cooldown_seconds", 0, 300),
    )

    return Config(
        app=app_cfg,
        server=server_cfg,
        tracking=tracking_cfg,
        notifications=notif_cfg,
        enforcement=enf_cfg,
        privacy=privacy_cfg,
        logging=logging_cfg,
        quiz=quiz_cfg,
    )


def load_config(config_path: Path | None = None) -> Config:
    """Load and validate config.toml; falls back to safe defaults if missing."""
    path = config_path or DEFAULT_CONFIG_PATH
    if not path.exists():
        return Config()
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    return parse_config(raw)


def configure_utf8_stdio() -> None:
    """Prevent UnicodeEncodeError on Windows cp1252 consoles and redirected pipes."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                stream.reconfigure(encoding="utf-8", errors="replace")


def setup_logging(name: str, cfg: Config | None = None, log_file: Path | None = None) -> logging.Logger:
    """Configure UTF-8 safe console + optional rotating file logging."""
    configure_utf8_stdio()
    active = cfg or load_config()
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, active.logging.level, logging.INFO))
    for old_handler in list(logger.handlers):
        with contextlib.suppress(OSError):
            old_handler.close()
    logger.handlers.clear()
    logger.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s  %(levelname)-7s  [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    logger.addHandler(console)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        rot = RotatingFileHandler(
            log_file,
            maxBytes=active.logging.max_bytes,
            backupCount=active.logging.backup_count,
            encoding="utf-8",
        )
        rot.setFormatter(fmt)
        logger.addHandler(rot)

    return logger
