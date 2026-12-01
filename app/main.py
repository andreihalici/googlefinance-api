"""HTTP API. Quotes are served from PostgreSQL (filled by the workers);
only daily history is fetched from Google on demand."""
import logging
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, Query, Request
from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field, create_model
from starlette.responses import RedirectResponse

from app import db
from app.collector import CalculationTimeout, UnknownTicker, collect_history, delete_stale_history_tabs
from app.config import Settings
from app.quotes import ATTRIBUTES, TICKER_PATTERN, bare_symbol
from app.runtime import GoogleNotConfigured, open_database, setup_logging, sheets_client

log = logging.getLogger("api")

_TYPES = {"decimal": float, "int": int, "timestamp": datetime, "text": str}

Quote = create_model(
    "Quote",
    ticker=(str, Field(description="Ticker symbol, without exchange prefix.")),
    collected_at=(datetime, Field(description="When this snapshot was collected (start of the collection run).")),
    **{name: (_TYPES[kind] | None, Field(None, description=description))
       for name, kind, description in ATTRIBUTES},
)


class HistoryDay(BaseModel):
    date: date
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: int | None


Ticker = Annotated[str, Path(pattern=TICKER_PATTERN,
                             description="Ticker symbol, optionally with an exchange prefix (e.g. NASDAQ:GOOG)")]


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    settings = Settings()
    app.state.settings = settings
    app.state.pool = open_database(settings)
    try:
        app.state.sheets = sheets_client(settings, app.state.pool)
    except GoogleNotConfigured as error:
        # Stored quotes still work; only /stocks/historical needs Google.
        log.warning("%s; /stocks/historical is disabled", error)
        app.state.sheets = None
    else:
        try:
            if removed := delete_stale_history_tabs(app.state.sheets):
                log.info("Removed %d history tab(s) left behind by an earlier crash", removed)
        except Exception:
            log.warning("Could not clean up old history tabs", exc_info=True)
    yield
    app.state.pool.close()


app = FastAPI(
    title="googlefinance-api",
    description="Realtime and historical securities data from Google Finance, collected through the Google Sheets API.",
    version="0.3",
    license_info={
        "name": "GNU GENERAL PUBLIC LICENSE Version 3",
        "url": "https://www.gnu.org/licenses/gpl-3.0.en.html",
    },
    lifespan=lifespan,
)


@app.get("/", include_in_schema=False)
async def docs_redirect():
    return RedirectResponse(url='/docs')


@app.get("/stocks/realtime/{ticker_symbol}", response_model=Quote,
         responses={404: {"description": "No quotes collected for this ticker yet"}})
def get_realtime_quote(request: Request, ticker_symbol: Ticker):
    """The most recent quote collected for a ticker."""
    quote = db.latest_quote(request.app.state.pool, bare_symbol(ticker_symbol))
    if not quote:
        raise HTTPException(404, f"No quotes collected for {bare_symbol(ticker_symbol)} yet. "
                                 "Is it listed in the tickers file?")
    return quote


@app.get("/stocks/snapshots/{ticker_symbol}", response_model=list[Quote])
def get_ticker_snapshots(request: Request, ticker_symbol: Ticker,
                         start: Annotated[datetime | None, Query(description="Earliest collection time (inclusive)")] = None,
                         end: Annotated[datetime | None, Query(description="Latest collection time (exclusive)")] = None,
                         limit: Annotated[int, Query(ge=1, le=10_000)] = 100):
    """One ticker's collected quotes over time, newest first."""
    return db.quotes_for_ticker(request.app.state.pool, bare_symbol(ticker_symbol), start, end, limit)


@app.get("/snapshots", response_model=list[Quote])
def get_snapshots(request: Request,
                  start: Annotated[datetime, Query(description="Earliest collection time (inclusive), e.g. 2026-11-27")],
                  end: Annotated[datetime | None, Query(description="Latest collection time (exclusive); defaults to start + 1 day")] = None,
                  limit: Annotated[int, Query(ge=1, le=10_000)] = 1000,
                  offset: Annotated[int, Query(ge=0)] = 0):
    """Every ticker's collected quotes in a time range, newest first."""
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    end = end or start + timedelta(days=1)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return db.quotes_between(request.app.state.pool, start, end, limit, offset)


@app.get("/daily/latest", response_model=list[Quote],
         responses={404: {"description": "Nothing collected yet"}})
def get_latest_daily_quotes(request: Request):
    """Every ticker's quote for the most recent trading day collected, one row per ticker."""
    trade_date = db.latest_trade_date(request.app.state.pool)
    if trade_date is None:
        raise HTTPException(404, "No quotes collected yet")
    return db.daily_quotes(request.app.state.pool, trade_date)


@app.get("/daily/{trade_date}", response_model=list[Quote])
def get_daily_quotes(request: Request,
                     trade_date: Annotated[date, Path(description="Trading day (exchange date), e.g. 2026-11-30")]):
    """Every ticker that traded on this day, one row each: its last quote collected for that day.

    Tickers that didn't trade that day are left out (they appear under the day of
    their last trade). Empty on weekends and holidays."""
    return db.daily_quotes(request.app.state.pool, trade_date)


@app.get("/stocks/historical/{ticker_symbol}", response_model=list[HistoryDay],
         responses={404: {"description": "Unknown ticker"},
                    502: {"description": "Google API request failed"},
                    503: {"description": "Google credentials not configured"},
                    504: {"description": "Google took too long to calculate"}})
def get_historical_info(request: Request, ticker_symbol: Ticker):
    """Daily open, high, low, close and volume since the ticker was listed, fetched live from Google."""
    sheets = request.app.state.sheets
    if sheets is None:
        raise HTTPException(503, "Google service account is not configured on this server")
    ticker = ticker_symbol.upper()
    try:
        return collect_history(sheets, ticker, request.app.state.settings.calculation_timeout_seconds)
    except UnknownTicker:
        raise HTTPException(404, f"Google Finance has no history for {ticker}")
    except CalculationTimeout as error:
        raise HTTPException(504, str(error))
    except HttpError as error:
        log.error("Google API request failed for %s", ticker, exc_info=True)
        raise HTTPException(502, f"Google API request failed: {error.reason}") from error
