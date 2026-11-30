"""Scheduler: every SCHEDULE_INTERVAL_SECONDS, queue a collection run for all tickers.

Runs are aligned to the interval (e.g. 10:00, 10:15, ...), so running two
schedulers, or restarting one, never queues the same run twice.

    python -m app.scheduler          # run forever
    python -m app.scheduler --once   # queue the current run and exit (for cron)
"""
import argparse
import logging
import signal
import threading
from datetime import datetime, timezone

from app import db
from app.config import Settings
from app.quotes import load_tickers
from app.runtime import open_database, setup_logging

log = logging.getLogger("scheduler")


def current_run_at(now: datetime, interval_seconds: int) -> datetime:
    """Round down to the start of the current interval."""
    seconds = int(now.timestamp()) // interval_seconds * interval_seconds
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def schedule(settings: Settings, pool, now: datetime) -> int:
    run_at = current_run_at(now, settings.schedule_interval_seconds)
    tickers = load_tickers(settings.tickers_file)
    jobs = db.create_run(pool, run_at, tickers, settings.batch_size)
    if jobs:
        log.info("Queued run %s: %d tickers in %d jobs", run_at.isoformat(), len(tickers), jobs)
    db.sweep(pool, settings.job_timeout_seconds, settings.max_attempts)
    return jobs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="queue the current run and exit")
    args = parser.parse_args()

    setup_logging()
    settings = Settings()
    pool = open_database(settings)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    try:
        while True:
            try:
                schedule(settings, pool, datetime.now(timezone.utc))
            except Exception:
                log.error("Scheduling failed", exc_info=True)
            if args.once:
                break
            # Wake at the start of the next interval.
            now = datetime.now(timezone.utc).timestamp()
            if stop.wait(settings.schedule_interval_seconds - now % settings.schedule_interval_seconds + 1):
                break
    finally:
        pool.close()


if __name__ == "__main__":
    main()
