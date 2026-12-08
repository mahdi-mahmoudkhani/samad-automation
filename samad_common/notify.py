"""Telegram notifications through a single Pushmore webhook.

This module is the only outbound communication channel.  It never writes to
stdout/stderr, never creates log files, and never raises into the booking flow.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Iterable, Optional

from .config import Settings, load_settings, redact

_SENT_KEYS: set[str] = set()
_MAX_MESSAGE = 3800


def _now(settings: Settings) -> str:
    return datetime.now(settings.timezone).strftime("%Y-%m-%d %H:%M:%S %Z")


def now_text(settings: Optional[Settings] = None) -> str:
    """Public timestamp helper for scheduler messages."""
    return _now(settings or load_settings())


def _clip(text: str) -> str:
    if len(text) <= _MAX_MESSAGE:
        return text
    return text[: _MAX_MESSAGE - 20].rstrip() + "\n… (truncated)"


def _post_text(url: str, text: str, timeout: int = 12) -> bool:
    """Pushmore's primary interface: the request body is the message itself."""
    request = urllib.request.Request(
        url,
        data=text.encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "text/plain; charset=utf-8",
            "Accept": "text/plain, */*",
            "User-Agent": "SamadAutomation/2.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return 200 <= response.status < 300


def _post_json(url: str, payload: dict, timeout: int = 12) -> bool:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "SamadAutomation/2.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return 200 <= response.status < 300


def _post_form(url: str, text: str, timeout: int = 12) -> bool:
    data = urllib.parse.urlencode({"message": text, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            "User-Agent": "SamadAutomation/2.0",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return 200 <= response.status < 300


def send(text: str, event: Optional[str] = None) -> bool:
    """Deliver one message; failures are swallowed and reported only by return value.

    Pushmore accepts a raw POST body.  Some deployments wrap the same webhook
    behind a form parser, so a form body and a JSON body are tried as fallbacks.
    A successful delivery is never repeated.
    """
    settings = load_settings()
    if not settings.pushmore_url:
        return False
    message = redact(_clip(text), settings)
    payload = {"text": message, "message": message}
    if event:
        payload["event"] = event
    parse_mode = os.environ.get("PUSHMORE_PARSE_MODE", "").strip()
    if parse_mode:
        payload["parse_mode"] = parse_mode

    timeout = max(3, int(settings.notify_timeout))
    attempts = (
        lambda: _post_text(settings.pushmore_url, message, timeout),
        lambda: _post_form(settings.pushmore_url, message, timeout),
        lambda: _post_json(settings.pushmore_url, payload, timeout),
    )
    for attempt, send_once in enumerate(attempts):
        try:
            if send_once():
                return True
        except Exception:
            pass
        if attempt < len(attempts) - 1:
            time.sleep(0.5)
    return False


def send_once(key: str, text: str, event: Optional[str] = None) -> bool:
    """Send an event at most once per process after a successful delivery."""
    if key in _SENT_KEYS:
        return False
    if send(text, event=event):
        _SENT_KEYS.add(key)
        return True
    return False


def _message(title: str, lines: Iterable[str]) -> str:
    body = "\n".join(str(line) for line in lines if line is not None)
    return f"{title}\n{body}".strip()


def startup(mode: str, scheduler: bool, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    lines = [
        f"🕒 {_now(settings)}",
        f"Mode: {mode}",
        f"Dry run: {'yes' if settings.dry_run else 'no'}",
    ]
    if scheduler:
        days = ", ".join(_day_name(d) for d in sorted(settings.run_days))
        lines.append(f"Scheduler: {days} at {settings.run_time.strftime('%H:%M')} {settings.timezone_name}")
    return send(_message("🚀 Samad automation started", lines), event="startup")


def shutdown(mode: str, reason: str = "stopped", settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "🛑 Samad automation stopped",
            [f"🕒 {_now(settings)}", f"Mode: {mode}", f"Reason: {reason}"],
        ),
        event="shutdown",
    )


def error(context: str, exc: BaseException | str, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    detail = f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc)
    return send(
        _message(
            "❌ Samad automation error",
            [f"🕒 {_now(settings)}", f"Context: {context}", f"Details: {detail}"],
        ),
        event="error",
    )


def lock_busy(mode: str, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "🔒 Run skipped: already running",
            [f"🕒 {_now(settings)}", f"Mode: {mode}", "Another process holds the run lock."],
        ),
        event="lock_busy",
    )


def schedule_waiting(target_week: str, check_number: int, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "⏳ Waiting for the schedule",
            [
                f"🕒 {_now(settings)}",
                f"Target week: {target_week}",
                f"Check: #{check_number}",
                f"Poll interval: {settings.poll_interval}s",
            ],
        ),
        event="schedule_waiting",
    )


def schedule_available(
    target_week: str,
    meal_count: int,
    settings: Optional[Settings] = None,
    details: Optional[Iterable[str]] = None,
) -> bool:
    settings = settings or load_settings()
    lines = [
        f"🕒 {_now(settings)}",
        f"Target week: {target_week}",
        f"Lunch/dinner programs found: {meal_count}",
    ]
    items = [str(item) for item in (details or []) if item]
    if items:
        lines.append("Available:")
        lines.extend(f"• {item}" for item in items[:20])
        if len(items) > 20:
            lines.append(f"… and {len(items) - 20} more")
    lines.append("Starting the booking workflow.")
    return send(_message("📅 Schedule is published", lines), event="schedule_available")


def booking_started(target_week: str, dry_run: bool, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "🍽 Booking started",
            [
                f"🕒 {_now(settings)}",
                f"Target week: {target_week}",
                f"Dry run: {'yes' if dry_run else 'no'}",
            ],
        ),
        event="booking_started",
    )


def retry_after_tuesday(target_week: str, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "🔁 Wednesday retry",
            [
                f"🕒 {_now(settings)}",
                f"Target week: {target_week}",
                "Tuesday's booking was not confirmed; retrying now.",
            ],
        ),
        event="wednesday_retry",
    )


def run_skipped(reason: str, iso_week: str, target_week: str, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "⏭ Run skipped",
            [
                f"🕒 {_now(settings)}",
                f"ISO week: {iso_week}",
                f"Target week: {target_week}",
                f"Reason: {reason}",
            ],
        ),
        event="run_skipped",
    )


def attempts_exhausted(iso_week: str, day_label: str, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "⚠️ No more attempts today",
            [
                f"🕒 {_now(settings)}",
                f"ISO week: {iso_week}",
                f"Day: {day_label}",
                "The configured attempt limit for today was reached.",
            ],
        ),
        event="attempts_exhausted",
    )


def weekly_complete(iso_week: str, target_week: str, settings: Optional[Settings] = None) -> bool:
    settings = settings or load_settings()
    return send(
        _message(
            "🏁 Weekly booking complete",
            [
                f"🕒 {_now(settings)}",
                f"ISO week: {iso_week}",
                f"Target week: {target_week}",
                "Wednesday will be skipped for this ISO week.",
            ],
        ),
        event="weekly_complete",
    )


def booking_result(
    target_week: str,
    counts: dict[str, int],
    details: Iterable[str],
    dry_run: bool,
    settings: Optional[Settings] = None,
) -> bool:
    settings = settings or load_settings()
    confirmed = counts.get("SUCCESS", 0)
    already = counts.get("ALREADY_RESERVED", 0)
    failed = counts.get("FAILED", 0)
    uncertain = counts.get("UNCERTAIN", 0)
    unavailable = counts.get("UNAVAILABLE", 0)
    planned = counts.get("PLANNED", 0)

    if failed or uncertain:
        title = "⚠️ Booking finished with problems"
    elif dry_run:
        title = "🧪 Dry run finished"
    elif confirmed or already:
        title = "✅ Booking finished"
    else:
        title = "⚠️ Booking finished without confirmed reservations"

    lines = [
        f"🕒 {_now(settings)}",
        f"Target week: {target_week}",
        f"Dry run: {'yes' if dry_run else 'no'}",
        f"Confirmed: {confirmed}",
        f"Already reserved: {already}",
        f"Unavailable: {unavailable}",
        f"Failed: {failed}",
        f"Uncertain: {uncertain}",
    ]
    if planned:
        lines.append(f"Planned (dry run): {planned}")
    detail_list = [line for line in details if line]
    if detail_list:
        lines.append("")
        lines.append("Details:")
        lines.extend(f"• {line}" for line in detail_list[:40])
        if len(detail_list) > 40:
            lines.append(f"… and {len(detail_list) - 40} more")
    return send(_message(title, lines), event="booking_result")


def _day_name(index: int) -> str:
    return ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[index % 7]
