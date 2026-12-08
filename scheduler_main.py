#!/usr/bin/env python3
"""Tuesday/Wednesday scheduler entry point.

Usage:
    python scheduler_main.py                  # long-running Docker-friendly loop
    python scheduler_main.py --once           # one cycle (cron/systemd timer)
    python scheduler_main.py --implementation browser
    python scheduler_main.py --implementation api --once
"""

import argparse
import sys

from samad_common import schedule


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the Samad booking on the configured weekdays."
    )
    parser.add_argument(
        "--implementation",
        choices=("api", "browser"),
        default=None,
        help="override SAMAD_IMPLEMENTATION (default: api)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="run one forced cycle and exit (useful for cron/systemd timers)",
    )
    args = parser.parse_args(argv)

    from samad_common.config import load_settings

    settings = load_settings()
    implementation = args.implementation or settings.implementation
    if implementation not in ("api", "browser"):
        implementation = "api"
    return schedule.run_scheduler(implementation, once=args.once)


if __name__ == "__main__":
    sys.exit(main())
