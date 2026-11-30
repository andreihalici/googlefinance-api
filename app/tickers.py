"""Which tickers to collect: config/tickers.txt and/or every NASDAQ-listed security.

The NASDAQ list comes from Nasdaq's official symbol directory, which Nasdaq
updates every trading day. It is downloaded before each run and kept in the
`tickers` table, so if a download fails the previous list is used.
"""
import logging
import re
import urllib.request

from app.quotes import bare_symbol, is_valid_ticker, load_tickers

log = logging.getLogger(__name__)

NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
# Warrants, units and rights mostly have no data in Google Finance.
_NOT_A_SHARE = re.compile(r" - (Warrants?|Units?|Rights?)\b", re.IGNORECASE)


def parse_nasdaq_listed(text: str, include_etfs: bool = True) -> list[dict]:
    """Securities in Nasdaq's nasdaqlisted.txt, without test issues, warrants, units and rights."""
    lines = text.splitlines()
    if not lines or not lines[0].startswith("Symbol|Security Name|"):
        raise ValueError("not a Nasdaq symbol directory file")
    columns = lines[0].split("|")
    securities = []
    for line in lines[1:]:
        if not line or line.startswith("File Creation Time"):
            continue
        row = dict(zip(columns, line.split("|")))
        symbol, name = row.get("Symbol", ""), row.get("Security Name", "")
        is_etf = row.get("ETF") == "Y"
        if row.get("Test Issue") == "Y" or _NOT_A_SHARE.search(name) or (is_etf and not include_etfs):
            continue
        if not is_valid_ticker(symbol):
            log.warning("Skipping NASDAQ symbol %r: not a valid ticker", symbol)
            continue
        securities.append({"symbol": symbol, "name": name, "is_etf": is_etf})
    return securities


def download_nasdaq_listed(timeout: float = 60) -> str:
    request = urllib.request.Request(NASDAQ_LISTED_URL, headers={"User-Agent": "googlefinance-api"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def refresh_nasdaq(pool, include_etfs: bool) -> int:
    """Download the NASDAQ list and store it. Returns how many securities are active."""
    securities = parse_nasdaq_listed(download_nasdaq_listed(), include_etfs)
    if len(securities) < 1000:  # a broken or truncated download; keep the previous list
        raise ValueError(f"NASDAQ list has only {len(securities)} securities")
    with pool.connection() as conn, conn.transaction():
        conn.execute("UPDATE tickers SET active = false WHERE source = 'nasdaq'")
        with conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO tickers (source, symbol, name, is_etf, active, updated_at)
                VALUES ('nasdaq', %(symbol)s, %(name)s, %(is_etf)s, true, now())
                ON CONFLICT (source, symbol) DO UPDATE
                SET name = EXCLUDED.name, is_etf = EXCLUDED.is_etf, active = true, updated_at = now()
            """, securities)
    return len(securities)


def nasdaq_tickers(pool, include_etfs: bool) -> list[str]:
    """The stored NASDAQ list, as Google Finance symbols (NASDAQ:AAPL)."""
    with pool.connection() as conn:
        rows = conn.execute("""
            SELECT symbol FROM tickers
            WHERE source = 'nasdaq' AND active AND (%s OR NOT is_etf)
            ORDER BY symbol
        """, (include_etfs,)).fetchall()
    return [f"NASDAQ:{row['symbol']}" for row in rows]


def tickers_to_collect(settings, pool) -> list[str]:
    """Every ticker for the next run, once each.

    Tickers from the file come first, so a symbol listed there (with or without
    an exchange prefix) wins over the same symbol from NASDAQ.
    """
    tickers = []
    if "file" in settings.ticker_sources:
        tickers += load_tickers(settings.tickers_file)
    if "nasdaq" in settings.ticker_sources:
        try:
            count = refresh_nasdaq(pool, settings.nasdaq_include_etfs)
            log.info("NASDAQ list refreshed: %d securities", count)
        except Exception:
            log.error("Could not refresh the NASDAQ list; using the previous one", exc_info=True)
        tickers += nasdaq_tickers(pool, settings.nasdaq_include_etfs)
    unknown = set(settings.ticker_sources) - {"file", "nasdaq"}
    if unknown:
        log.warning("Unknown TICKER_SOURCES %s ignored", sorted(unknown))

    unique, seen = [], set()
    for ticker in tickers:
        if bare_symbol(ticker) not in seen:
            seen.add(bare_symbol(ticker))
            unique.append(ticker)
    return unique
