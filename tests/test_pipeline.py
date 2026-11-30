"""Scheduler, job queue, rate limiter, sheet pool and workers, against a real PostgreSQL."""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from googleapiclient.errors import HttpError
from unittest import mock

from app import db
from app.config import Settings
from app.scheduler import schedule
from app.worker import Worker
from tests.fakes import FakeSheets

NOW = datetime(2026, 11, 27, 15, 7, tzinfo=timezone.utc)
RUN_AT = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)


def settings(tickers_path, **overrides):
    return Settings(tickers_file=tickers_path, batch_size=3, schedule_interval_seconds=900,
                    job_timeout_seconds=60, max_attempts=2, **overrides)


def rows(pool, query, *params):
    with pool.connection() as conn:
        return conn.execute(query, params).fetchall()


def test_migrations_can_run_concurrently(pool):
    errors = []

    def migrate():
        try:
            db.migrate(pool)
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=migrate) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors


def test_scheduler_queues_each_interval_once(clean_db, tickers_file):
    s = settings(tickers_file("AAPL", "MSFT", "NASDAQ:GOOG", "BRK.B", "TSLA"))
    assert schedule(s, clean_db, NOW) == 2                         # 5 tickers, batches of 3
    assert schedule(s, clean_db, NOW + timedelta(minutes=5)) == 0   # same interval: nothing new
    assert rows(clean_db, "SELECT run_at FROM runs") == [{"run_at": RUN_AT}]
    assert schedule(s, clean_db, NOW + timedelta(minutes=15)) == 2  # next interval


def test_worker_collects_and_stores_a_run(clean_db, tickers_file):
    s = settings(tickers_file("AAPL", "MSFT", "BAD1", "TSLA"))
    schedule(s, clean_db, NOW)
    sheets = FakeSheets(loading_reads=1)
    worker = Worker(s, clean_db, sheets)
    while worker.run_once():
        pass

    assert rows(clean_db, "SELECT status, count(*) AS n FROM jobs GROUP BY 1") == [{"status": "done", "n": 2}]
    saved = rows(clean_db, "SELECT ticker, collected_at, volume, beta FROM quotes ORDER BY ticker")
    assert [r["ticker"] for r in saved] == ["AAPL", "MSFT", "TSLA"]  # BAD1 had no data
    assert all(r["collected_at"] == RUN_AT and r["beta"] is None for r in saved)
    assert len(sheets.sheets) == 1  # one spreadsheet reused for both jobs


def test_parallel_workers_process_every_job_exactly_once(clean_db, tickers_file):
    s = settings(tickers_file(*[f"T{i:03d}" for i in range(40)]))
    schedule(s, clean_db, NOW)
    sheets = FakeSheets(before_call=lambda: db.acquire_call(clean_db, 10_000), loading_reads=0)
    claimed, original_claim = [], db.claim_job

    def spy(*args, **kwargs):
        job = original_claim(*args, **kwargs)
        if job:
            claimed.append(job["id"])
        return job

    workers = [Worker(settings(s.tickers_file, worker_id=f"w{i}"), clean_db, sheets) for i in range(4)]
    with mock.patch("app.db.claim_job", spy):
        threads = [threading.Thread(target=lambda w=w: [None for _ in iter(w.run_once, False)]) for w in workers]
        [t.start() for t in threads]
        [t.join() for t in threads]

    assert len(claimed) == 14 == len(set(claimed))
    assert rows(clean_db, "SELECT count(*) AS n FROM quotes")[0]["n"] == 40
    assert len({w.spreadsheet_id for w in workers}) == 4  # each worker leased its own sheet


def test_rate_limit_is_shared_by_all_callers(clean_db):
    granted = []

    def call_ten_times():
        for _ in range(10):
            granted.append(db.try_acquire_call(clean_db, 25) == 0)

    threads = [threading.Thread(target=call_ten_times) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(granted) == 25
    assert 0 < db.try_acquire_call(clean_db, 25) <= 60  # refused calls wait for the next minute


def test_failed_jobs_are_retried_then_marked_failed(clean_db, tickers_file):
    s = settings(tickers_file("AAPL"))
    schedule(s, clean_db, NOW)

    class Forbidden(FakeSheets):
        def read(self, *args):
            raise HttpError(mock.Mock(status=403, reason="Forbidden"), b"")

    worker = Worker(s, clean_db, Forbidden())
    worker.run_once()
    job = rows(clean_db, "SELECT status, attempts, error FROM jobs")[0]
    assert job["status"] == "pending" and job["attempts"] == 1 and "Forbidden" in job["error"]
    worker.run_once()
    assert rows(clean_db, "SELECT status, attempts FROM jobs")[0] == {"status": "failed", "attempts": 2}


def test_jobs_of_a_dead_worker_are_reclaimed(clean_db, tickers_file):
    schedule(settings(tickers_file("AAPL")), clean_db, NOW)
    job = db.claim_job(clean_db, "dead", 60, 3)
    with clean_db.connection() as conn:
        conn.execute("UPDATE jobs SET started_at = now() - interval '2 hours'")
    again = db.claim_job(clean_db, "alive", 60, 3)
    assert again["id"] == job["id"] and again["attempts"] == 2

    db.finish_job(clean_db, job["id"], "dead")  # the dead worker comes back too late
    assert rows(clean_db, "SELECT status, worker FROM jobs")[0] == {"status": "running", "worker": "alive"}


def test_released_spreadsheets_are_reused(clean_db):
    db.add_leased_sheet(clean_db, "sheet-a", "w1", 60)
    assert db.lease_sheet(clean_db, "w2", 60) is None  # still leased by w1
    db.release_sheet(clean_db, "sheet-a", "w1")
    assert db.lease_sheet(clean_db, "w2", 60) == "sheet-a"
    assert not db.renew_sheet(clean_db, "sheet-a", "w1", 60)  # w1 no longer holds it


@pytest.mark.parametrize("status", [429, 503])
def test_client_retries_rate_limits_and_server_errors(status):
    from google_sheets.client import SheetsClient
    counted = []
    client = SheetsClient(credentials=None, before_call=lambda: counted.append(1), folder_id="folder")
    request = mock.Mock()
    request.execute.side_effect = [HttpError(mock.Mock(status=status, reason="x"), b""), {"id": "new"}]
    drive = mock.MagicMock()
    drive.files.return_value.create.return_value = request
    with mock.patch.object(client, "_drive", return_value=drive), mock.patch("google_sheets.client.time.sleep"):
        assert client.create_spreadsheet("t") == "new"
    assert len(counted) == 2  # every attempt counts against the shared budget
    assert drive.files.return_value.create.call_args.kwargs["body"]["parents"] == ["folder"]
