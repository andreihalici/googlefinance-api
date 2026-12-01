"""PostgreSQL access: schema, job queue, shared rate limiter, tab pool and quotes.

Every container talks to the same database, which is how they coordinate:
jobs are claimed with FOR UPDATE SKIP LOCKED so each batch goes to exactly
one worker, and the rate_limit table keeps all containers together under
Google's API quota.
"""
import logging
import random
import time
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

def run_exists(pool: ConnectionPool, run_at: datetime) -> bool:
    with pool.connection() as conn:
        return conn.execute("SELECT 1 FROM runs WHERE run_at = %s", (run_at,)).fetchone() is not None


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
                WHERE (status = 'pending' AND (available_at IS NULL OR available_at <= now()))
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


def fail_job(pool: ConnectionPool, job_id: int, worker_id: str, error: str, max_attempts: int,
             retry_delay_seconds: float = 0) -> None:
    """Put the job back in the queue, not to be retried for retry_delay_seconds,
    or mark it failed after max_attempts."""
    with pool.connection() as conn:
        conn.execute("""
            UPDATE jobs SET status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'pending' END,
                            error = %s, finished_at = now(),
                            available_at = now() + make_interval(secs => %s)
            WHERE id = %s AND worker = %s
        """, (max_attempts, error[:2000], retry_delay_seconds, job_id, worker_id))


def sweep(pool: ConnectionPool, job_timeout_seconds: int, max_attempts: int) -> None:
    """Fail jobs abandoned too often, and drop old rate-limit counters."""
    with pool.connection() as conn:
        conn.execute("""
            UPDATE jobs SET status = 'failed', error = 'worker stopped responding', finished_at = now()
            WHERE status = 'running' AND attempts >= %s
              AND started_at < now() - make_interval(secs => %s)
        """, (max_attempts, job_timeout_seconds))
        conn.execute("DELETE FROM rate_limit WHERE minute < now() - interval '1 hour'")


# --- Tab pool --------------------------------------------------------------------

def lease_tab(pool: ConnectionPool, spreadsheet_id: str, worker_id: str, lease_seconds: int) -> str | None:
    """Lease a tab nobody else is using. Returns None if the pool has none free."""
    with pool.connection() as conn:
        row = conn.execute("""
            UPDATE tab_pool SET leased_by = %(worker)s,
                                leased_until = now() + make_interval(secs => %(lease)s)
            WHERE (spreadsheet_id, tab) = (
                SELECT spreadsheet_id, tab FROM tab_pool
                WHERE spreadsheet_id = %(spreadsheet)s
                  AND (leased_until IS NULL OR leased_until < now())
                ORDER BY created_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1)
            RETURNING tab
        """, {"worker": worker_id, "lease": lease_seconds, "spreadsheet": spreadsheet_id}).fetchone()
        return row["tab"] if row else None


def add_leased_tab(pool: ConnectionPool, spreadsheet_id: str, tab: str, worker_id: str, lease_seconds: int) -> bool:
    """Add a tab to the pool, leased to this worker. False if the pool already has it."""
    with pool.connection() as conn:
        return conn.execute("""
            INSERT INTO tab_pool (spreadsheet_id, tab, leased_by, leased_until)
            VALUES (%s, %s, %s, now() + make_interval(secs => %s))
            ON CONFLICT DO NOTHING
            RETURNING tab
        """, (spreadsheet_id, tab, worker_id, lease_seconds)).fetchone() is not None


def renew_tab(pool: ConnectionPool, spreadsheet_id: str, tab: str, worker_id: str, lease_seconds: int) -> bool:
    """Extend the lease. False means another worker took the tab over."""
    with pool.connection() as conn:
        cur = conn.execute("""
            UPDATE tab_pool SET leased_until = now() + make_interval(secs => %s)
            WHERE spreadsheet_id = %s AND tab = %s AND leased_by = %s
        """, (lease_seconds, spreadsheet_id, tab, worker_id))
        return cur.rowcount == 1


def release_tab(pool: ConnectionPool, spreadsheet_id: str, tab: str, worker_id: str) -> None:
    with pool.connection() as conn:
        conn.execute("""
            UPDATE tab_pool SET leased_by = NULL, leased_until = NULL
            WHERE spreadsheet_id = %s AND tab = %s AND leased_by = %s
        """, (spreadsheet_id, tab, worker_id))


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


def daily_quotes(pool: ConnectionPool, trade_date):
    """One row per ticker that traded on trade_date: its last snapshot of that day."""
    query = sql.SQL("SELECT {} FROM daily_quotes WHERE trade_date = %s ORDER BY ticker").format(
        sql.SQL(", ").join(map(sql.Identifier, _COLUMNS)))
    with pool.connection() as conn:
        return conn.execute(query, (trade_date,)).fetchall()


def latest_trade_date(pool: ConnectionPool):
    """The trade date of the most recent collection, or None if nothing has been collected."""
    with pool.connection() as conn:
        return conn.execute("""
            SELECT max(tradetime)::date AS trade_date FROM quotes
            WHERE collected_at >= (SELECT max(collected_at) FROM quotes) - interval '1 day'
        """).fetchone()["trade_date"]


def quotes_between(pool: ConnectionPool, start, end, limit: int, offset: int):
    """Every ticker's snapshots between start and end, newest first."""
    query = _SELECT_QUOTES + sql.SQL("""
        WHERE collected_at >= %s AND collected_at < %s
        ORDER BY collected_at DESC, ticker LIMIT %s OFFSET %s
    """)
    with pool.connection() as conn:
        return conn.execute(query, (start, end, limit, offset)).fetchall()
