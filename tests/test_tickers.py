"""Exchange ticker lists and combining ticker sources."""
import pytest

import app.tickers as tickers_module
from app.config import Settings
from app.quotes import bare_symbol
from app.tickers import parse_nasdaq_listed, parse_other_listed, refresh, stored_tickers, tickers_to_collect

NASDAQ_HEADER = "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares"
OTHER_HEADER = "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
FOOTER = "File Creation Time: 1130202608:01|||||||"


def listing(header, *rows):
    return "\n".join([header, *rows, FOOTER]) + "\n"


NASDAQ_SAMPLE = listing(
    NASDAQ_HEADER,
    "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N",
    "QQQ|Invesco QQQ Trust, Series 1|G|N|N|100|Y|N",
    "AACIU|Armada Acquisition Corp. III - Units|G|N|N|100|N|N",
    "AACIW|Armada Acquisition Corp. III - Warrant|G|N|N|100|N|N",
    "ABCR|Something Corp - Rights|G|N|N|100|N|N",
    "UNTD|United Unity Holdings - Common Stock|G|N|N|100|N|N",
    "ZXYZ.A|Nasdaq Symbology Test Common Stock|Q|Y|N|100|N|N",
)

OTHER_SAMPLE = listing(
    OTHER_HEADER,
    "A|Agilent Technologies, Inc. Common Stock|N|A|N|100|N|A",
    "REED|Reeds, Inc. Common Stock|A|REED|N|100|N|REED",
    "SPY|SPDR S&P 500 ETF Trust|P|SPY|Y|100|N|SPY",
    "APXM|Some Cboe ETF|Z|APXM|Y|100|N|APXM",
    "IEXX|Some IEX Stock|V|IEXX|N|100|N|IEXX",
    "BRK.B|Berkshire Hathaway Inc. Class B|N|BRK.B|N|100|N|BRK.B",
    "ABR$D|Arbor Realty Trust 6.375% Series D Preferred|N|ABRpD|N|100|N|ABR-D",
    "BEP|Brookfield Renewable Partners L.P. Limited Partnership Units|N|BEP|N|100|N|BEP",
    "AAC.U|Ares Acquisition Corporation III Units, each consisting of|N|AAC.U|N|100|N|AAC=",
    "AAC.W|Ares Acquisition Corporation III Redeemable warrants|N|AAC.WS|N|100|N|AAC+",
    "AIIA.R|AI Infrastructure Acquisition Corp. Rights|N|AIIAr|N|100|N|AIIA^",
    "NTEST|NYSE Test Stock|N|NTEST|N|100|Y|NTEST",
)


def big_listing(count=1200, prefix="S"):
    return listing(NASDAQ_HEADER,
                   *(f"{prefix}{i:04d}|Company {i} - Common Stock|Q|N|N|100|N|N" for i in range(count)))


def big_other_listing(count=1200):
    return listing(OTHER_HEADER, *(f"O{i:04d}|Other {i} Common Stock|N|O{i:04d}|N|100|N|O{i:04d}" for i in range(count)))


def downloads(monkeypatch, **texts):
    """Serve each source's download from `texts`; a source that's missing fails like a network error."""
    def download(source, timeout=60):
        if source not in texts:
            raise OSError("network unreachable")
        return texts[source]
    monkeypatch.setattr(tickers_module, "download", download)


# --- Parsing -------------------------------------------------------------------------------

def test_nasdaq_keeps_shares_and_etfs_only():
    assert [s["symbol"] for s in parse_nasdaq_listed(NASDAQ_SAMPLE)] == ["AAPL", "QQQ", "UNTD"]
    assert {s["exchange"] for s in parse_nasdaq_listed(NASDAQ_SAMPLE)} == {"NASDAQ"}


def test_nasdaq_can_leave_out_etfs():
    assert [s["symbol"] for s in parse_nasdaq_listed(NASDAQ_SAMPLE, include_etfs=False)] == ["AAPL", "UNTD"]


def test_other_exchanges_get_googles_prefixes_and_formats():
    parsed = {s["symbol"]: s["exchange"] for s in parse_other_listed(OTHER_SAMPLE)}
    assert parsed == {
        "A": "NYSE", "REED": "NYSEAMERICAN", "SPY": "NYSEARCA", "APXM": "BATS",
        "IEXX": None,            # smaller exchange: no prefix
        "BRK.B": "NYSE",         # class shares as written
        "ABR-D": None,           # preferred: ABR$D -> ABR-D, without prefix
        "BEP": "NYSE",           # a partnership's "Units" are ordinary shares
    }                            # AAC.U, AAC.W, AIIA.R and the test issue are left out


def test_other_can_leave_out_etfs():
    symbols = [s["symbol"] for s in parse_other_listed(OTHER_SAMPLE, include_etfs=False)]
    assert "SPY" not in symbols and "APXM" not in symbols and "A" in symbols


def test_parsers_reject_something_else():
    with pytest.raises(ValueError):
        parse_nasdaq_listed("<html>Service unavailable</html>")
    with pytest.raises(ValueError):
        parse_other_listed(NASDAQ_SAMPLE)  # the wrong file


def test_bare_symbol():
    assert [bare_symbol(t) for t in ("NASDAQ:AAPL", "aapl", "INDEXSP:.INX", "BRK.B", "ABR-D")] == \
           ["AAPL", "AAPL", ".INX", "BRK.B", "ABR-D"]


# --- Storing and combining ---------------------------------------------------------------------

def test_refresh_stores_the_list_and_retires_symbols_that_left(clean_db, monkeypatch):
    downloads(monkeypatch, nasdaq=big_listing(1200))
    assert refresh(clean_db, "nasdaq", include_etfs=True) == 1200
    downloads(monkeypatch, nasdaq=big_listing(1100))
    refresh(clean_db, "nasdaq", include_etfs=True)
    stored = stored_tickers(clean_db, "nasdaq", include_etfs=True)
    assert len(stored) == 1100 and stored[0] == "NASDAQ:S0000"
    assert "NASDAQ:S1150" not in stored  # delisted: kept in the table, but inactive


def test_truncated_download_keeps_the_previous_list(clean_db, monkeypatch):
    downloads(monkeypatch, nasdaq=big_listing(1200))
    refresh(clean_db, "nasdaq", include_etfs=True)
    downloads(monkeypatch, nasdaq=big_listing(10))
    with pytest.raises(ValueError):
        refresh(clean_db, "nasdaq", include_etfs=True)
    assert len(stored_tickers(clean_db, "nasdaq", include_etfs=True)) == 1200


def test_failed_download_falls_back_to_the_stored_list(clean_db, monkeypatch, tickers_file):
    settings = Settings(ticker_sources=("nasdaq",), tickers_file=tickers_file("AAPL"))
    downloads(monkeypatch, nasdaq=big_listing(1200))
    assert len(tickers_to_collect(settings, clean_db)) == 1200
    downloads(monkeypatch)  # offline
    assert len(tickers_to_collect(settings, clean_db)) == 1200


def test_all_sources_combined_without_duplicates(clean_db, monkeypatch, tickers_file):
    other = big_other_listing(1200).replace("O0001|Other 1 Common Stock|N|O0001|N|100|N|O0001",
                                            "AAPL|Apple listed elsewhere|N|AAPL|N|100|N|AAPL")
    downloads(monkeypatch, nasdaq=big_listing(1200).replace("S0001|", "AAPL|"), other=other)
    settings = Settings(ticker_sources=("nasdaq", "other", "file"), tickers_file=tickers_file("AAPL", "BRK.B"))
    tickers = tickers_to_collect(settings, clean_db)
    assert tickers[:2] == ["AAPL", "BRK.B"]   # the file comes first and wins, whatever the order
    assert "NASDAQ:AAPL" not in tickers and "NYSE:AAPL" not in tickers
    assert "NYSE:O0000" in tickers and "NASDAQ:S0000" in tickers
    assert len(tickers) == 2 + 1199 + 1199


def test_one_source_failing_doesnt_stop_the_others(clean_db, monkeypatch, tickers_file):
    downloads(monkeypatch, other=big_other_listing(1200))  # nasdaq unreachable, never stored
    settings = Settings(ticker_sources=("nasdaq", "other"), tickers_file=tickers_file("AAPL"))
    assert len(tickers_to_collect(settings, clean_db)) == 1200
