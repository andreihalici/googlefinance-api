"""The GOOGLEFINANCE() attributes collected for every ticker, and how to store them."""
import re
from datetime import datetime, timedelta
from decimal import Decimal

# (attribute, kind, description). The order is the column order in the batch sheet.
ATTRIBUTES = [
    ("price", "decimal", "Real-time price quote, delayed by up to 20 minutes."),
    ("priceopen", "decimal", "The price as of market open."),
    ("high", "decimal", "The current day's high price."),
    ("low", "decimal", "The current day's low price."),
    ("volume", "int", "The current day's trading volume."),
    ("marketcap", "decimal", "The market capitalization of the stock."),
    ("tradetime", "timestamp", "The time of the last trade."),
    ("datadelay", "int", "How far delayed the real-time data is."),
    ("volumeavg", "int", "The average daily trading volume."),
    ("pe", "decimal", "The price/earnings ratio."),
    ("eps", "decimal", "The earnings per share."),
    ("high52", "decimal", "The 52-week high price."),
    ("low52", "decimal", "The 52-week low price."),
    ("change", "decimal", "The price change since the previous trading day's close."),
    ("beta", "decimal", "The beta value."),
    ("changepct", "decimal", "The percentage change in price since the previous trading day's close."),
    ("closeyest", "decimal", "The previous day's closing price."),
    ("shares", "int", "The number of outstanding shares."),
    ("currency", "text", "The currency in which the security is priced."),
]
ATTRIBUTE_NAMES = [name for name, _, _ in ATTRIBUTES]

# Ticker symbols as Google Finance accepts them, e.g. AAPL, NASDAQ:GOOG, BRK.B, .DJI.
# Symbols are written into spreadsheet formulas, so commas, quotes and "=" are
# rejected to stop them from changing the formula.
TICKER_PATTERN = r"^[A-Za-z0-9.:_-]{1,30}$"
_TICKER_RE = re.compile(TICKER_PATTERN)

# Google Sheets counts dates as days since 1899-12-30.
_SHEETS_EPOCH = datetime(1899, 12, 30)


def is_valid_ticker(ticker: str) -> bool:
    return bool(_TICKER_RE.match(ticker))


def bare_symbol(ticker: str) -> str:
    """The symbol without its exchange prefix: NASDAQ:AAPL -> AAPL. Quotes are stored
    under this, so they're found with or without the prefix."""
    return ticker.rsplit(":", 1)[-1].upper()


def serial_to_datetime(value) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # Times are fractions of a day, so round to the nearest second (16:00 can come back as 15:59:59.99999).
    return _SHEETS_EPOCH + timedelta(seconds=round(value * 86400))


def parse_value(kind: str, value):
    """Convert a cell value to its stored type. Error cells such as #N/A become None."""
    if value is None or value == "":
        return None
    if kind == "text":
        text = str(value)
        return None if text.startswith("#") else text
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None  # "#N/A", "Loading..." and other non-numeric cells
    if kind == "decimal":
        return Decimal(str(value))
    if kind == "int":
        return int(round(value))
    if kind == "timestamp":
        return serial_to_datetime(value)
    raise ValueError(f"unknown kind {kind!r}")


def parse_row(row: list) -> dict:
    """Map one sheet row (one ticker) to {attribute: value}."""
    row = list(row) + [None] * (len(ATTRIBUTES) - len(row))  # Sheets drops trailing empty cells
    return {name: parse_value(kind, value) for (name, kind, _), value in zip(ATTRIBUTES, row)}


def load_tickers(path) -> list[str]:
    """Read one ticker per line; blank lines and # comments are ignored. Duplicates are dropped."""
    tickers = []
    with open(path, encoding="utf-8") as f:
        for number, line in enumerate(f, 1):
            ticker = line.split("#", 1)[0].strip()
            if not ticker:
                continue
            if not is_valid_ticker(ticker):
                raise ValueError(f"{path}:{number}: invalid ticker {ticker!r}")
            tickers.append(ticker)
    return list(dict.fromkeys(tickers))
