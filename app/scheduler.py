"""Scheduler: queue collection runs for all tickers.

Two modes, chosen in .env:
- Daily: with SCHEDULE_TIME (e.g. 16:30), once a day at that time in
  SCHEDULE_TIMEZONE, on SCHEDULE_DAYS (default Monday to Friday). If the
  scheduler starts after that time, it queues the day's run right away.
- Interval: otherwise every SCHEDULE_INTERVAL_SECONDS, aligned to the clock
  (10:00, 10:15, ...).

Each run has a fixed time (its run_at), so running two schedulers, or
restarting one, never queues the same run twice.

    python -m app.scheduler          # run forever
    python -m app.scheduler --once   # queue the run that's due, if any, and exit (for cron)
    python -m app.scheduler --now    # queue a run immediately, whatever the schedule
"""
import argparse
import logging
import signal
import threading
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app import db
from app.config import Settings
from app.runtime import open_database, setup_logging
from app.tickers import tickers_to_collect

log = logging.getLogger("scheduler")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAILY_CHECK_SECONDS = 60


def parse_schedule_time(value: str) -> time:
    hours, minutes = value.strip().split(":")
    return time(int(hours), int(minutes))


def current_run_at(now: datetime, interval_seconds: int) -> datetime:
    """Round down to the start of the current interval."""
    seconds = int(now.timestamp()) // interval_seconds * interval_seconds
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def due_run_at(settings: Settings, now: datetime) -> datetime | None:
    """The run that should exist by now, or None if none is due (e.g. on a weekend)."""
    if not settings.schedule_time:
        return current_run_at(now, settings.schedule_interval_seconds)
    zone = ZoneInfo(settings.schedule_timezone)
    local = now.astimezone(zone)
    at = parse_schedule_time(settings.schedule_time)
    if DAYS[local.weekday()] not in settings.schedule_days or local.time() < at:
        return None
    return datetime.combine(local.date(), at, tzinfo=zone).astimezone(timezone.utc)


def queue_run(settings: Settings, pool, run_at: datetime) -> int:
    """Queue a run unless it exists. The ticker list is only fetched for a new run."""
    if db.run_exists(pool, run_at):
        return 0
    tickers = tickers_to_collect(settings, pool)
    if not tickers:
        log.warning("No tickers to collect (TICKER_SOURCES=%s); skipping run %s",
                    ",".join(settings.ticker_sources), run_at.isoformat())
        return 0
    jobs = db.create_run(pool, run_at, tickers, settings.batch_size)
    if jobs:
        log.info("Queued run %s: %d tickers in %d jobs", run_at.isoformat(), len(tickers), jobs)
    return jobs


def schedule(settings: Settings, pool, now: datetime) -> int:
    run_at = due_run_at(settings, now)
    jobs = queue_run(settings, pool, run_at) if run_at else 0
    db.sweep(pool, settings.job_timeout_seconds, settings.max_attempts)
    return jobs


def seconds_until_next_check(settings: Settings, now: datetime) -> float:
    if settings.schedule_time:
        return DAILY_CHECK_SECONDS
    return settings.schedule_interval_seconds - now.timestamp() % settings.schedule_interval_seconds + 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="queue the run that's due, if any, and exit")
    mode.add_argument("--now", action="store_true", help="queue a run immediately and exit")
    args = parser.parse_args()

    setup_logging()
    settings = Settings()
    if settings.schedule_time:
        parse_schedule_time(settings.schedule_time)  # fail fast on a typo
        ZoneInfo(settings.schedule_timezone)
        log.info("Daily runs at %s %s on %s", settings.schedule_time, settings.schedule_timezone,
                 ", ".join(settings.schedule_days))
    pool = open_database(settings)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        if args.now:
            queue_run(settings, pool, datetime.now(timezone.utc).replace(second=0, microsecond=0))
            return
        while True:
            try:
                schedule(settings, pool, datetime.now(timezone.utc))
            except Exception:
                log.error("Scheduling failed", exc_info=True)
            if args.once or stop.wait(seconds_until_next_check(settings, datetime.now(timezone.utc))):
                break
    finally:
        pool.close()


if __name__ == "__main__":
    main()
