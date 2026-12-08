"""Shared, implementation-neutral pieces of the Samad automation.

Both the browser and the API versions use this package for configuration,
Telegram notifications, persistent weekly state, and the Tuesday/Wednesday
scheduler.  Nothing here writes to stdout/stderr or to log files.
"""

__all__ = ["config", "notify", "state", "schedule"]
