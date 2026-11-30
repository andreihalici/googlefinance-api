"""Batch and history collection against the fake spreadsheet; no database needed."""
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.collector import CalculationTimeout, UnknownTicker, collect_batch, collect_history
from tests.fakes import FakeSheets


def test_batch_waits_for_loading_and_parses_values():
    sheets = FakeSheets(loading_reads=2)
    spreadsheet_id = sheets.create_spreadsheet("t")
    quotes = collect_batch(sheets, spreadsheet_id, ["AAPL", "MSFT"], batch_size=5, timeout=10)

    assert sheets.sheets[spreadsheet_id]["reads"] == 3
    aapl = quotes["AAPL"]
    assert aapl["price"] == Decimal("291.25")
    assert aapl["volume"] == 292
    assert aapl["tradetime"] == datetime(2026, 11, 27, 16, 0)
    assert aapl["currency"] == "USD"
    assert aapl["beta"] is None


def test_batch_pads_unused_rows_so_old_results_are_cleared():
    sheets = FakeSheets(loading_reads=0)
    spreadsheet_id = sheets.create_spreadsheet("t")
    collect_batch(sheets, spreadsheet_id, ["AAPL"], batch_size=4, timeout=10)
    cells = sheets.sheets[spreadsheet_id]["cells"]
    assert len(cells) == 4 and cells[1:] == [[""] * 19] * 3


def test_batch_skips_tickers_google_does_not_know():
    sheets = FakeSheets(loading_reads=0)
    quotes = collect_batch(sheets, sheets.create_spreadsheet("t"), ["BAD1", "AAPL"], batch_size=5, timeout=10)
    assert list(quotes) == ["AAPL"]


def test_batch_times_out_if_values_keep_loading():
    sheets = FakeSheets(loading_reads=10**6)
    with pytest.raises(CalculationTimeout):
        collect_batch(sheets, sheets.create_spreadsheet("t"), ["AAPL"], batch_size=5, timeout=0)


def test_batch_rejects_unsafe_tickers_before_writing():
    sheets = FakeSheets()
    with pytest.raises(ValueError):
        collect_batch(sheets, sheets.create_spreadsheet("t"), ['X,"=1"'], batch_size=5, timeout=10)


def test_history_returns_typed_rows_and_deletes_its_spreadsheet():
    sheets = FakeSheets(loading_reads=1)
    history = collect_history(sheets, "AAPL", timeout=10)
    assert history[0] == {"date": date(2026, 11, 25), "open": 10.5, "high": 11, "low": 10,
                          "close": 10.75, "volume": 1234567}
    assert len(history) == 2
    assert not sheets.sheets and len(sheets.deleted) == 1


def test_history_unknown_ticker_still_deletes_its_spreadsheet():
    sheets = FakeSheets(loading_reads=0)
    with pytest.raises(UnknownTicker):
        collect_history(sheets, "BADX", timeout=10)
    assert not sheets.sheets
