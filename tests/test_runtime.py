"""Startup checks and the Drive folder setup."""
import threading

import pytest

from app import db
from app.config import Settings
from app.runtime import FOLDER_STATE_KEY, GoogleNotConfigured, resolve_drive_folder, sheets_client
from tests.fakes import FakeSheets

ME = ("me@example.com",)


# --- Checks that fail before any database or Google call ---------------------------

def test_missing_key_file(tmp_path):
    with pytest.raises(GoogleNotConfigured, match="not found"):
        sheets_client(Settings(google_credentials_file=tmp_path / "missing.json"), pool=None)


def test_key_path_that_is_a_directory(tmp_path):
    # Container runtimes may create an empty directory when the file to mount is missing.
    (tmp_path / "service-account.json").mkdir()
    with pytest.raises(GoogleNotConfigured, match="is a directory"):
        sheets_client(Settings(google_credentials_file=tmp_path / "service-account.json"), pool=None)


def test_needs_someone_to_share_the_folder_with(tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    with pytest.raises(GoogleNotConfigured, match="GOOGLE_DRIVE_SHARE_WITH"):
        sheets_client(Settings(google_credentials_file=key, google_drive_folder_id=None,
                               google_drive_share_with=()), pool=None)


def test_invalid_key_file(tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    with pytest.raises(GoogleNotConfigured, match="not a valid service account key"):
        sheets_client(Settings(google_credentials_file=key, google_drive_share_with=ME), pool=None)


# --- Finding or creating the folder ---------------------------------------------------

def drive_settings(**overrides):
    return Settings(**{"google_drive_folder_id": None, "google_drive_share_with": ME, **overrides})


def test_first_start_creates_and_shares_the_folder(clean_db):
    drive = FakeSheets()
    folder_id = resolve_drive_folder(drive, clean_db, drive_settings())
    folder = drive.folders[folder_id]
    assert folder["name"] == "googlefinance-api" and folder["owned"]
    assert folder["shared_with"] == {"me@example.com"}
    assert drive.folder_id == folder_id
    assert db.get_state(clean_db, FOLDER_STATE_KEY) == folder_id


def test_containers_starting_together_create_one_folder(clean_db):
    drive = FakeSheets()  # one Drive, seen by every container
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        resolve_drive_folder(drive, clean_db, drive_settings()))) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    owned = [fid for fid, f in drive.folders.items() if f["owned"]]
    assert len(owned) == 1 and set(results) == set(owned)


def test_later_starts_reuse_the_folder(clean_db):
    drive = FakeSheets()
    first = resolve_drive_folder(drive, clean_db, drive_settings())
    assert resolve_drive_folder(drive, clean_db, drive_settings()) == first
    assert len([f for f in drive.folders.values() if f["owned"]]) == 1


def test_existing_folder_with_the_name_is_reused(clean_db):
    # e.g. the database was reset, but the folder from an earlier setup is still in Drive
    drive = FakeSheets()
    drive.folders["old"] = {"name": "googlefinance-api", "owned": True, "shared_with": set()}
    assert resolve_drive_folder(drive, clean_db, drive_settings()) == "old"


def test_deleted_folder_is_replaced(clean_db):
    drive = FakeSheets()
    first = resolve_drive_folder(drive, clean_db, drive_settings())
    del drive.folders[first]  # someone deleted it in Drive
    second = resolve_drive_folder(drive, clean_db, drive_settings())
    assert second != first and second in drive.folders
    assert db.get_state(clean_db, FOLDER_STATE_KEY) == second


def test_new_people_are_added_to_the_share(clean_db):
    drive = FakeSheets()
    folder_id = resolve_drive_folder(drive, clean_db, drive_settings())
    resolve_drive_folder(drive, clean_db, drive_settings(google_drive_share_with=ME + ("Teammate@Example.com",)))
    assert drive.folders[folder_id]["shared_with"] == {"me@example.com", "teammate@example.com"}


def test_configured_folder_id_is_used_as_is(clean_db):
    drive = FakeSheets()
    assert resolve_drive_folder(drive, clean_db, drive_settings(google_drive_folder_id="test-folder")) == "test-folder"
    assert not [f for f in drive.folders.values() if f["owned"]]  # nothing created


def test_configured_folder_id_that_is_missing(clean_db):
    with pytest.raises(ValueError, match="not found"):
        resolve_drive_folder(FakeSheets(), clean_db, drive_settings(google_drive_folder_id="nope"))


# --- The real client's Drive calls (Google mocked) --------------------------------------

def test_client_folder_calls():
    from unittest import mock
    from google_sheets.client import SheetsClient

    client = SheetsClient(credentials=None)
    drive = mock.MagicMock()
    files, permissions = drive.files.return_value, drive.permissions.return_value
    files.list.return_value.execute.return_value = {"files": [{"id": "f1"}]}
    files.create.return_value.execute.return_value = {"id": "new"}
    permissions.list.return_value.execute.return_value = {"permissions": [{"emailAddress": "Me@Example.com"}]}

    with mock.patch.object(client, "_drive", return_value=drive):
        assert client.find_own_folder("it's mine") == "f1"
        assert client.create_folder("googlefinance-api") == "new"
        assert client.share_folder("new", ["me@example.com", "teammate@example.com"]) == ["teammate@example.com"]

    query = files.list.call_args.kwargs["q"]
    assert "name = 'it\\'s mine'" in query and "'me' in owners" in query and "trashed = false" in query
    assert files.create.call_args.kwargs["body"]["mimeType"] == "application/vnd.google-apps.folder"
    permissions.create.assert_called_once()  # only the person without access is added
    assert permissions.create.call_args.kwargs["body"] == {
        "type": "user", "role": "writer", "emailAddress": "teammate@example.com"}
