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
    # Drive folder that holds every spreadsheet the app creates. By default the app
    # creates it on first start (named google_drive_folder_name) and shares it with
    # google_drive_share_with, so it appears in those people's "Shared with me".
    google_drive_folder_name: str = field(default_factory=lambda: os.environ.get(
        "GOOGLE_DRIVE_FOLDER_NAME") or "googlefinance-api")
    google_drive_share_with: tuple[str, ...] = field(default_factory=lambda: tuple(
        email.strip() for email in os.environ.get("GOOGLE_DRIVE_SHARE_WITH", "").split(",") if email.strip()))
    # Optional: use an existing folder (e.g. in a shared drive) instead. It must be
    # shared with the service account's email as Editor.
    google_drive_folder_id: str | None = field(default_factory=lambda: os.environ.get("GOOGLE_DRIVE_FOLDER_ID") or None)
    # Shared budget for ALL containers together. Google's Sheets API limit is about
    # 60 requests per minute per user (the service account), so stay below it.
    google_calls_per_minute: int = field(default_factory=lambda: _int("GOOGLE_CALLS_PER_MINUTE", 50))

    # Tickers per spreadsheet batch; each ticker uses one row of GOOGLEFINANCE() formulas.
    batch_size: int = field(default_factory=lambda: _int("BATCH_SIZE", 200))
    # How often the scheduler starts a collection run.
    schedule_interval_seconds: int = field(default_factory=lambda: _int("SCHEDULE_INTERVAL_SECONDS", 900))
    tickers_file: Path = field(default_factory=lambda: Path(os.environ.get(
        "TICKERS_FILE", PROJECT_ROOT / "config" / "tickers.txt")))

    # How long Google may take to calculate the formulas before a batch is retried.
    calculation_timeout_seconds: int = field(default_factory=lambda: _int("CALCULATION_TIMEOUT_SECONDS", 180))
    # A running job older than this is assumed to belong to a dead worker.
    job_timeout_seconds: int = field(default_factory=lambda: _int("JOB_TIMEOUT_SECONDS", 900))
    max_attempts: int = field(default_factory=lambda: _int("MAX_ATTEMPTS", 3))
    worker_id: str = field(default_factory=lambda: os.environ.get(
        "WORKER_ID", f"{socket.gethostname()}-{os.getpid()}"))
