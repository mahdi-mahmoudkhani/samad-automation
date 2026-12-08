"""Persistent weekly state for the Tuesday/Wednesday scheduler.

The state is a small JSON document so it survives container restarts when the
``data`` directory is mounted as a volume.  Writes are atomic and the file is
created with restrictive permissions because it contains booking history.

No logging, no console output: callers report problems through the notification
module and by return values.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

from .config import Settings, iso_week_key

STATE_VERSION = 1
KEEP_WEEKS = 16


def _now(settings: Settings) -> str:
    return datetime.now(settings.timezone).strftime("%Y-%m-%d %H:%M:%S %Z")


def _empty() -> dict[str, Any]:
    return {"version": STATE_VERSION, "weeks": {}}


def load(settings: Settings) -> dict[str, Any]:
    path = Path(settings.state_file)
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return _empty()
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    data.setdefault("version", STATE_VERSION)
    if not isinstance(data.get("weeks"), dict):
        data["weeks"] = {}
    return data


def save(settings: Settings, data: dict[str, Any]) -> bool:
    """Atomically replace the state file; never raise into the booking flow."""
    path = Path(settings.state_file)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".state-", suffix=".json", dir=str(path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, path)
            return True
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            return False
    except OSError:
        return False


def _week(data: dict[str, Any], key: str) -> dict[str, Any]:
    weeks = data.setdefault("weeks", {})
    week = weeks.get(key)
    if not isinstance(week, dict):
        week = {}
        weeks[key] = week
    week.setdefault("complete", False)
    week.setdefault("completed_at", None)
    week.setdefault("target_week", "")
    week.setdefault("last_result", "")
    week.setdefault("attempts", {})
    if not isinstance(week["attempts"], dict):
        week["attempts"] = {}
    return week


def _prune(data: dict[str, Any], keep: int = KEEP_WEEKS) -> None:
    weeks = data.get("weeks")
    if not isinstance(weeks, dict) or len(weeks) <= keep:
        return
    for key in sorted(weeks)[:-keep]:
        weeks.pop(key, None)


def is_complete(settings: Settings, key: Optional[str] = None) -> bool:
    data = load(settings)
    key = key or iso_week_key(datetime.now(settings.timezone).date())
    return bool(_week(data, key).get("complete"))


def mark_complete(settings: Settings, key: str, target_week: str, result: str = "success") -> bool:
    data = load(settings)
    week = _week(data, key)
    week["complete"] = True
    week["completed_at"] = _now(settings)
    week["target_week"] = target_week
    week["last_result"] = result
    _prune(data)
    return save(settings, data)


def record_attempt(
    settings: Settings,
    key: str,
    day: date,
    target_week: str,
    result: str,
) -> int:
    """Record one attempt for ``day`` and return the new attempt count."""
    data = load(settings)
    week = _week(data, key)
    attempts = week["attempts"]
    attempts[day.isoformat()] = int(attempts.get(day.isoformat(), 0)) + 1
    week["target_week"] = target_week
    week["last_result"] = result
    _prune(data)
    save(settings, data)
    return attempts[day.isoformat()]


def attempts_on(settings: Settings, key: str, day: date) -> int:
    data = load(settings)
    week = _week(data, key)
    try:
        return int(week["attempts"].get(day.isoformat(), 0))
    except (TypeError, ValueError):
        return 0


def last_result(settings: Settings, key: str) -> str:
    data = load(settings)
    return str(_week(data, key).get("last_result") or "")
