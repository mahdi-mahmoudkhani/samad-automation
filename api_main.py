#!/usr/bin/env python3
"""Entry point for the API-only version.

This module has no browser dependency.  It can be run manually (``python
api_main.py``), by the Docker scheduler, or by an external cron/systemd timer
using ``scheduler_main.py --once``.
"""

import sys

import api_bot
from samad_common import config, notify, schedule
from samad_common.runner import RunResult


def run_once(settings=None) -> RunResult:
    settings = settings or config.load_settings()
    return api_bot.run_booking(settings)


def main() -> int:
    settings = config.load_settings()
    errors = settings.validation_errors()
    if errors:
        notify.error("configuration", "; ".join(errors), settings=settings)
        return 2
    with schedule.run_lock(settings) as acquired:
        if not acquired:
            notify.lock_busy("API (no browser)", settings=settings)
            return 1
        notify.startup("API (no browser)", scheduler=False, settings=settings)
        result = run_once(settings)
        notify.shutdown(
            "API (no browser)",
            "finished successfully" if result.success else "finished with problems",
            settings=settings,
        )
        return 0 if result.success else 2


if __name__ == "__main__":
    sys.exit(main())
