"""Fill spreadsheet tabs with GOOGLEFINANCE() formulas and read back the results."""
import logging
import re
import secrets
import time

from app.quotes import ATTRIBUTE_NAMES, bare_symbol, is_valid_ticker, parse_row, serial_to_datetime
from google_sheets.client import a1_range

log = logging.getLogger(__name__)

LOADING = "Loading..."
FIRST_POLL_SECONDS = 2
MAX_POLL_SECONDS = 15
# Worker tab layout: a header row, then one row per ticker with the ticker in
# column A and one GOOGLEFINANCE() formula per attribute in columns B onward.
BATCH_HEADER = ["ticker", *ATTRIBUTE_NAMES]
BATCH_COLUMNS = len(BATCH_HEADER)


def batch_tab_rows(batch_size: int) -> int:
    """Rows a worker tab needs: the header plus one per ticker."""
    return batch_size + 1


HISTORY_TAB_PREFIX = "history-"
HISTORY_TAB_ROWS = 20_000   # daily rows since 1970, with room to spare
HISTORY_TAB_COLUMNS = 6     # Date, Open, High, Low, Close, Volume


class CalculationTimeout(Exception):
    """Google didn't finish calculating the formulas in time."""


class UnknownTicker(Exception):
    """Google Finance has no data for this ticker."""


class GoogleThrottled(Exception):
    """Most of a batch came back empty: Google is limiting GOOGLEFINANCE() for a while."""


# A batch where more than this share of tickers has no price was throttled, not
# full of unknown symbols (normally about 1% have no data). Small batches are
# too noisy to tell.
THROTTLED_SHARE = 0.5
THROTTLE_MIN_BATCH = 20


def column_letter(number: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA."""
    letters = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def _formula(ticker: str, *args: str) -> str:
    if not is_valid_ticker(ticker):  # never let a symbol change the formula
        raise ValueError(f"invalid ticker {ticker!r}")
    return f'=GOOGLEFINANCE("{ticker}"{"".join(", " + a for a in args)})'


def _wait_for_values(client, range_name: str, timeout: float) -> list[list]:
    """Read the range until no cell says Loading..., polling less often as time passes."""
    deadline = time.monotonic() + timeout
    delay = FIRST_POLL_SECONDS
    while True:
        time.sleep(delay)
        rows = client.read(range_name)
        if not any(cell == LOADING for row in rows for cell in row):
            return rows
        if time.monotonic() + delay > deadline:
            raise CalculationTimeout(f"values still loading after {timeout:.0f}s")
        delay = min(delay * 2, MAX_POLL_SECONDS)


def collect_batch(client, tab: str, tickers: list[str], batch_size: int,
                  timeout: float) -> dict[str, dict]:
    """Collect every attribute for up to batch_size tickers with one write and a few reads.

    Returns {symbol: {attribute: value}}, keyed by the symbol without its exchange
    prefix (NASDAQ:AAPL -> AAPL); tickers Google has no data for are left out.
    """
    if len(tickers) > batch_size:
        raise ValueError(f"{len(tickers)} tickers don't fit a batch of {batch_size}")
    last_column = column_letter(BATCH_COLUMNS)

    # Header, then one row per ticker: the ticker (the leading ' keeps it text)
    # and its formulas. Blank rows overwrite whatever the previous batch left behind.
    rows = [BATCH_HEADER]
    rows += [[f"'{ticker}", *(_formula(ticker, f'"{name}"') for name in ATTRIBUTE_NAMES)]
             for ticker in tickers]
    rows += [[""] * BATCH_COLUMNS for _ in range(batch_size - len(tickers))]
    client.write(a1_range(tab, f"A1:{last_column}{batch_tab_rows(batch_size)}"), rows)

    # Read only the values: columns B onward, from row 2.
    values = _wait_for_values(client, a1_range(tab, f"B2:{last_column}{len(tickers) + 1}"), timeout)
    values += [[] for _ in range(len(tickers) - len(values))]  # Sheets drops trailing empty rows

    quotes, missing = {}, []
    for ticker, row in zip(tickers, values):
        parsed = parse_row(row)
        # Without a price there's no usable quote (sometimes only the currency comes back).
        if parsed["price"] is None:
            missing.append(ticker)
            continue
        quotes[bare_symbol(ticker)] = parsed
    if len(tickers) >= THROTTLE_MIN_BATCH and len(missing) > THROTTLED_SHARE * len(tickers):
        raise GoogleThrottled(f"{len(missing)} of {len(tickers)} tickers came back empty")
    if missing:
        log.warning("No data from Google Finance for %d ticker(s): %s", len(missing), ", ".join(missing[:20]))
    return quotes


def history_tab_name(ticker: str) -> str:
    """Unique temporary tab name; the creation time lets stale tabs be found later."""
    safe = re.sub(r"[^A-Za-z0-9]", "_", ticker)
    return f"{HISTORY_TAB_PREFIX}{safe}-{int(time.time())}-{secrets.token_hex(3)}"


def collect_history(client, ticker: str, timeout: float) -> list[dict]:
    """Daily open/high/low/close/volume for a ticker, using a temporary tab."""
    tab = history_tab_name(ticker)
    sheet_id = client.add_tab(tab, HISTORY_TAB_ROWS, HISTORY_TAB_COLUMNS)
    try:
        client.write(a1_range(tab, "A1"),
                     [[_formula(ticker, '"all"', "DATE(1970,1,1)", "TODAY()", '"daily"')]])
        rows = _wait_for_values(client, a1_range(tab, "A:F"), timeout)
    finally:
        try:
            client.delete_tab(sheet_id)
        except Exception:
            # Don't let a failed cleanup replace the result or the original error.
            log.error("Could not delete tab %s", tab, exc_info=True)

    # First row is the header (Date, Open, High, Low, Close, Volume); an error shows as text in A1.
    if not rows or not rows[0] or str(rows[0][0]).startswith("#"):
        raise UnknownTicker(ticker)
    history = []
    for row in rows[1:]:
        row = list(row) + [None] * (6 - len(row))
        date = serial_to_datetime(row[0])
        if date is None:
            continue
        history.append({
            "date": date.date(),
            "open": row[1], "high": row[2], "low": row[3], "close": row[4],
            "volume": int(row[5]) if isinstance(row[5], (int, float)) else None,
        })
    return history


def delete_stale_history_tabs(client, older_than_seconds: int = 3600) -> int:
    """Remove temporary history tabs left behind by a crash. Returns how many were removed."""
    cutoff = time.time() - older_than_seconds
    removed = 0
    for title, tab in client.list_tabs().items():
        match = re.fullmatch(rf"{HISTORY_TAB_PREFIX}.*-(\d+)-[0-9a-f]+", title)
        if match and int(match.group(1)) < cutoff:
            client.delete_tab(tab["sheet_id"])
            removed += 1
    return removed
