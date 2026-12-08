"""Environment-driven configuration shared by both implementations.

There is deliberately no logging configuration here.  Credentials and webhook
URLs are read from the environment (or a local .env file for convenience) and
are never written anywhere.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, time, timedelta, timezone
from pathlib import Path
from typing import Optional

try:  # Python 3.9+
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None  # type: ignore[assignment]


PROJECT_ROOT = Path(__file__).resolve().parent.parent
VERSION = "2.0"

DEFAULT_LOCATION = "مکمل رستوران آزاد 1(دهکده خلاقیت ویونا)"
DEFAULT_UNIVERSITY_LABEL = "دانشگاه علم و صنعت ایران"
DEFAULT_UNIVERSITY_SEARCH = "علم و صنعت"
DEFAULT_WEB_BASE = "https://samad.app"
DEFAULT_RESERVE_PATH = "/food/reserve"
DEFAULT_API_BASE = "https://stu.iust.ac.ir"

PLACEHOLDER_USERNAMES = {"", "your_student_number", "YOUR_USERNAME_HERE", "your_student_id"}
PLACEHOLDER_PASSWORDS = {"", "your_password", "YOUR_PASSWORD_HERE"}

_DAY_ALIASES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}

_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def load_env_file(path: Optional[Path] = None) -> None:
    """Load simple KEY=VALUE lines from .env without overriding real env vars."""
    env_path = Path(path) if path else PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _ENV_LINE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_env_file()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_first(*names: str, default: str = "") -> str:
    """Return the first non-empty value among the given variable names."""
    for name in names:
        value = _env(name)
        if value:
            return value
    return default


def _join_url(base: str, path: str) -> str:
    base = (base or "").strip().rstrip("/")
    path = (path or "").strip()
    if not path:
        return base
    if not path.startswith("/"):
        path = "/" + path
    return f"{base}{path}"


def env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name, "1" if default else "0").lower()
    return raw in ("1", "true", "yes", "on", "y")


def env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(_env(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, value)


def env_float(name: str, default: float, minimum: float = 0.0) -> float:
    try:
        value = float(_env(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, value)


def parse_run_time(value: str) -> time:
    """Parse HH:MM or HH:MM:SS into a time; fall back to 08:00."""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", value or "")
    if not match:
        return time(8, 0)
    hour, minute, second = (int(part) if part else 0 for part in match.groups())
    if hour > 23 or minute > 59 or second > 59:
        return time(8, 0)
    return time(hour, minute, second)


def parse_run_days(value: str) -> set[int]:
    """Parse comma-separated weekday names/numbers. Default: Tuesday, Wednesday."""
    days: set[int] = set()
    for part in (value or "").split(","):
        token = part.strip().lower()
        if not token:
            continue
        if token.isdigit() and 0 <= int(token) <= 6:
            days.add(int(token))
        elif token in _DAY_ALIASES:
            days.add(_DAY_ALIASES[token])
    return days or {1, 2}


def resolve_timezone(name: str):
    """Return a tzinfo; Asia/Tehran is a fixed +03:30 fallback."""
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return timezone(timedelta(hours=3, minutes=30), name or "Asia/Tehran")


def week_start_saturday(day: date) -> date:
    """Persian weeks start on Saturday (Python weekday: Saturday == 5)."""
    return day - timedelta(days=(day.weekday() - 5) % 7)


def target_week_start(day: date, mode: str = "upcoming") -> date:
    """Return the Saturday that starts the week to book.

    ``upcoming`` (default) mirrors the old browser workflow, which clicked the
    next-week arrow once.  ``current`` is useful for manual testing.
    """
    current = week_start_saturday(day)
    if (mode or "upcoming").strip().lower() == "current":
        return current
    return current + timedelta(days=7)


def iso_week_key(day: date) -> str:
    """ISO year/week key, safe across year boundaries (e.g. 2026-W53)."""
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def week_label(start: date) -> str:
    end = start + timedelta(days=6)
    return f"{start.isoformat()} .. {end.isoformat()}"


def redact(text: str, settings: "Settings") -> str:
    """Remove credentials and token-looking values from outgoing messages."""
    value = str(text or "")
    for secret in (settings.password, settings.username):
        if secret and len(secret) >= 3:
            value = value.replace(secret, "***")
    value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/\-]+=*", r"\1***", value)
    value = re.sub(r"(?i)(access_token|refresh_token)=([^&\s]+)", r"\1=***", value)
    return value


@dataclass
class Settings:
    username: str
    password: str
    location: str
    pushmore_url: str
    timezone_name: str
    timezone: object
    run_time: time
    run_days: set[int] = field(default_factory=lambda: {1, 2})
    poll_interval: int = 60
    max_wait_minutes: int = 720
    reserve_timeout: int = 30
    reserve_delay: float = 1.0
    max_consecutive_failures: int = 15
    max_attempts_per_day: int = 2
    retry_minutes: int = 30
    dry_run: bool = False
    api_base: str = DEFAULT_API_BASE
    base_url: str = DEFAULT_WEB_BASE
    reserve_path: str = DEFAULT_RESERVE_PATH
    restaurant_id: Optional[int] = None
    university_label: str = DEFAULT_UNIVERSITY_LABEL
    university_search: str = DEFAULT_UNIVERSITY_SEARCH
    reserve_mode: str = "auto"
    target_week_mode: str = "upcoming"
    state_dir: Path = PROJECT_ROOT / "data"
    state_file: Path = PROJECT_ROOT / "data" / "state.json"
    lock_file: Path = PROJECT_ROOT / "data" / "run.lock"
    browser: str = "auto"
    headless: bool = True
    skip_selenium_manager: bool = False
    implementation: str = "api"
    notify_timeout: int = 12

    @property
    def notifications_enabled(self) -> bool:
        return bool(self.pushmore_url)

    @property
    def reserve_url(self) -> str:
        return _join_url(self.base_url, self.reserve_path)

    @property
    def credentials_present(self) -> bool:
        return (
            self.username not in PLACEHOLDER_USERNAMES
            and self.password not in PLACEHOLDER_PASSWORDS
        )

    @property
    def missing_credentials(self) -> list[str]:
        missing = []
        if self.username in PLACEHOLDER_USERNAMES:
            missing.append("SAMAD_USERNAME")
        if self.password in PLACEHOLDER_PASSWORDS:
            missing.append("SAMAD_PASSWORD")
        return missing

    def validation_errors(self) -> list[str]:
        """Return human-readable configuration problems (never includes secrets)."""
        errors = [f"Missing {name}" for name in self.missing_credentials]
        if not self.pushmore_url:
            errors.append("Missing PUSHMORE_WEBHOOK_URL")
        elif not self.pushmore_url.startswith(("https://", "http://")):
            errors.append("PUSHMORE_WEBHOOK_URL must be an http(s) URL")
        if not self.base_url.startswith(("https://", "http://")):
            errors.append("SAMAD_BASE_URL must be an http(s) URL")
        if not self.api_base.startswith(("https://", "http://")):
            errors.append("SAMAD_API_BASE must be an http(s) URL")
        if self.reserve_mode not in ("auto", "new", "legacy"):
            errors.append("SAMAD_RESERVE_MODE must be auto, new, or legacy")
        if self.target_week_mode not in ("upcoming", "current"):
            errors.append("SAMAD_TARGET_WEEK must be upcoming or current")
        if self.implementation not in ("api", "browser"):
            errors.append("SAMAD_IMPLEMENTATION must be api or browser")
        if not self.run_days:
            errors.append("SAMAD_RUN_DAYS must contain at least one weekday")
        return errors


def load_settings() -> Settings:
    """Build a Settings instance from the current environment."""
    timezone_name = _env("SAMAD_TIMEZONE", "Asia/Tehran") or "Asia/Tehran"
    state_dir = Path(_env("SAMAD_STATE_DIR", str(PROJECT_ROOT / "data"))).expanduser()
    state_file = Path(_env("SAMAD_STATE_FILE", str(state_dir / "state.json"))).expanduser()
    lock_file = Path(_env("SAMAD_LOCK_FILE", str(state_dir / "run.lock"))).expanduser()
    restaurant_id_raw = _env("RESTAURANT_ID")
    try:
        restaurant_id = int(restaurant_id_raw) if restaurant_id_raw else None
    except ValueError:
        restaurant_id = None
    return Settings(
        username=_env("SAMAD_USERNAME"),
        password=os.environ.get("SAMAD_PASSWORD", ""),
        location=_env_first(
            "RESTAURANT_NAME", "SAMAD_LOCATION", default=DEFAULT_LOCATION
        ),
        pushmore_url=_env("PUSHMORE_WEBHOOK_URL"),
        restaurant_id=restaurant_id,
        base_url=_env("SAMAD_BASE_URL", DEFAULT_WEB_BASE) or DEFAULT_WEB_BASE,
        reserve_path=_env("SAMAD_RESERVE_PATH", DEFAULT_RESERVE_PATH)
        or DEFAULT_RESERVE_PATH,
        notify_timeout=env_int("PUSHMORE_TIMEOUT", 12, minimum=3),
        timezone_name=timezone_name,
        timezone=resolve_timezone(timezone_name),
        run_time=parse_run_time(_env("SAMAD_RUN_TIME", "08:00")),
        run_days=parse_run_days(_env("SAMAD_RUN_DAYS", "tue,wed")),
        poll_interval=env_int("SAMAD_POLL_INTERVAL", 60, minimum=10),
        max_wait_minutes=env_int("SAMAD_MAX_WAIT_MINUTES", 720, minimum=1),
        reserve_timeout=env_int("SAMAD_RESERVE_TIMEOUT", 30, minimum=5),
        reserve_delay=env_float("SAMAD_RESERVE_DELAY", 1.0, minimum=0.0),
        max_consecutive_failures=env_int("SAMAD_MAX_CONSECUTIVE_FAILURES", 15, minimum=1),
        max_attempts_per_day=env_int("SAMAD_MAX_ATTEMPTS_PER_DAY", 2, minimum=1),
        retry_minutes=env_int("SAMAD_RETRY_MINUTES", 30, minimum=1),
        dry_run=env_bool("SAMAD_DRY_RUN", False),
        api_base=(_env("SAMAD_API_BASE", DEFAULT_API_BASE) or DEFAULT_API_BASE).rstrip("/"),
        university_label=_env("SAMAD_UNIVERSITY_LABEL", DEFAULT_UNIVERSITY_LABEL)
        or DEFAULT_UNIVERSITY_LABEL,
        university_search=_env("SAMAD_UNIVERSITY_SEARCH", DEFAULT_UNIVERSITY_SEARCH)
        or DEFAULT_UNIVERSITY_SEARCH,
        reserve_mode=(_env("SAMAD_RESERVE_MODE", "auto") or "auto").lower(),
        target_week_mode=(_env("SAMAD_TARGET_WEEK", "upcoming") or "upcoming").lower(),
        state_dir=state_dir,
        state_file=state_file,
        lock_file=lock_file,
        browser=(_env("SAMAD_BROWSER", "auto") or "auto").lower(),
        headless=env_bool("HEADLESS", True),
        skip_selenium_manager=env_bool("SAMAD_SKIP_SELENIUM_MANAGER", False),
        implementation=(_env("SAMAD_IMPLEMENTATION", "api") or "api").lower(),
    )
