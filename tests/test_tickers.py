"""The NASDAQ ticker list and combining ticker sources."""
import pytest

import app.tickers as tickers_module
from app.config import Settings
from app.quotes import bare_symbol
from app.tickers import nasdaq_tickers, parse_nasdaq_listed, refresh_nasdaq, tickers_to_collect

HEADER = "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares"
FOOTER = "File Creation Time: 1130202608:01|||||||"


def listing(*rows):
    return "\n".join([HEADER, *rows, FOOTER]) + "\n"


SAMPLE = listing(
    "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N",
    "QQQ|Invesco QQQ Trust, Series 1|G|N|N|100|Y|N",
    "AACIU|Armada Acquisition Corp. III - Units|G|N|N|100|N|N",
    "AACIW|Armada Acquisition Corp. III - Warrant|G|N|N|100|N|N",
    "ABCR|Something Corp - Rights|G|N|N|100|N|N",
    "UNTD|United Unity Holdings - Common Stock|G|N|N|100|N|N",
    "ZXYZ.A|Nasdaq Symbology Test Common Stock|Q|Y|N|100|N|N",
)


def big_listing(count=1200, prefix="S"):
    return listing(*(f"{prefix}{i:04d}|Company {i} - Common Stock|Q|N|N|100|N|N" for i in range(count)))


def test_parse_keeps_shares_and_etfs_only():
    assert [s["symbol"] for s in parse_nasdaq_listed(SAMPLE)] == ["AAPL", "QQQ", "UNTD"]


def test_parse_can_leave_out_etfs():
    assert [s["symbol"] for s in parse_nasdaq_listed(SAMPLE, include_etfs=False)] == ["AAPL", "UNTD"]


def test_parse_rejects_something_else():
    with pytest.raises(ValueError):
        parse_nasdaq_listed("<html>Service unavailable</html>")


def test_bare_symbol():
    assert [bare_symbol(t) for t in ("NASDAQ:AAPL", "aapl", "INDEXSP:.INX", "BRK.B")] == \
           ["AAPL", "AAPL", ".INX", "BRK.B"]


def test_refresh_stores_the_list_and_retires_symbols_that_left(clean_db, monkeypatch):
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed", lambda: big_listing(1200))
    assert refresh_nasdaq(clean_db, include_etfs=True) == 1200
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed", lambda: big_listing(1100))
    refresh_nasdaq(clean_db, include_etfs=True)
    stored = nasdaq_tickers(clean_db, include_etfs=True)
    assert len(stored) == 1100 and stored[0] == "NASDAQ:S0000"
    assert "NASDAQ:S1150" not in stored  # delisted: kept in the table, but inactive


def test_truncated_download_keeps_the_previous_list(clean_db, monkeypatch):
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed", lambda: big_listing(1200))
    refresh_nasdaq(clean_db, include_etfs=True)
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed", lambda: big_listing(10))
    with pytest.raises(ValueError):
        refresh_nasdaq(clean_db, include_etfs=True)
    assert len(nasdaq_tickers(clean_db, include_etfs=True)) == 1200


def test_failed_download_falls_back_to_the_stored_list(clean_db, monkeypatch, tickers_file):
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed", lambda: big_listing(1200))
    settings = Settings(ticker_sources=("nasdaq",), tickers_file=tickers_file("AAPL"))
    assert len(tickers_to_collect(settings, clean_db)) == 1200

    def offline():
        raise OSError("network unreachable")
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed", offline)
    assert len(tickers_to_collect(settings, clean_db)) == 1200


def test_file_and_nasdaq_combined_without_duplicates(clean_db, monkeypatch, tickers_file):
    monkeypatch.setattr(tickers_module, "download_nasdaq_listed",
                        lambda: big_listing(1200, prefix="A") .replace("A0001|", "AAPL|"))
    settings = Settings(ticker_sources=("file", "nasdaq"), tickers_file=tickers_file("AAPL", "BRK.B"))
    tickers = tickers_to_collect(settings, clean_db)
    assert tickers[:2] == ["AAPL", "BRK.B"]       # the file's entries come first and win
    assert "NASDAQ:AAPL" not in tickers           # same symbol from NASDAQ isn't repeated
    assert len(tickers) == 2 + 1199
