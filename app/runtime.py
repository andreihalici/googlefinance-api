"""Startup steps shared by the API, the worker and the scheduler."""
import logging
from functools import partial

import coloredlogs

from app import db
from google_sheets.client import SheetsClient

log = logging.getLogger(__name__)


class GoogleNotConfigured(Exception):
    """The service account key or the Drive folder is missing or unusable."""


def setup_logging() -> None:
    coloredlogs.install(level="INFO", fmt="%(asctime)s %(name)s %(levelname)s %(message)s")


def open_database(settings):
    """Connect to PostgreSQL and create any missing tables."""
    pool = db.create_pool(settings)
    db.migrate(pool)
    return pool


def sheets_client(settings, pool) -> SheetsClient:
    """A Google client whose every call is counted against the shared per-minute budget.

    All spreadsheets go into one Drive folder (GOOGLE_DRIVE_FOLDER_ID), so they
    stay in one place you can see, instead of the service account's own Drive.
    """
    if settings.google_credentials_file.is_dir():
        # Some container runtimes create an empty directory when the key file to mount is missing.
        raise GoogleNotConfigured(
            f"{settings.google_credentials_file} is a directory, not a key file. Put the service "
            "account key at GOOGLE_SERVICE_ACCOUNT_FILE (default ./service-account.json); if an "
            "empty service-account.json directory was created there, delete it first")
    if not settings.google_credentials_file.is_file():
        raise GoogleNotConfigured(
            f"Google service account key not found at {settings.google_credentials_file}; "
            "set GOOGLE_APPLICATION_CREDENTIALS")
    if not settings.google_drive_folder_id:
        raise GoogleNotConfigured(
            "GOOGLE_DRIVE_FOLDER_ID is not set. Create a folder in Google Drive, share it with "
            "the service account's email as Editor, and set its ID (the last part of the folder's URL)")
    try:
        client = SheetsClient.from_service_account_file(
            settings.google_credentials_file,
            before_call=partial(db.acquire_call, pool, settings.google_calls_per_minute),
            folder_id=settings.google_drive_folder_id)
    except (ValueError, KeyError) as error:
        raise GoogleNotConfigured(
            f"{settings.google_credentials_file} is not a valid service account key: {error}") from error
    try:
        name = client.check_folder()
    except ValueError as error:
        raise GoogleNotConfigured(str(error)) from error
    log.info("Spreadsheets will be created in Drive folder %r", name)
    return client
