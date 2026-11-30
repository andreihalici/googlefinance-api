"""Which tickers to collect: config/tickers.txt plus exchange lists.

Sources (TICKER_SOURCES):
- file:   config/tickers.txt
- nasdaq: every security listed on NASDAQ (Nasdaq's nasdaqlisted.txt)
- other:  every security listed on the other US exchanges: NYSE, NYSE
          American, NYSE Arca, Cboe BZX and a few smaller ones (Nasdaq's
          otherlisted.txt)

Nasdaq updates both directory files every trading day. They are downloaded
before each run and kept in the `tickers` table, so if a download fails the
previous list is used.

Symbols are converted to the formats GOOGLEFINANCE() accepts, which were
checked against Google: exchange prefixes NASDAQ, NYSE, NYSEAMERICAN,
NYSEARCA and BATS (Cboe BZX); class shares as written (WSO.B); preferred
shares as base-series (ABR$D -> ABR-D).
"""
import logging
import re
import urllib.request

from app.quotes import bare_symbol, is_valid_ticker, load_tickers

log = logging.getLogger(__name__)

DIRECTORY_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/{}"
SOURCES = {"nasdaq": "nasdaqlisted.txt", "other": "otherlisted.txt"}
MIN_SECURITIES = 1000  # fewer means a broken or truncated download

# otherlisted.txt exchange codes -> Google Finance prefixes (verified). Securities
# on the few smaller exchanges get no prefix, which Google also accepts.
GOOGLE_EXCHANGES = {"N": "NYSE", "A": "NYSEAMERICAN", "P": "NYSEARCA", "Z": "BATS"}

# Warrants, units and rights mostly have no data in Google Finance. NASDAQ's file
# names them ("... - Warrant"); the other file marks them by symbol suffix, since
# its names also say "Units" for ordinary limited partnerships.
_NASDAQ_NOT_A_SHARE = re.compile(r" - (Warrants?|Units?|Rights?)\b", re.IGNORECASE)
_OTHER_NOT_A_SHARE = re.compile(r"\.(W|WS|U|R)$")


def _rows(text: str, first_column: str):
    lines = text.splitlines()
    if not lines or not lines[0].startswith(first_column + "|"):
        raise ValueError("not a Nasdaq symbol directory file")
    columns = lines[0].split("|")
    for line in lines[1:]:
        if line and not line.startswith("File Creation Time"):
            yield dict(zip(columns, line.split("|")))


def _security(symbol: str, exchange: str | None, name: str, is_etf: bool) -> dict | None:
    if not is_valid_ticker(symbol):
        log.warning("Skipping symbol %r: not a valid ticker", symbol)
        return None
    return {"symbol": symbol, "exchange": exchange, "name": name.strip(), "is_etf": is_etf}


def parse_nasdaq_listed(text: str, include_etfs: bool = True) -> list[dict]:
    """Securities in nasdaqlisted.txt, without test issues, warrants, units and rights."""
    securities = []
    for row in _rows(text, "Symbol"):
        name, is_etf = row.get("Security Name", ""), row.get("ETF") == "Y"
        if row.get("Test Issue") == "Y" or _NASDAQ_NOT_A_SHARE.search(name) or (is_etf and not include_etfs):
            continue
        if security := _security(row.get("Symbol", ""), "NASDAQ", name, is_etf):
            securities.append(security)
    return securities


def parse_other_listed(text: str, include_etfs: bool = True) -> list[dict]:
    """Securities in otherlisted.txt, without test issues, warrants, units and rights."""
    securities = []
    for row in _rows(text, "ACT Symbol"):
        act, is_etf = row.get("ACT Symbol", ""), row.get("ETF") == "Y"
        if row.get("Test Issue") == "Y" or _OTHER_NOT_A_SHARE.search(act) or (is_etf and not include_etfs):
            continue
        if "$" in act:
            # Preferred shares: Google uses the base-series form, which is this
            # file's NASDAQ Symbol column (ABR$D -> ABR-D). Without a prefix,
            # as tested.
            symbol, exchange = row.get("NASDAQ Symbol", ""), None
        else:
            symbol, exchange = act, GOOGLE_EXCHANGES.get(row.get("Exchange", ""))
        if security := _security(symbol, exchange, row.get("Security Name", ""), is_etf):
            securities.append(security)
    return securities


PARSERS = {"nasdaq": parse_nasdaq_listed, "other": parse_other_listed}


def download(source: str, timeout: float = 60) -> str:
    request = urllib.request.Request(DIRECTORY_URL.format(SOURCES[source]),
                                     headers={"User-Agent": "googlefinance-api"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def refresh(pool, source: str, include_etfs: bool) -> int:
    """Download a source's list and store it. Returns how many securities are active."""
    securities = PARSERS[source](download(source), include_etfs)
    if len(securities) < MIN_SECURITIES:
        raise ValueError(f"{source} list has only {len(securities)} securities")
    with pool.connection() as conn, conn.transaction():
        conn.execute("UPDATE tickers SET active = false WHERE source = %s", (source,))
        with conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO tickers (source, symbol, exchange, name, is_etf, active, updated_at)
                VALUES (%(source)s, %(symbol)s, %(exchange)s, %(name)s, %(is_etf)s, true, now())
                ON CONFLICT (source, symbol) DO UPDATE
                SET exchange = EXCLUDED.exchange, name = EXCLUDED.name, is_etf = EXCLUDED.is_etf,
                    active = true, updated_at = now()
            """, [{**s, "source": source} for s in securities])
    return len(securities)


def stored_tickers(pool, source: str, include_etfs: bool) -> list[str]:
    """A source's stored list, as Google Finance symbols (NASDAQ:AAPL, NYSE:A, ABR-D)."""
    with pool.connection() as conn:
        rows = conn.execute("""
            SELECT symbol, exchange FROM tickers
            WHERE source = %s AND active AND (%s OR NOT is_etf)
            ORDER BY symbol
        """, (source, include_etfs)).fetchall()
    return [f"{r['exchange']}:{r['symbol']}" if r["exchange"] else r["symbol"] for r in rows]


def tickers_to_collect(settings, pool) -> list[str]:
    """Every ticker for the next run, once each.

    Tickers from the file come first, so a symbol listed there (with or without
    an exchange prefix) wins over the same symbol from an exchange list.
    """
    tickers = []
    # The file first, so its entries win whatever order TICKER_SOURCES lists.
    for source in sorted(settings.ticker_sources, key=lambda source: source != "file"):
        if source == "file":
            tickers += load_tickers(settings.tickers_file)
        elif source in SOURCES:
            try:
                log.info("%s list refreshed: %d securities", source,
                         refresh(pool, source, settings.include_etfs))
            except Exception:
                log.error("Could not refresh the %s list; using the previous one", source, exc_info=True)
            tickers += stored_tickers(pool, source, settings.include_etfs)
        else:
            log.warning("Unknown ticker source %r ignored (use file, nasdaq, other)", source)

    unique, seen = [], set()
    for ticker in tickers:
        if bare_symbol(ticker) not in seen:
            seen.add(bare_symbol(ticker))
            unique.append(ticker)
    return unique
