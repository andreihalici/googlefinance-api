"""Startup steps shared by the API, the worker and the scheduler."""
import logging
from functools import partial

import coloredlogs

from app import db
from google_sheets.client import SheetsClient

log = logging.getLogger(__name__)

FOLDER_STATE_KEY = "drive_folder_id"
_FOLDER_LOCK = 72_311_002  # serializes folder creation across containers


class GoogleNotConfigured(Exception):
    """The service account key or the Drive folder is missing or unusable."""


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
    if not settings.google_drive_folder_id and not settings.google_drive_share_with:
        raise GoogleNotConfigured(
            "Set GOOGLE_DRIVE_SHARE_WITH to your Google account email: the app creates a "
            f"{settings.google_drive_folder_name!r} Drive folder and shares it with you. "
            "(Or set GOOGLE_DRIVE_FOLDER_ID to use an existing folder.)")


def resolve_drive_folder(client, pool, settings) -> str:
    """Return the ID of the folder for all spreadsheets, creating and sharing it if needed.

    Several containers may start at once, so the lookup runs under a database
    lock and the folder ID is remembered in the database: exactly one folder
    is created, however many containers there are.
    """
    if settings.google_drive_folder_id:
        client.folder_id = settings.google_drive_folder_id
        client.check_folder()
        return client.folder_id

    with db.advisory_lock(pool, _FOLDER_LOCK):
        folder_id = db.get_state(pool, FOLDER_STATE_KEY)
        if folder_id:
            client.folder_id = folder_id
            try:
                client.check_folder()
            except ValueError:
                log.warning("Remembered Drive folder %s is gone; looking for another", folder_id)
                folder_id = None
        if not folder_id:
            folder_id = client.find_own_folder(settings.google_drive_folder_name)
            if folder_id:
                log.info("Using existing Drive folder %r (%s)", settings.google_drive_folder_name, folder_id)
            else:
                folder_id = client.create_folder(settings.google_drive_folder_name)
                log.info("Created Drive folder %r (%s)", settings.google_drive_folder_name, folder_id)
            db.set_state(pool, FOLDER_STATE_KEY, folder_id)
        client.folder_id = folder_id
        # Email addresses stay out of the logs, which may be shipped to a log service.
        if added := client.share_folder(folder_id, settings.google_drive_share_with):
            log.info("Shared the Drive folder with %d new account(s); it appears under "
                     "\"Shared with me\" in Google Drive", len(added))
    return folder_id


def sheets_client(settings, pool) -> SheetsClient:
    """A Google client whose every call is counted against the shared per-minute budget.

    All spreadsheets go into one Drive folder, so they stay in one place you
    can see, instead of the service account's own Drive.
    """
    _check_settings(settings)
    try:
        client = SheetsClient.from_service_account_file(
            settings.google_credentials_file,
            before_call=partial(db.acquire_call, pool, settings.google_calls_per_minute))
    except (ValueError, KeyError) as error:
        raise GoogleNotConfigured(
            f"{settings.google_credentials_file} is not a valid service account key: {error}") from error
    try:
        folder_id = resolve_drive_folder(client, pool, settings)
    except ValueError as error:
        raise GoogleNotConfigured(str(error)) from error
    log.info("Spreadsheets will be created in Drive folder %s (https://drive.google.com/drive/folders/%s)",
             folder_id, folder_id)
    return client
