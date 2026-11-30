"""Startup checks for the Google setup; they fail before any database or Google call."""
import pytest

from app.config import Settings
from app.runtime import GoogleNotConfigured, sheets_client


def test_missing_key_file(tmp_path):
    with pytest.raises(GoogleNotConfigured, match="not found"):
        sheets_client(Settings(google_credentials_file=tmp_path / "missing.json"), pool=None)


def test_key_path_that_is_a_directory(tmp_path):
    # Container runtimes may create an empty directory when the file to mount is missing.
    (tmp_path / "service-account.json").mkdir()
    with pytest.raises(GoogleNotConfigured, match="is a directory"):
        sheets_client(Settings(google_credentials_file=tmp_path / "service-account.json"), pool=None)


def test_drive_folder_is_required(tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    with pytest.raises(GoogleNotConfigured, match="GOOGLE_DRIVE_FOLDER_ID"):
        sheets_client(Settings(google_credentials_file=key, google_drive_folder_id=None), pool=None)


def test_invalid_key_file(tmp_path):
    key = tmp_path / "key.json"
    key.write_text("{}")
    with pytest.raises(GoogleNotConfigured, match="not a valid service account key"):
        sheets_client(Settings(google_credentials_file=key, google_drive_folder_id="folder"), pool=None)
