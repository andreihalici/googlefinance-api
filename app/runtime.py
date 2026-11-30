"""Startup steps shared by the API, the worker and the scheduler."""
import logging
from functools import partial

import coloredlogs

from app import db
from google_sheets.client import SheetsClient

log = logging.getLogger(__name__)


class GoogleNotConfigured(Exception):
    """The service account key or the spreadsheet is missing or unusable."""


def setup_logging() -> None:
    coloredlogs.install(level="INFO", fmt="%(asctime)s %(name)s %(levelname)s %(message)s")


def open_database(settings):
    """Connect to PostgreSQL and create any missing tables."""
    pool = db.create_pool(settings)
    db.migrate(pool)
    return pool


def _check_settings(settings) -> None:
    """Fail fast, before any Google call, if the Google setup is incomplete."""
    key = settings.google_credentials_file
    if key.is_dir():
        # Some container runtimes create an empty directory when the key file to mount is missing.
        raise GoogleNotConfigured(
            f"{key} is a directory, not a key file. Put the service account key at "
            "GOOGLE_SERVICE_ACCOUNT_FILE (default ./service-account.json); if an empty "
            "service-account.json directory was created there, delete it first")
    if not key.is_file():
        raise GoogleNotConfigured(
            f"Google service account key not found at {key}; set GOOGLE_APPLICATION_CREDENTIALS")
    if not settings.google_spreadsheet_id:
        raise GoogleNotConfigured(
            "GOOGLE_SPREADSHEET_ID is not set. Create a spreadsheet in Google Sheets, share it "
            "with the service account's email (client_email in the key) as Editor, and set "
            "GOOGLE_SPREADSHEET_ID to the ID in its URL: docs.google.com/spreadsheets/d/<ID>/edit")


def sheets_client(settings, pool) -> SheetsClient:
    """A client for the app's spreadsheet; every call counts against the shared per-minute budget."""
    _check_settings(settings)
    try:
        client = SheetsClient.from_service_account_file(
            settings.google_credentials_file,
            spreadsheet_id=settings.google_spreadsheet_id,
            before_call=partial(db.acquire_call, pool, settings.google_calls_per_minute))
    except (ValueError, KeyError) as error:
        raise GoogleNotConfigured(
            f"{settings.google_credentials_file} is not a valid service account key: {error}") from error
    try:
        title = client.check_spreadsheet()
    except ValueError as error:
        raise GoogleNotConfigured(str(error)) from error
    log.info("Working in spreadsheet %r (https://docs.google.com/spreadsheets/d/%s/edit)",
             title, settings.google_spreadsheet_id)
    return client
