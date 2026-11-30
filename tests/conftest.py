"""Shared fixtures.

Database tests use TEST_DATABASE_URL (default: the development Postgres from
compose.dev.yaml, database googlefinance_test). The database is created if
missing and emptied before every test, so it must be a dedicated test database;
the tests refuse to run against one whose name doesn't end in "_test".
"""
import os
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

import app.collector
from app import db
from app.config import Settings

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://googlefinance:googlefinance@localhost:5432/googlefinance_test")
TABLES = ["quotes", "jobs", "runs", "rate_limit", "sheet_pool", "app_state"]


@pytest.fixture(autouse=True)
def no_polling_delay(monkeypatch):
    """Don't wait between reads of the (fake) spreadsheet."""
    monkeypatch.setattr(app.collector, "FIRST_POLL_SECONDS", 0)


def _ensure_database(url: str) -> None:
    parts = urlsplit(url)
    name = parts.path.lstrip("/")
    if not name.endswith("_test"):
        pytest.exit(f"TEST_DATABASE_URL must name a database ending in _test (got {name!r}); "
                    "the tests delete all of its data", returncode=2)
    admin_url = urlunsplit(parts._replace(path="/postgres"))
    try:
        with psycopg.connect(admin_url, autocommit=True, connect_timeout=5) as conn:
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
                conn.execute(f'CREATE DATABASE "{name}"')
    except psycopg.OperationalError as error:
        pytest.skip(f"PostgreSQL not reachable at {parts.hostname}:{parts.port} "
                    f"(start it with `docker compose up -d db`): {error}")


@pytest.fixture(scope="session")
def pool():
    _ensure_database(TEST_DATABASE_URL)
    pool = db.create_pool(Settings(database_url=TEST_DATABASE_URL, db_pool_min_size=1, db_pool_max_size=20))
    db.migrate(pool)
    yield pool
    pool.close()


@pytest.fixture
def clean_db(pool):
    """An empty database for each test."""
    with pool.connection() as conn:
        conn.execute(f"TRUNCATE {', '.join(TABLES)} CASCADE")
    return pool


@pytest.fixture
def tickers_file(tmp_path):
    def write(*lines):
        path = tmp_path / "tickers.txt"
        path.write_text("\n".join(lines) + "\n")
        return path
    return write
