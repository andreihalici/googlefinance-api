"""Real calls to Google. Skipped unless GOOGLE_LIVE_TESTS=1.

Needs the same setup as the app (see docs/testing.md):
GOOGLE_APPLICATION_CREDENTIALS and GOOGLE_SPREADSHEET_ID, with the spreadsheet
shared with the service account as Editor. Uses about 10 Google API calls, and
removes every tab it adds.
"""
import os
from datetime import date
from decimal import Decimal

import pytest

from app.collector import BATCH_COLUMNS, batch_tab_rows, collect_batch, collect_history
from app.config import Settings
from app.runtime import sheets_client

pytestmark = pytest.mark.skipif(os.environ.get("GOOGLE_LIVE_TESTS") != "1",
                                reason="set GOOGLE_LIVE_TESTS=1 to call Google")


@pytest.fixture
def google(clean_db):
    return sheets_client(Settings(), clean_db)  # also checks the key and access to the spreadsheet


def test_batch_of_real_quotes(google):
    tab = "live-test"
    google.ensure_tab(tab, rows=batch_tab_rows(5), columns=BATCH_COLUMNS)
    try:
        quotes = collect_batch(google, tab, ["AAPL", "MSFT", "BADTICKER123"], batch_size=5, timeout=120)
    finally:
        google.delete_tab(google.list_tabs()[tab]["sheet_id"])
    assert set(quotes) == {"AAPL", "MSFT"}
    assert isinstance(quotes["AAPL"]["price"], Decimal) and quotes["AAPL"]["price"] > 0
    assert quotes["AAPL"]["currency"] == "USD"


def test_real_history(google):
    history = collect_history(google, "AAPL", timeout=120)
    assert len(history) > 1000
    assert history[-1]["date"] > date(2026, 1, 1)
    assert history[-1]["close"] > 0
    assert not [t for t in google.list_tabs() if t.startswith("history-")]  # cleaned up
