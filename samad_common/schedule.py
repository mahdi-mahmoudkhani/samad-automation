"""Tuesday/Wednesday scheduler and cross-process run lock.

The scheduler is a small long-running loop that is friendly to Docker (no cron
daemon required).  ``python scheduler_main.py --once`` is available for cron or
systemd-timer deployments.

Rules:
* Tuesday and Wednesday are the default run days.
* A successful Tuesday run sets a persistent ISO-week flag; Wednesday is then
  skipped for that ISO week.
* A failed Tuesday leaves the week incomplete, so Wednesday retries.
* The weekly flag is reset automatically because the ISO week key changes.
* A file lock prevents concurrent runs and duplicate reservations.
* Every skip/failure/success is reported through the Telegram webhook.
"""

from __future__ import annotations

import os
import signal
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator, Optional

from . import notify, state
from .config import (
    Settings,
    iso_week_key,
    load_settings,
    target_week_start,
    week_label,
)
from .runner import RunResult

try:  # POSIX (macOS/Linux/Docker)
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]


DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class RunLock:
    """A non-blocking exclusive lock shared by every entry point."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._handle = None
        self._exclusive_file = False

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is not None:
            try:
                handle = open(self.path, "a+")
            except OSError:
                return False
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                return False
            self._handle = handle
            return True
        # Fallback for platforms without fcntl: atomic create.
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError:
            return False
        os.close(fd)
        self._exclusive_file = True
        return True

    def release(self) -> None:
        if self._handle is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
        if self._exclusive_file:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            self._exclusive_file = False

    def __enter__(self) -> "RunLock":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


@contextmanager
def run_lock(settings: Settings) -> Iterator[bool]:
    lock = RunLock(settings.lock_file)
    acquired = lock.acquire()
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()


def _today(settings: Settings) -> date:
    return datetime.now(settings.timezone).date()


def _target(settings: Settings, day: Optional[date] = None) -> date:
    return target_week_start(day or _today(settings), settings.target_week_mode)


def _at(settings: Settings, day: date, hour: int, minute: int) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=settings.timezone).replace(
        hour=hour, minute=minute
    )


def next_due(settings: Settings, now: Optional[datetime] = None) -> datetime:
    """Return the next configured run instant (today if it is still ahead)."""
    now = now or datetime.now(settings.timezone)
    for offset in range(0, 8):
        day = now.date() + timedelta(days=offset)
        if day.weekday() not in settings.run_days:
            continue
        due = _at(settings, day, settings.run_time.hour, settings.run_time.minute)
        if due > now:
            return due
        # Today's time has passed.  If this is today and no attempt was made,
        # catch up immediately; otherwise wait for the next configured day.
        if offset == 0:
            key = iso_week_key(day)
            attempts = state.attempts_on(settings, key, day)
            if not state.is_complete(settings, key) and attempts < settings.max_attempts_per_day:
                return now
        continue
    # Seven days from now is always a configured day when run_days is non-empty.
    return now + timedelta(days=7)


def _run_implementation(name: str, settings: Settings) -> RunResult:
    if name == "browser":
        import main as browser_main

        return browser_main.run_once(settings)
    import api_main

    return api_main.run_once(settings)


def run_once(
    implementation: str = "api",
    settings: Optional[Settings] = None,
    force: bool = True,
) -> RunResult:
    """Run one booking cycle with locking, attempt tracking and notifications.

    ``force=False`` still respects the configured weekdays (used by the
    long-running scheduler); ``force=True`` is for manual/cron invocations.
    """
    settings = settings or load_settings()
    now = datetime.now(settings.timezone)
    day = now.date()
    key = iso_week_key(day)
    target = _target(settings, day)

    if not force and day.weekday() not in settings.run_days:
        return RunResult(
            target_week=week_label(target),
            error="not a configured run day",
            skipped=True,
        )

    if state.is_complete(settings, key):
        notify.send_once(
            f"skip-complete-{key}-{day.isoformat()}",
            f"⏭ Run skipped\n🕒 {notify.now_text(settings)}\nISO week: {key}\n"
            f"Target week: {week_label(target)}\nReason: this ISO week is already complete",
            event="run_skipped",
        )
        return RunResult(
            target_week=week_label(target),
            error="weekly flag already set",
            skipped=True,
        )

    if state.attempts_on(settings, key, day) >= settings.max_attempts_per_day:
        notify.send_once(
            f"skip-attempts-{key}-{day.isoformat()}",
            f"⚠️ No more attempts today\n🕒 {notify.now_text(settings)}\nISO week: {key}\n"
            f"Day: {DAY_NAMES[day.weekday()]}\nThe configured attempt limit for today was reached.",
            event="attempts_exhausted",
        )
        return RunResult(
            target_week=week_label(target),
            error="daily attempt limit reached",
            skipped=True,
        )

    with run_lock(settings) as acquired:
        if not acquired:
            notify.lock_busy(implementation, settings=settings)
            return RunResult(
                target_week=week_label(target),
                error="another run holds the lock",
                skipped=True,
            )

        if day.weekday() == 2 and state.last_result(settings, key):
            notify.retry_after_tuesday(week_label(target), settings=settings)
        result = _run_implementation(implementation, settings)
        state.record_attempt(settings, key, day, result.target_week or week_label(target), result.summary)

        if result.success:
            saved = state.mark_complete(
                settings, key, result.target_week or week_label(target), result.summary
            )
            if not saved:
                notify.error(
                    "state persistence",
                    "the weekly completion flag could not be written; "
                    "Wednesday may run again",
                    settings=settings,
                )
            notify.weekly_complete(
                key, result.target_week or week_label(target), settings=settings
            )
        return result


def _install_shutdown_handlers() -> None:
    """Turn Docker SIGTERM into KeyboardInterrupt so state/notification finish."""
    def stop(_signum, _frame):
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            signal.signal(signum, stop)
        except (OSError, ValueError):
            pass


def run_scheduler(implementation: str = "api", once: bool = False) -> int:
    """Long-running loop; ``once`` runs one forced cycle and exits."""
    settings = load_settings()
    errors = settings.validation_errors()
    if errors:
        notify.error("configuration", "; ".join(errors), settings=settings)
        return 2
    _install_shutdown_handlers()
    notify.startup(f"{implementation} scheduler", scheduler=True, settings=settings)
    if once:
        result = run_once(implementation, settings=settings, force=True)
        notify.shutdown(f"{implementation} scheduler", "single cycle finished", settings=settings)
        return 0 if result.success else 1

    try:
        due = next_due(settings, datetime.now(settings.timezone))
        while True:
            now = datetime.now(settings.timezone)
            wait_seconds = max(0.0, (due - now).total_seconds())
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            result = run_once(implementation, settings=settings, force=False)

            # Retry a failed run within the same day until the attempt limit is
            # reached; otherwise wait for the next configured weekday.
            now = datetime.now(settings.timezone)
            key = iso_week_key(now.date())
            attempts = state.attempts_on(settings, key, now.date())
            retry_allowed = (
                not result.success
                and not result.skipped
                and now.date().weekday() in settings.run_days
                and attempts < settings.max_attempts_per_day
                and now.hour < 23
            )
            lock_busy = result.skipped and "lock" in (result.error or "").lower()
            if retry_allowed or lock_busy:
                due = now + timedelta(seconds=max(60, settings.retry_minutes * 60))
            else:
                due = next_due(settings, now + timedelta(seconds=1))
    except KeyboardInterrupt:
        notify.shutdown(f"{implementation} scheduler", "interrupted", settings=settings)
        return 130
    except Exception as exc:  # the scheduler must report and keep running
        notify.error("scheduler loop", exc, settings=settings)
        notify.shutdown(f"{implementation} scheduler", "unexpected error", settings=settings)
        return 1
