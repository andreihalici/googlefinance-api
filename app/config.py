"""Settings, read from environment variables.

The same code runs in development and production; only the environment
differs. See .env.development.example and .env.production.example.
"""
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return default if not value else value in ("1", "true", "yes", "on")


def _list(name: str, default: str) -> tuple[str, ...]:
    return tuple(v.strip().lower() for v in (os.environ.get(name) or default).split(",") if v.strip())


@dataclass(frozen=True)
class Settings:
    # postgresql://user:password@host:5432/dbname (add ?sslmode=require for remote servers)
    database_url: str = field(default_factory=lambda: os.environ.get(
        "DATABASE_URL", "postgresql://googlefinance:googlefinance@localhost:5432/googlefinance"))
    db_pool_min_size: int = field(default_factory=lambda: _int("DB_POOL_MIN_SIZE", 1))
    db_pool_max_size: int = field(default_factory=lambda: _int("DB_POOL_MAX_SIZE", 5))

    # Service account key file; the standard Google variable name.
    google_credentials_file: Path = field(default_factory=lambda: Path(os.environ.get(
        "GOOGLE_APPLICATION_CREDENTIALS", PROJECT_ROOT / "service-account.json")))
    # The one spreadsheet the app works in (required). You create it in your own
    # Drive and share it with the service account's email as Editor; the app adds
    # and removes its own tabs in it. (Service accounts can't own files in Drive.)
    google_spreadsheet_id: str | None = field(default_factory=lambda: os.environ.get("GOOGLE_SPREADSHEET_ID") or None)
    # Shared budget for ALL containers together. Google's Sheets API limit is about
    # 60 requests per minute per user (the service account), so stay below it.
    google_calls_per_minute: int = field(default_factory=lambda: _int("GOOGLE_CALLS_PER_MINUTE", 50))

    # Tickers per spreadsheet batch; each ticker uses one row of GOOGLEFINANCE() formulas.
    batch_size: int = field(default_factory=lambda: _int("BATCH_SIZE", 200))
    # When collection runs happen. With SCHEDULE_TIME set (e.g. 16:30), once a day
    # at that time in SCHEDULE_TIMEZONE, on SCHEDULE_DAYS. Otherwise every
    # SCHEDULE_INTERVAL_SECONDS.
    schedule_time: str | None = field(default_factory=lambda: os.environ.get("SCHEDULE_TIME") or None)
    schedule_timezone: str = field(default_factory=lambda: os.environ.get("SCHEDULE_TIMEZONE") or "America/New_York")
    schedule_days: tuple[str, ...] = field(default_factory=lambda: _list("SCHEDULE_DAYS", "mon,tue,wed,thu,fri"))
    schedule_interval_seconds: int = field(default_factory=lambda: _int("SCHEDULE_INTERVAL_SECONDS", 900))

    # Which tickers to collect, comma-separated: "file" (tickers_file), "nasdaq"
    # (every NASDAQ-listed security) and "other" (every security on the other US
    # exchanges: NYSE, NYSE American, NYSE Arca, Cboe BZX). See app/tickers.py.
    ticker_sources: tuple[str, ...] = field(default_factory=lambda: _list("TICKER_SOURCES", "file"))
    tickers_file: Path = field(default_factory=lambda: Path(os.environ.get(
        "TICKERS_FILE", PROJECT_ROOT / "config" / "tickers.txt")))
    # Include ETFs from the exchange lists. NASDAQ_INCLUDE_ETFS is the older name.
    include_etfs: bool = field(default_factory=lambda: _bool("INCLUDE_ETFS", _bool("NASDAQ_INCLUDE_ETFS", True)))

    # How long Google may take to calculate the formulas before a batch is retried.
    calculation_timeout_seconds: int = field(default_factory=lambda: _int("CALCULATION_TIMEOUT_SECONDS", 180))
    # A running job older than this is assumed to belong to a dead worker.
    job_timeout_seconds: int = field(default_factory=lambda: _int("JOB_TIMEOUT_SECONDS", 900))
    max_attempts: int = field(default_factory=lambda: _int("MAX_ATTEMPTS", 5))
    # Wait before retrying a failed job; doubles with every attempt (2, 4, 8, 16 minutes).
    retry_delay_seconds: int = field(default_factory=lambda: _int("RETRY_DELAY_SECONDS", 120))
    worker_id: str = field(default_factory=lambda: os.environ.get(
        "WORKER_ID", f"{socket.gethostname()}-{os.getpid()}"))
