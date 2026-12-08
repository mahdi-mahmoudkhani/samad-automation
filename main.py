#!/usr/bin/env python3
"""Entry point for the headless Selenium version.

Run directly (``python main.py``) or let the scheduler import :func:`run_once`.
There is no console output and no log file; the only reporting channel is the
Pushmore Telegram webhook configured in ``PUSHMORE_WEBHOOK_URL``.
"""

import sys

from selenium.common.exceptions import WebDriverException

import bot
from samad_common import config, notify, schedule
from samad_common.runner import RunResult


def run_once(settings=None) -> RunResult:
    """Execute one browser booking cycle and return its result.

    The scheduler calls this function.  It deliberately does not send
    startup/shutdown messages; the scheduler owns the process lifecycle.
    """
    settings = settings or config.load_settings()
    if not settings.credentials_present:
        message = "Missing credentials: " + ", ".join(settings.missing_credentials)
        notify.error("configuration", message, settings=settings)
        return RunResult(error=message, schedule_found=False)

    driver = None
    try:
        driver = bot.initialize_browser()
        result = bot.run_booking(driver, settings)
        if result.counts:
            notify.booking_result(
                target_week=result.target_week,
                counts=result.counts,
                details=result.details,
                dry_run=result.dry_run,
                settings=settings,
            )
        return result
    except KeyboardInterrupt:
        message = "stopped by the user"
        notify.error("browser run", message, settings=settings)
        return RunResult(error=message)
    except bot.BotError as exc:
        notify.error("browser run", exc, settings=settings)
        return RunResult(error=str(exc))
    except WebDriverException as exc:
        notify.error("browser automation", exc, settings=settings)
        return RunResult(error=f"WebDriverException: {exc}")
    except Exception as exc:  # never let an unexpected error disappear silently
        notify.error("browser run", exc, settings=settings)
        return RunResult(error=f"{type(exc).__name__}: {exc}")
    finally:
        if driver is not None:
            try:
                driver.quit()
            except WebDriverException:
                pass


def main() -> int:
    settings = config.load_settings()
    errors = settings.validation_errors()
    if errors:
        notify.error("configuration", "; ".join(errors), settings=settings)
        return 2
    with schedule.run_lock(settings) as acquired:
        if not acquired:
            notify.lock_busy("browser (Selenium, headless)", settings=settings)
            return 1
        notify.startup("browser (Selenium, headless)", scheduler=False, settings=settings)
        result = run_once(settings)
        notify.shutdown(
            "browser (Selenium, headless)",
            "finished successfully" if result.success else "finished with problems",
            settings=settings,
        )
        return 0 if result.success else 2


if __name__ == "__main__":
    sys.exit(main())
