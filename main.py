"""Entry point for the Daily Weather & News Email Agent."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timedelta
from typing import Optional

from config import AgentConfig, ConfigError, get_timezone, load_config
from orchestrator import run_once, setup_logging

logger = logging.getLogger(__name__)


def compute_next_run_local(send_time: str, timezone_name: str) -> datetime:
    """Compute the next scheduled run datetime in the target timezone."""
    tz = get_timezone(timezone_name)
    now = datetime.now(tz)
    hour, minute = (int(part) for part in send_time.split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def run_scheduler(config: AgentConfig) -> None:
    """Start the daily scheduler loop in the configured timezone."""
    import schedule

    tz = get_timezone(config.timezone)
    use_schedule_tz = True

    try:
        schedule.clear()
        schedule.every().day.at(config.send_time, config.timezone).do(run_once, config=config)
    except TypeError:
        # Fallback for older versions of `schedule` without timezone support
        use_schedule_tz = False

    next_run = compute_next_run_local(config.send_time, config.timezone)
    startup_msg = (
        f"Scheduler started. Next scheduled run: "
        f"{next_run.strftime('%Y-%m-%d %H:%M:%S %Z')} (daily at {config.send_time} {config.timezone})"
    )
    print(startup_msg)
    logger.info(startup_msg)

    last_triggered_date: Optional[str] = None

    try:
        while True:
            if use_schedule_tz:
                schedule.run_pending()
            else:
                now_local = datetime.now(tz)
                today_key = now_local.strftime("%Y-%m-%d")
                if now_local.strftime("%H:%M") == config.send_time and last_triggered_date != today_key:
                    last_triggered_date = today_key
                    run_once(config=config)
            time.sleep(30)
    except KeyboardInterrupt:
        logger.info("Scheduler stopped by user (KeyboardInterrupt).")
        print("\nScheduler stopped.")


def main(argv: Optional[list[str]] = None) -> int:
    """Parse CLI arguments and either run once immediately or start the daily scheduler."""
    parser = argparse.ArgumentParser(
        description="Daily Weather & News Email Agent"
    )
    parser.add_argument(
        "--now",
        action="store_true",
        help="Run one complete briefing cycle immediately and exit.",
    )
    args = parser.parse_args(argv)

    setup_logging()

    try:
        config = load_config()
    except ConfigError as exc:
        logger.error("Startup configuration error: %s", exc)
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    if args.now:
        success = run_once(config=config)
        return 0 if success else 1

    run_scheduler(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
