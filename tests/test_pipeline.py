"""Scheduler, job queue, rate limiter, tab pool and workers, against a real PostgreSQL."""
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
    return Settings(**{"tickers_file": tickers_path, "batch_size": 3, "schedule_interval_seconds": 900,
                       "job_timeout_seconds": 60, "max_attempts": 2, "retry_delay_seconds": 0, **overrides})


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
    worker_tabs = [t for t in sheets.tabs if t.startswith("worker-")]
    assert worker_tabs == [worker.tab]  # one tab, reused for both jobs
    assert sheets.tabs["Sheet1"]["cells"] == []  # the user's own tab is untouched


def test_worker_recreates_a_tab_deleted_in_the_spreadsheet(clean_db, tickers_file):
    s = settings(tickers_file("AAPL"))
    sheets = FakeSheets(loading_reads=0)
    worker = Worker(s, clean_db, sheets)
    worker.run_once()                        # creates its tab (queue is empty)
    sheets.delete_tab(sheets.tabs[worker.tab]["sheet_id"])   # someone deletes it by hand
    schedule(s, clean_db, NOW)
    worker.tab_checked = True                # as if it hadn't noticed yet
    worker.run_once()                        # the job fails on the missing tab...
    assert rows(clean_db, "SELECT status FROM jobs")[0]["status"] == "pending"
    worker.run_once()                        # ...and the retry recreates it and succeeds
    assert rows(clean_db, "SELECT status FROM jobs")[0]["status"] == "done"
    assert worker.tab in sheets.tabs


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
    assert len({w.tab for w in workers}) == 4  # each worker leased its own tab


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


def test_worker_adopts_tabs_left_from_a_reset_database(clean_db, tickers_file):
    sheets = FakeSheets(loading_reads=0)
    sheets.add_tab("worker-old111", rows=10)   # created before the database was reset
    sheets.add_tab("My notes", rows=10)        # the user's own tab: never adopted
    first = Worker(settings(tickers_file("AAPL"), worker_id="w1"), clean_db, sheets)
    second = Worker(settings(tickers_file("AAPL"), worker_id="w2"), clean_db, sheets)
    first.run_once()
    second.run_once()
    assert first.tab == "worker-old111"             # adopted
    assert second.tab not in ("worker-old111", "My notes")  # already taken, so a new one
    assert sorted(t for t in sheets.tabs if t.startswith("worker-")) == sorted([first.tab, second.tab])


def test_released_tabs_are_reused(clean_db):
    db.add_leased_tab(clean_db, "sheet", "worker-a", "w1", 60)
    assert db.lease_tab(clean_db, "sheet", "w2", 60) is None  # still leased by w1
    db.release_tab(clean_db, "sheet", "worker-a", "w1")
    assert db.lease_tab(clean_db, "other-sheet", "w2", 60) is None  # tabs belong to one spreadsheet
    assert db.lease_tab(clean_db, "sheet", "w2", 60) == "worker-a"
    assert not db.renew_tab(clean_db, "sheet", "worker-a", "w1", 60)  # w1 no longer holds it


@pytest.mark.parametrize("status", [429, 503])
def test_client_retries_rate_limits_and_server_errors(status):
    from google_sheets.client import SheetsClient
    counted = []
    client = SheetsClient(credentials=None, spreadsheet_id="sheet", before_call=lambda: counted.append(1))
    request = mock.Mock()
    request.execute.side_effect = [HttpError(mock.Mock(status=status, reason="x"), b""),
                                   {"replies": [{"addSheet": {"properties": {"sheetId": 7}}}]}]
    spreadsheets = mock.MagicMock()
    spreadsheets.batchUpdate.return_value = request
    with mock.patch.object(client, "_spreadsheets", return_value=spreadsheets), \
         mock.patch("google_sheets.client.time.sleep"):
        assert client.add_tab("worker-1", rows=200) == 7
    assert len(counted) == 2  # every attempt counts against the shared budget
    body = spreadsheets.batchUpdate.call_args.kwargs
    assert body["spreadsheetId"] == "sheet"
    assert body["body"]["requests"][0]["addSheet"]["properties"]["gridProperties"]["rowCount"] == 200


def test_client_asks_only_for_sheets_access():
    from google_sheets.client import SCOPES
    assert SCOPES == ["https://www.googleapis.com/auth/spreadsheets"]  # no Drive access


def test_daily_view_keeps_the_last_snapshot_of_each_trading_day(clean_db):
    def snap(collected, traded, price):
        values = {name: None for name in db.ATTRIBUTE_NAMES}
        values.update(price=price, tradetime=traded)
        db.save_quotes(clean_db, collected, {"AAPL": values})
    snap(datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc), datetime(2026, 12, 1, 10, 0), 100)
    snap(datetime(2026, 12, 1, 21, 30, tzinfo=timezone.utc), datetime(2026, 12, 1, 16, 0), 101)  # after the close
    snap(datetime(2026, 12, 2, 21, 30, tzinfo=timezone.utc), datetime(2026, 12, 2, 16, 0), 105)
    snap(datetime(2026, 12, 3, 21, 30, tzinfo=timezone.utc), datetime(2026, 12, 2, 16, 0), 105)  # holiday: same trade day
    days = rows(clean_db, "SELECT trade_date::text, price FROM daily_quotes ORDER BY trade_date")
    assert [(d["trade_date"], float(d["price"])) for d in days] == [("2026-12-01", 101.0), ("2026-12-02", 105.0)]


def test_throttled_batch_is_retried_later_not_saved_empty(clean_db, tickers_file):
    s = settings(tickers_file(*[f"T{i:03d}" for i in range(25)]), batch_size=25, retry_delay_seconds=300)
    schedule(s, clean_db, NOW)
    sheets = FakeSheets(loading_reads=0)
    sheets.throttled = True
    worker = Worker(s, clean_db, sheets)
    worker.stop.set()            # skip the pause after a throttled batch
    worker.run_once()
    job = rows(clean_db, "SELECT status, attempts, error, available_at > now() AS waiting FROM jobs")[0]
    assert job["status"] == "pending" and job["waiting"] and "25 of 25 tickers came back empty" in job["error"]
    assert rows(clean_db, "SELECT count(*) AS n FROM quotes")[0]["n"] == 0   # nothing half-empty stored
    assert not worker.run_once()  # not retried before the delay is over

    sheets.throttled = False
    with clean_db.connection() as conn:
        conn.execute("UPDATE jobs SET available_at = now() - interval '1 second'")
    assert worker.run_once()
    assert rows(clean_db, "SELECT status FROM jobs")[0]["status"] == "done"
    assert rows(clean_db, "SELECT count(*) AS n FROM quotes")[0]["n"] == 25


def test_retry_delay_doubles_with_each_attempt(clean_db, tickers_file):
    s = settings(tickers_file("AAPL"), max_attempts=5, retry_delay_seconds=100)
    schedule(s, clean_db, NOW)

    class Broken(FakeSheets):
        def read(self, *args):
            raise HttpError(mock.Mock(status=403, reason="Forbidden"), b"")

    worker = Worker(s, clean_db, Broken())
    delays = []
    for _ in range(3):
        worker.run_once()
        delays.append(round(rows(clean_db, "SELECT extract(epoch FROM available_at - finished_at) AS d FROM jobs")[0]["d"]))
        with clean_db.connection() as conn:
            conn.execute("UPDATE jobs SET available_at = now() - interval '1 second'")
    assert delays == [100, 200, 400]
