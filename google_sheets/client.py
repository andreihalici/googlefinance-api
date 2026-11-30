"""Google Sheets calls, signed in with a service account.

The app works in ONE spreadsheet that you own and share with the service
account (service accounts can't own files in Drive). It adds, uses and
removes its own tabs there, and never touches your other tabs.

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

# Sheets only: no Drive access at all. The service account can reach nothing
# but spreadsheets explicitly shared with it.
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRIES = 5
DEFAULT_COLUMNS = 26


def a1_range(tab: str, cells: str = "") -> str:
    """A range in a tab, e.g. 'worker-1a2b'!A1:S200. Tab names are app-generated."""
    return f"'{tab}'!{cells}" if cells else f"'{tab}'"


class SheetsClient:
    def __init__(self, credentials, spreadsheet_id: str, before_call=lambda: None):
        self.credentials = credentials
        self.spreadsheet_id = spreadsheet_id
        self.before_call = before_call

    @classmethod
    def from_service_account_file(cls, path, **kwargs) -> "SheetsClient":
        credentials = service_account.Credentials.from_service_account_file(str(path), scopes=SCOPES)
        return cls(credentials, **kwargs)

    @property
    def service_account_email(self) -> str:
        return getattr(self.credentials, "service_account_email", "the service account")

    # Built per call: the underlying HTTP client isn't thread-safe, and the API
    # serves requests from several threads.
    def _spreadsheets(self):
        return build("sheets", "v4", credentials=self.credentials, cache_discovery=False).spreadsheets()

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

    def _batch_update(self, requests: list[dict]) -> dict:
        return self._execute(lambda: self._spreadsheets().batchUpdate(
            spreadsheetId=self.spreadsheet_id, body={"requests": requests}))

    # --- The spreadsheet and its tabs -------------------------------------------------

    def check_spreadsheet(self) -> str:
        """Confirm the spreadsheet is shared with this account; returns its title."""
        try:
            info = self._execute(lambda: self._spreadsheets().get(
                spreadsheetId=self.spreadsheet_id, fields="properties.title"))
        except HttpError as error:
            if error.status_code in (403, 404):
                raise ValueError(
                    f"Spreadsheet {self.spreadsheet_id} not found, or not shared with "
                    f"{self.service_account_email}. Share it with that email as Editor") from error
            raise
        return info["properties"]["title"]

    def list_tabs(self) -> dict[str, dict]:
        """{tab title: {"sheet_id", "rows", "columns"}} for every tab."""
        info = self._execute(lambda: self._spreadsheets().get(
            spreadsheetId=self.spreadsheet_id, fields="sheets.properties(sheetId,title,gridProperties)"))
        tabs = {}
        for sheet in info.get("sheets", []):
            props = sheet["properties"]
            grid = props.get("gridProperties", {})
            tabs[props["title"]] = {"sheet_id": props["sheetId"], "rows": grid.get("rowCount", 0),
                                    "columns": grid.get("columnCount", 0),
                                    "frozen_rows": grid.get("frozenRowCount", 0),
                                    "frozen_columns": grid.get("frozenColumnCount", 0)}
        return tabs

    def add_tab(self, title: str, rows: int, columns: int = DEFAULT_COLUMNS,
                frozen_rows: int = 0, frozen_columns: int = 0) -> int:
        """Add a tab and return its sheet ID. Frozen rows and columns stay visible when scrolling."""
        reply = self._batch_update([{"addSheet": {"properties": {
            "title": title, "gridProperties": {"rowCount": rows, "columnCount": columns,
                                               "frozenRowCount": frozen_rows,
                                               "frozenColumnCount": frozen_columns}}}}])
        return reply["replies"][0]["addSheet"]["properties"]["sheetId"]

    def ensure_tab(self, title: str, rows: int, columns: int = DEFAULT_COLUMNS,
                   frozen_rows: int = 0, frozen_columns: int = 0) -> None:
        """Make sure the tab exists with at least this size and these frozen rows and columns."""
        tab = self.list_tabs().get(title)
        if tab is None:
            self.add_tab(title, rows, columns, frozen_rows, frozen_columns)
            return
        wanted = {"rowCount": max(rows, tab["rows"]), "columnCount": max(columns, tab["columns"]),
                  "frozenRowCount": frozen_rows, "frozenColumnCount": frozen_columns}
        current = {"rowCount": tab["rows"], "columnCount": tab["columns"],
                   "frozenRowCount": tab["frozen_rows"], "frozenColumnCount": tab["frozen_columns"]}
        if wanted != current:
            self._batch_update([{"updateSheetProperties": {
                "properties": {"sheetId": tab["sheet_id"], "gridProperties": wanted},
                "fields": "gridProperties(rowCount,columnCount,frozenRowCount,frozenColumnCount)"}}])

    def delete_tab(self, sheet_id: int) -> None:
        self._batch_update([{"deleteSheet": {"sheetId": sheet_id}}])

    # --- Cell values ----------------------------------------------------------------------

    def write(self, range_name: str, rows: list[list]) -> None:
        """Write values as if typed by a user, so text starting with = becomes a formula."""
        self._execute(lambda: self._spreadsheets().values().update(
            spreadsheetId=self.spreadsheet_id, range=range_name,
            valueInputOption="USER_ENTERED", body={"values": rows}))

    def read(self, range_name: str) -> list[list]:
        """Read raw values: numbers as numbers, dates as serial numbers, errors as text."""
        result = self._execute(lambda: self._spreadsheets().values().get(
            spreadsheetId=self.spreadsheet_id, range=range_name,
            valueRenderOption="UNFORMATTED_VALUE", dateTimeRenderOption="SERIAL_NUMBER"))
        return result.get("values", [])
