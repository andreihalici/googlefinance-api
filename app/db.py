"""PostgreSQL access: schema, job queue, shared rate limiter, sheet pool and quotes.

Every container talks to the same database, which is how they coordinate:
jobs are claimed with FOR UPDATE SKIP LOCKED so each batch goes to exactly
one worker, and the rate_limit table keeps all containers together under
Google's API quota.
"""
import logging
import random
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.quotes import ATTRIBUTE_NAMES

log = logging.getLogger(__name__)

SCHEMA_FILE = Path(__file__).with_name("schema.sql")
_MIGRATION_LOCK = 72_311_001  # any fixed number; serializes concurrent migrations


def create_pool(settings) -> ConnectionPool:
    return ConnectionPool(settings.database_url,
                          min_size=settings.db_pool_min_size,
                          max_size=settings.db_pool_max_size,
                          kwargs={"autocommit": True, "row_factory": dict_row},
                          open=True)


def migrate(pool: ConnectionPool) -> None:
    """Create any missing tables. Safe to run from several containers at once."""
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK,))
        try:
            conn.execute(SCHEMA_FILE.read_text())
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK,))


@contextmanager
def advisory_lock(pool: ConnectionPool, lock_id: int):
    """Hold a database-wide lock, so only one container at a time runs the block."""
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (lock_id,))
        try:
            yield
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))


def get_state(pool: ConnectionPool, key: str) -> str | None:
    with pool.connection() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = %s", (key,)).fetchone()
        return row["value"] if row else None


def set_state(pool: ConnectionPool, key: str, value: str) -> None:
    with pool.connection() as conn:
        conn.execute("""
            INSERT INTO app_state (key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, (key, value))


# --- Shared rate limiter ----------------------------------------------------

def try_acquire_call(pool: ConnectionPool, calls_per_minute: int) -> float:
    """Reserve one Google API call. Returns 0 on success, else seconds until the next minute."""
    with pool.connection() as conn:
        row = conn.execute("""
            INSERT INTO rate_limit (minute, calls) VALUES (date_trunc('minute', now()), 1)
            ON CONFLICT (minute) DO UPDATE SET calls = rate_limit.calls + 1
            WHERE rate_limit.calls < %s
            RETURNING calls
        """, (calls_per_minute,)).fetchone()
        if row:
            return 0
        wait = conn.execute("""
            SELECT extract(epoch FROM date_trunc('minute', now()) + interval '1 minute' - now()) AS wait
        """).fetchone()["wait"]
        return float(wait)


def acquire_call(pool: ConnectionPool, calls_per_minute: int) -> None:
    """Block until this container may make one Google API call."""
    while (wait := try_acquire_call(pool, calls_per_minute)) > 0:
        log.info("Google API budget for this minute used up; waiting %.0fs", wait)
        time.sleep(wait + random.uniform(0, 1))  # jitter so workers don't all wake at once


# --- Job queue -----------------------------------------------------------------

def create_run(pool: ConnectionPool, run_at: datetime, tickers: list[str], batch_size: int) -> int:
    """Create a run and its jobs. Returns the number of jobs, or 0 if the run already exists."""
    with pool.connection() as conn, conn.transaction():
        created = conn.execute(
            "INSERT INTO runs (run_at) VALUES (%s) ON CONFLICT DO NOTHING RETURNING run_at",
            (run_at,)).fetchone()
        if not created:
            return 0
        batches = [tickers[i:i + batch_size] for i in range(0, len(tickers), batch_size)]
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO jobs (run_at, tickers) VALUES (%s, %s)",
                            [(run_at, batch) for batch in batches])
        return len(batches)


def claim_job(pool: ConnectionPool, worker_id: str, job_timeout_seconds: int, max_attempts: int):
    """Take the oldest pending job, or one whose worker stopped responding."""
    with pool.connection() as conn:
        return conn.execute("""
            UPDATE jobs SET status = 'running', worker = %(worker)s, started_at = now(),
                            attempts = attempts + 1, error = NULL
            WHERE id = (
                SELECT id FROM jobs
                WHERE status = 'pending'
                   OR (status = 'running'
                       AND started_at < now() - make_interval(secs => %(timeout)s)
                       AND attempts < %(max_attempts)s)
                ORDER BY id
                FOR UPDATE SKIP LOCKED
                LIMIT 1)
            RETURNING id, run_at, tickers, attempts
        """, {"worker": worker_id, "timeout": job_timeout_seconds, "max_attempts": max_attempts}).fetchone()


def finish_job(pool: ConnectionPool, job_id: int, worker_id: str) -> None:
    with pool.connection() as conn:
        conn.execute("""
            UPDATE jobs SET status = 'done', finished_at = now()
            WHERE id = %s AND worker = %s
        """, (job_id, worker_id))


def fail_job(pool: ConnectionPool, job_id: int, worker_id: str, error: str, max_attempts: int) -> None:
    """Put the job back in the queue, or mark it failed after max_attempts."""
    with pool.connection() as conn:
        conn.execute("""
            UPDATE jobs SET status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'pending' END,
                            error = %s, finished_at = now()
            WHERE id = %s AND worker = %s
        """, (max_attempts, error[:2000], job_id, worker_id))


def sweep(pool: ConnectionPool, job_timeout_seconds: int, max_attempts: int) -> None:
    """Fail jobs abandoned too often, and drop old rate-limit counters."""
    with pool.connection() as conn:
        conn.execute("""
            UPDATE jobs SET status = 'failed', error = 'worker stopped responding', finished_at = now()
            WHERE status = 'running' AND attempts >= %s
              AND started_at < now() - make_interval(secs => %s)
        """, (max_attempts, job_timeout_seconds))
        conn.execute("DELETE FROM rate_limit WHERE minute < now() - interval '1 hour'")


# --- Sheet pool ------------------------------------------------------------------

def lease_sheet(pool: ConnectionPool, worker_id: str, lease_seconds: int) -> str | None:
    """Lease a spreadsheet nobody else is using. Returns None if the pool has none free."""
    with pool.connection() as conn:
        row = conn.execute("""
            UPDATE sheet_pool SET leased_by = %(worker)s,
                                  leased_until = now() + make_interval(secs => %(lease)s)
            WHERE spreadsheet_id = (
                SELECT spreadsheet_id FROM sheet_pool
                WHERE leased_until IS NULL OR leased_until < now()
                ORDER BY created_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1)
            RETURNING spreadsheet_id
        """, {"worker": worker_id, "lease": lease_seconds}).fetchone()
        return row["spreadsheet_id"] if row else None


def add_leased_sheet(pool: ConnectionPool, spreadsheet_id: str, worker_id: str, lease_seconds: int) -> None:
    with pool.connection() as conn:
        conn.execute("""
            INSERT INTO sheet_pool (spreadsheet_id, leased_by, leased_until)
            VALUES (%s, %s, now() + make_interval(secs => %s))
        """, (spreadsheet_id, worker_id, lease_seconds))


def renew_sheet(pool: ConnectionPool, spreadsheet_id: str, worker_id: str, lease_seconds: int) -> bool:
    """Extend the lease. False means another worker took the sheet over."""
    with pool.connection() as conn:
        cur = conn.execute("""
            UPDATE sheet_pool SET leased_until = now() + make_interval(secs => %s)
            WHERE spreadsheet_id = %s AND leased_by = %s
        """, (lease_seconds, spreadsheet_id, worker_id))
        return cur.rowcount == 1


def release_sheet(pool: ConnectionPool, spreadsheet_id: str, worker_id: str) -> None:
    with pool.connection() as conn:
        conn.execute("""
            UPDATE sheet_pool SET leased_by = NULL, leased_until = NULL
            WHERE spreadsheet_id = %s AND leased_by = %s
        """, (spreadsheet_id, worker_id))


# --- Quotes ------------------------------------------------------------------------

_COLUMNS = ["ticker", "collected_at", *ATTRIBUTE_NAMES]
_SELECT_QUOTES = sql.SQL("SELECT {} FROM quotes").format(sql.SQL(", ").join(map(sql.Identifier, _COLUMNS)))


def save_quotes(pool: ConnectionPool, collected_at: datetime, quotes: dict[str, dict]) -> None:
    """Store {ticker: {attribute: value}}. Re-saving the same ticker and run overwrites it."""
    if not quotes:
        return
    insert = sql.SQL("""
        INSERT INTO quotes ({columns}) VALUES ({values})
        ON CONFLICT (ticker, collected_at) DO UPDATE SET {updates}
    """).format(
        columns=sql.SQL(", ").join(map(sql.Identifier, _COLUMNS)),
        values=sql.SQL(", ").join(sql.Placeholder() * len(_COLUMNS)),
        updates=sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(name))
                                   for name in ATTRIBUTE_NAMES))
    rows = [(ticker, collected_at, *(values[name] for name in ATTRIBUTE_NAMES))
            for ticker, values in quotes.items()]
    with pool.connection() as conn, conn.cursor() as cur:
        cur.executemany(insert, rows)


def latest_quote(pool: ConnectionPool, ticker: str):
    query = _SELECT_QUOTES + sql.SQL(" WHERE ticker = %s ORDER BY collected_at DESC LIMIT 1")
    with pool.connection() as conn:
        return conn.execute(query, (ticker,)).fetchone()


def quotes_for_ticker(pool: ConnectionPool, ticker: str, start, end, limit: int):
    """A ticker's snapshots between start and end, newest first."""
    query = _SELECT_QUOTES + sql.SQL("""
        WHERE ticker = %s
          AND (%s::timestamptz IS NULL OR collected_at >= %s)
          AND (%s::timestamptz IS NULL OR collected_at <  %s)
        ORDER BY collected_at DESC LIMIT %s
    """)
    with pool.connection() as conn:
        return conn.execute(query, (ticker, start, start, end, end, limit)).fetchall()


def quotes_between(pool: ConnectionPool, start, end, limit: int, offset: int):
    """Every ticker's snapshots between start and end, newest first."""
    query = _SELECT_QUOTES + sql.SQL("""
        WHERE collected_at >= %s AND collected_at < %s
        ORDER BY collected_at DESC, ticker LIMIT %s OFFSET %s
    """)
    with pool.connection() as conn:
        return conn.execute(query, (start, end, limit, offset)).fetchall()
