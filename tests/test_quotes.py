"""Parsing and validation; no database or Google needed."""
from datetime import datetime
from decimal import Decimal

import pytest

from app.collector import column_letter
from app.quotes import ATTRIBUTE_NAMES, is_valid_ticker, load_tickers, parse_row, parse_value


@pytest.mark.parametrize("ticker", ["AAPL", "NASDAQ:GOOG", "BRK.B", "BRK-B", ".DJI", "CURRENCY:EURUSD", "INDEXSP:.INX"])
def test_valid_tickers(ticker):
    assert is_valid_ticker(ticker)


@pytest.mark.parametrize("ticker", ['X,"=IMPORTDATA(1)"', "A=B", "A B", 'A"B', "", "A" * 31])
def test_tickers_that_could_change_a_formula_are_rejected(ticker):
    assert not is_valid_ticker(ticker)


def test_parse_value_types():
    assert parse_value("decimal", 227.82) == Decimal("227.82")
    assert parse_value("int", 62567743.0) == 62567743
    assert parse_value("text", "USD") == "USD"
    assert parse_value("timestamp", 46353 + 2 / 3) == datetime(2026, 11, 27, 16, 0, 0)


def test_timestamps_round_to_the_nearest_second():
    # Sheets stores times as fractions of a day, so 16:00 can come back a hair early.
    assert parse_value("timestamp", 46353 + 2 / 3 - 1e-9) == datetime(2026, 11, 27, 16, 0, 0)


@pytest.mark.parametrize("cell", ["#N/A", "Loading...", "", None, True])
def test_error_and_empty_cells_become_none(cell):
    assert parse_value("decimal", cell) is None
    assert parse_value("text", "#N/A") is None


def test_short_rows_are_padded():
    # Google drops trailing empty cells, so a row can be shorter than the attribute list.
    parsed = parse_row([1.5])
    assert parsed["price"] == Decimal("1.5")
    assert all(parsed[name] is None for name in ATTRIBUTE_NAMES[1:])


def test_load_tickers_skips_comments_and_duplicates(tickers_file):
    path = tickers_file("# header", "AAPL", "", "NASDAQ:GOOG  # inline", "AAPL")
    assert load_tickers(path) == ["AAPL", "NASDAQ:GOOG"]


def test_load_tickers_rejects_bad_symbols(tickers_file):
    with pytest.raises(ValueError, match=":2: invalid ticker"):
        load_tickers(tickers_file("AAPL", "BAD,SYMBOL"))


def test_column_letters():
    assert [column_letter(n) for n in (1, 19, 26, 27, 52)] == ["A", "S", "Z", "AA", "AZ"]
