"""When runs are due, in daily and interval mode."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import app.scheduler as scheduler
from app import db
from app.config import Settings
from app.scheduler import due_run_at, queue_run

NY = ZoneInfo("America/New_York")


def daily(**overrides):
    return Settings(**{"schedule_time": "16:30", "schedule_timezone": "America/New_York",
                       "schedule_days": ("mon", "tue", "wed", "thu", "fri"), **overrides})


def at(year, month, day, hour, minute, zone=NY):
    return datetime(year, month, day, hour, minute, tzinfo=zone).astimezone(timezone.utc)


def test_daily_run_is_due_after_the_time_on_a_weekday():
    # Tuesday 2026-12-01, New York time (EST, UTC-5)
    assert due_run_at(daily(), at(2026, 12, 1, 16, 29)) is None
    assert due_run_at(daily(), at(2026, 12, 1, 16, 30)) == datetime(2026, 12, 1, 21, 30, tzinfo=timezone.utc)
    assert due_run_at(daily(), at(2026, 12, 1, 23, 59)) == datetime(2026, 12, 1, 21, 30, tzinfo=timezone.utc)


def test_daily_run_follows_daylight_saving_time():
    # Wednesday 2026-07-01 is in EDT (UTC-4), so 16:30 is 20:30 UTC
    assert due_run_at(daily(), at(2026, 7, 1, 17, 0)) == datetime(2026, 7, 1, 20, 30, tzinfo=timezone.utc)


def test_no_daily_run_at_the_weekend():
    assert due_run_at(daily(), at(2026, 12, 5, 18, 0)) is None   # Saturday
    assert due_run_at(daily(schedule_days=("sat",)), at(2026, 12, 5, 18, 0)) is not None


def test_interval_mode_when_no_time_is_set():
    settings = Settings(schedule_time=None, schedule_interval_seconds=900)
    assert due_run_at(settings, datetime(2026, 12, 1, 10, 7, tzinfo=timezone.utc)) == \
           datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def test_existing_run_is_not_queued_again_or_refetched(clean_db, monkeypatch, tickers_file):
    fetched = []
    monkeypatch.setattr(scheduler, "tickers_to_collect", lambda s, p: fetched.append(1) or ["AAPL", "MSFT"])
    settings = daily(tickers_file=tickers_file("AAPL"))
    run_at = datetime(2026, 12, 1, 21, 30, tzinfo=timezone.utc)
    assert queue_run(settings, clean_db, run_at) == 1
    assert queue_run(settings, clean_db, run_at) == 0
    assert len(fetched) == 1  # the ticker list (a download, for NASDAQ) is only fetched once


def test_empty_ticker_list_queues_nothing(clean_db, monkeypatch):
    monkeypatch.setattr(scheduler, "tickers_to_collect", lambda s, p: [])
    run_at = datetime(2026, 12, 1, 21, 30, tzinfo=timezone.utc)
    assert queue_run(daily(), clean_db, run_at) == 0
    assert not db.run_exists(clean_db, run_at)


def test_bad_schedule_time_is_rejected():
    with pytest.raises(ValueError):
        scheduler.parse_schedule_time("4:30pm")
