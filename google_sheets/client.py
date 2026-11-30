"""Google Sheets and Drive calls, signed in with a service account.

Every request goes through `before_call` (the shared rate limiter) and is
retried with exponential backoff when Google answers 429 or 5xx.
"""
import logging
import random
import time

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

log = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
]
SPREADSHEET_MIME_TYPE = "application/vnd.google-apps.spreadsheet"
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRIES = 5


class SheetsClient:
    def __init__(self, credentials, before_call=lambda: None, folder_id: str | None = None):
        self.credentials = credentials
        self.before_call = before_call
        self.folder_id = folder_id

    @classmethod
    def from_service_account_file(cls, path, **kwargs) -> "SheetsClient":
        credentials = service_account.Credentials.from_service_account_file(str(path), scopes=SCOPES)
        return cls(credentials, **kwargs)

    # Services are built per call: the underlying HTTP client isn't thread-safe,
    # and the API serves requests from several threads.
    def _sheets(self):
        return build("sheets", "v4", credentials=self.credentials, cache_discovery=False)

    def _drive(self):
        return build("drive", "v3", credentials=self.credentials, cache_discovery=False)

    def _execute(self, make_request):
        for attempt in range(MAX_RETRIES + 1):
            self.before_call()
            try:
                return make_request().execute()
            except HttpError as error:
                if error.status_code not in RETRY_STATUSES or attempt == MAX_RETRIES:
                    raise
                delay = min(64, 2 ** attempt) + random.uniform(0, 1)
                log.warning("Google API returned %s; retrying in %.1fs", error.status_code, delay)
                time.sleep(delay)

    def check_folder(self) -> str:
        """Confirm the Drive folder exists and is shared with this account; returns its name."""
        try:
            folder = self._execute(lambda: self._drive().files().get(
                fileId=self.folder_id, fields="name, mimeType", supportsAllDrives=True))
        except HttpError as error:
            if error.status_code == 404:
                raise ValueError(
                    f"Drive folder {self.folder_id} not found. Share it with "
                    f"{getattr(self.credentials, 'service_account_email', 'the service account')} "
                    "as Editor") from error
            raise
        if folder.get("mimeType") != "application/vnd.google-apps.folder":
            raise ValueError(f"Drive item {self.folder_id} is not a folder")
        return folder["name"]

    def create_spreadsheet(self, title: str) -> str:
        """Create an empty spreadsheet in the configured folder (or the account's root) and return its ID."""
        body = {"name": title, "mimeType": SPREADSHEET_MIME_TYPE}
        if self.folder_id:
            body["parents"] = [self.folder_id]
        created = self._execute(lambda: self._drive().files().create(
            body=body, fields="id", supportsAllDrives=True))
        return created["id"]

    def delete_spreadsheet(self, spreadsheet_id: str) -> None:
        self._execute(lambda: self._drive().files().delete(
            fileId=spreadsheet_id, supportsAllDrives=True))

    def write(self, spreadsheet_id: str, range_name: str, rows: list[list]) -> None:
        """Write values as if typed by a user, so text starting with = becomes a formula."""
        self._execute(lambda: self._sheets().spreadsheets().values().update(
            spreadsheetId=spreadsheet_id, range=range_name,
            valueInputOption="USER_ENTERED", body={"values": rows}))

    def read(self, spreadsheet_id: str, range_name: str) -> list[list]:
        """Read raw values: numbers as numbers, dates as serial numbers, errors as text."""
        result = self._execute(lambda: self._sheets().spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=range_name,
            valueRenderOption="UNFORMATTED_VALUE", dateTimeRenderOption="SERIAL_NUMBER"))
        return result.get("values", [])
