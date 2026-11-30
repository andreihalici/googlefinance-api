"""Startup checks for the Google setup."""
from unittest import mock

import pytest
from googleapiclient.errors import HttpError

from app.config import Settings
from app.runtime import GoogleNotConfigured, sheets_client
from google_sheets.client import SheetsClient


# --- Checks that fail before any database or Google call ---------------------------

def test_missing_key_file(tmp_path):
    with pytest.raises(GoogleNotConfigured, match="not found"):
        sheets_client(Settings(google_credentials_file=tmp_path / "missing.json"), pool=None)


def test_key_path_that_is_a_directory(tmp_path):
    # Container runtimes may create an empty directory when the file to mount is missing.
    (tmp_path / "service-account.json").mkdir()
    with pytest.raises(GoogleNotConfigured, match="is a directory"):
        sheets_client(Settings(google_credentials_file=tmp_path / "service-account.json"), pool=None)


def test_spreadsheet_id_is_required(tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    with pytest.raises(GoogleNotConfigured, match="GOOGLE_SPREADSHEET_ID is not set"):
        sheets_client(Settings(google_credentials_file=key, google_spreadsheet_id=None), pool=None)


def test_invalid_key_file(tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    with pytest.raises(GoogleNotConfigured, match="not a valid service account key"):
        sheets_client(Settings(google_credentials_file=key, google_spreadsheet_id="sheet"), pool=None)


# --- The real client's spreadsheet calls (Google mocked) --------------------------------

def client_with(spreadsheets):
    client = SheetsClient(credentials=mock.Mock(service_account_email="app@demo.iam.gserviceaccount.com"),
                          spreadsheet_id="sheet")
    return client, mock.patch.object(client, "_spreadsheets", return_value=spreadsheets)


@pytest.mark.parametrize("status", [403, 404])
def test_spreadsheet_not_shared_names_the_email_to_share_with(status):
    spreadsheets = mock.MagicMock()
    spreadsheets.get.return_value.execute.side_effect = HttpError(mock.Mock(status=status, reason="x"), b"")
    client, patch = client_with(spreadsheets)
    with patch, pytest.raises(ValueError, match="app@demo.iam.gserviceaccount.com"):
        client.check_spreadsheet()


def test_ensure_tab_adds_a_missing_tab_and_grows_a_small_one():
    spreadsheets = mock.MagicMock()
    spreadsheets.get.return_value.execute.return_value = {"sheets": [
        {"properties": {"sheetId": 0, "title": "Sheet1", "gridProperties": {"rowCount": 1000, "columnCount": 26}}},
        {"properties": {"sheetId": 5, "title": "worker-a", "gridProperties": {"rowCount": 100, "columnCount": 26}}},
    ]}
    spreadsheets.batchUpdate.return_value.execute.return_value = {
        "replies": [{"addSheet": {"properties": {"sheetId": 9}}}]}
    client, patch = client_with(spreadsheets)
    with patch:
        client.ensure_tab("worker-b", rows=200)   # missing: added
        client.ensure_tab("worker-a", rows=200)   # too small: grown
        client.ensure_tab("Sheet1", rows=200)     # big enough: left alone
    requests = [c.kwargs["body"]["requests"][0] for c in spreadsheets.batchUpdate.call_args_list]
    assert len(requests) == 2
    assert requests[0]["addSheet"]["properties"]["title"] == "worker-b"
    assert requests[1]["updateSheetProperties"]["properties"] == {
        "sheetId": 5, "gridProperties": {"rowCount": 200, "columnCount": 26,
                                         "frozenRowCount": 0, "frozenColumnCount": 0}}


def test_ensure_tab_freezes_the_header_of_an_existing_tab():
    spreadsheets = mock.MagicMock()
    spreadsheets.get.return_value.execute.return_value = {"sheets": [
        {"properties": {"sheetId": 5, "title": "worker-a", "gridProperties": {"rowCount": 201, "columnCount": 20}}}]}
    client, patch = client_with(spreadsheets)
    with patch:
        client.ensure_tab("worker-a", rows=201, columns=20, frozen_rows=1, frozen_columns=1)
    grid = spreadsheets.batchUpdate.call_args.kwargs["body"]["requests"][0]["updateSheetProperties"]["properties"]["gridProperties"]
    assert grid["frozenRowCount"] == 1 and grid["frozenColumnCount"] == 1


def test_ranges_quote_the_tab_name():
    spreadsheets = mock.MagicMock()
    client, patch = client_with(spreadsheets)
    from google_sheets.client import a1_range
    with patch:
        client.write(a1_range("worker-a", "A1:S200"), [["x"]])
    assert spreadsheets.values.return_value.update.call_args.kwargs["range"] == "'worker-a'!A1:S200"
