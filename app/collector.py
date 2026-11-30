"""Fill a spreadsheet with GOOGLEFINANCE() formulas and read back the results."""
import logging
import time

from app.quotes import ATTRIBUTE_NAMES, is_valid_ticker, parse_row, serial_to_datetime

log = logging.getLogger(__name__)

LOADING = "Loading..."
FIRST_POLL_SECONDS = 2
MAX_POLL_SECONDS = 15


class CalculationTimeout(Exception):
    """Google didn't finish calculating the formulas in time."""


class UnknownTicker(Exception):
    """Google Finance has no data for this ticker."""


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


def _wait_for_values(client, spreadsheet_id: str, range_name: str, timeout: float) -> list[list]:
    """Read the range until no cell says Loading..., polling less often as time passes."""
    deadline = time.monotonic() + timeout
    delay = FIRST_POLL_SECONDS
    while True:
        time.sleep(delay)
        rows = client.read(spreadsheet_id, range_name)
        if not any(cell == LOADING for row in rows for cell in row):
            return rows
        if time.monotonic() + delay > deadline:
            raise CalculationTimeout(f"values still loading after {timeout:.0f}s")
        delay = min(delay * 2, MAX_POLL_SECONDS)


def collect_batch(client, spreadsheet_id: str, tickers: list[str], batch_size: int,
                  timeout: float) -> dict[str, dict]:
    """Collect every attribute for up to batch_size tickers with one write and a few reads.

    Returns {ticker: {attribute: value}}; tickers Google has no data for are left out.
    """
    if len(tickers) > batch_size:
        raise ValueError(f"{len(tickers)} tickers don't fit a batch of {batch_size}")
    width = len(ATTRIBUTE_NAMES)
    last_column = column_letter(width)

    # One row per ticker; blank rows overwrite whatever the previous batch left behind.
    rows = [[_formula(ticker, f'"{name}"') for name in ATTRIBUTE_NAMES] for ticker in tickers]
    rows += [[""] * width for _ in range(batch_size - len(tickers))]
    client.write(spreadsheet_id, f"A1:{last_column}{batch_size}", rows)

    values = _wait_for_values(client, spreadsheet_id, f"A1:{last_column}{len(tickers)}", timeout)
    values += [[] for _ in range(len(tickers) - len(values))]  # Sheets drops trailing empty rows

    quotes = {}
    for ticker, row in zip(tickers, values):
        parsed = parse_row(row)
        if all(value is None for value in parsed.values()):
            log.warning("No data from Google Finance for %s", ticker)
            continue
        quotes[ticker] = parsed
    return quotes


def collect_history(client, ticker: str, timeout: float) -> list[dict]:
    """Daily open/high/low/close/volume for a ticker, using a temporary spreadsheet."""
    spreadsheet_id = client.create_spreadsheet(f"googlefinance-api history {ticker}")
    try:
        client.write(spreadsheet_id, "A1",
                     [[_formula(ticker, '"all"', "DATE(1970,1,1)", "TODAY()", '"daily"')]])
        rows = _wait_for_values(client, spreadsheet_id, "A:F", timeout)
    finally:
        try:
            client.delete_spreadsheet(spreadsheet_id)
        except Exception:
            # Don't let a failed cleanup replace the result or the original error.
            log.error("Could not delete spreadsheet %s", spreadsheet_id, exc_info=True)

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
