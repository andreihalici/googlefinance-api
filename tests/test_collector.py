"""Batch and history collection against the fake spreadsheet; no database needed."""
import time
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.collector import (CalculationTimeout, GoogleThrottled, UnknownTicker, collect_batch,
                           collect_history, delete_stale_history_tabs)
from tests.fakes import FakeSheets


@pytest.fixture
def sheets():
    fake = FakeSheets(loading_reads=0)
    fake.add_tab("worker-test", rows=10)
    return fake


def test_batch_waits_for_loading_and_parses_values(sheets):
    sheets.loading_reads = 2
    quotes = collect_batch(sheets, "worker-test", ["AAPL", "MSFT"], batch_size=5, timeout=10)

    assert sheets.tabs["worker-test"]["reads"] == 3
    aapl = quotes["AAPL"]
    assert aapl["price"] == Decimal("291.25")
    assert aapl["volume"] == 292
    assert aapl["tradetime"] == datetime(2026, 11, 27, 16, 0)
    assert aapl["currency"] == "USD"
    assert aapl["beta"] is None


def test_batch_tab_has_a_header_and_a_ticker_column(sheets):
    collect_batch(sheets, "worker-test", ["AAPL", "NASDAQ:GOOG"], batch_size=4, timeout=10)
    cells = sheets.tabs["worker-test"]["cells"]
    assert cells[0][:3] == ["ticker", "price", "priceopen"] and len(cells[0]) == 20
    assert cells[1][:2] == ["'AAPL", '=GOOGLEFINANCE("AAPL", "price")']
    assert cells[2][0] == "'NASDAQ:GOOG"


def test_batch_pads_unused_rows_so_old_results_are_cleared(sheets):
    collect_batch(sheets, "worker-test", ["AAPL"], batch_size=4, timeout=10)
    cells = sheets.tabs["worker-test"]["cells"]
    assert len(cells) == 5 and cells[2:] == [[""] * 20] * 3  # header + 1 ticker + 3 blank


def test_batch_skips_tickers_google_does_not_know(sheets):
    quotes = collect_batch(sheets, "worker-test", ["BAD1", "AAPL"], batch_size=5, timeout=10)
    assert list(quotes) == ["AAPL"]


def test_batch_only_touches_its_own_tab(sheets):
    collect_batch(sheets, "worker-test", ["AAPL"], batch_size=5, timeout=10)
    assert sheets.tabs["Sheet1"]["cells"] == []


def test_batch_times_out_if_values_keep_loading(sheets):
    sheets.loading_reads = 10**6
    with pytest.raises(CalculationTimeout):
        collect_batch(sheets, "worker-test", ["AAPL"], batch_size=5, timeout=0)


def test_batch_rejects_unsafe_tickers_before_writing(sheets):
    with pytest.raises(ValueError):
        collect_batch(sheets, "worker-test", ['X,"=1"'], batch_size=5, timeout=10)


def test_history_returns_typed_rows_and_deletes_its_tab():
    sheets = FakeSheets(loading_reads=1)
    history = collect_history(sheets, "NASDAQ:AAPL", timeout=10)
    assert history[0] == {"date": date(2026, 11, 25), "open": 10.5, "high": 11, "low": 10,
                          "close": 10.75, "volume": 1234567}
    assert len(history) == 2
    assert list(sheets.tabs) == ["Sheet1"]  # the temporary tab is gone
    assert sheets.deleted_tabs[0].startswith("history-NASDAQ_AAPL-")


def test_history_unknown_ticker_still_deletes_its_tab():
    sheets = FakeSheets(loading_reads=0)
    with pytest.raises(UnknownTicker):
        collect_history(sheets, "BADX", timeout=10)
    assert list(sheets.tabs) == ["Sheet1"]


def test_stale_history_tabs_are_removed_and_others_kept():
    sheets = FakeSheets()
    old, recent = int(time.time()) - 7200, int(time.time())
    for title in (f"history-AAPL-{old}-abc123", f"history-MSFT-{recent}-def456", "worker-1a2b3c", "My notes"):
        sheets.add_tab(title, rows=10)
    assert delete_stale_history_tabs(sheets, older_than_seconds=3600) == 1
    assert sorted(sheets.tabs) == sorted(["Sheet1", f"history-MSFT-{recent}-def456", "worker-1a2b3c", "My notes"])


def test_prefixed_tickers_are_saved_under_their_plain_symbol(sheets):
    quotes = collect_batch(sheets, "worker-test", ["NASDAQ:AAPL", "MSFT"], batch_size=5, timeout=10)
    assert sorted(quotes) == ["AAPL", "MSFT"]


def test_mostly_empty_batch_is_reported_as_throttled():
    sheets = FakeSheets(loading_reads=0)
    sheets.add_tab("worker-test", rows=40)
    sheets.throttled = True
    with pytest.raises(GoogleThrottled, match="30 of 30"):
        collect_batch(sheets, "worker-test", [f"T{i:02d}" for i in range(30)], batch_size=30, timeout=10)


def test_quotes_without_a_price_are_not_stored(sheets):
    # e.g. only the currency came back: not a usable quote
    sheets.throttled = True
    assert collect_batch(sheets, "worker-test", ["AAPL"], batch_size=5, timeout=10) == {}  # too small to call it throttling
