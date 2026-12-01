"""HTTP endpoints, with quotes in a real PostgreSQL and a fake spreadsheet for history."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import db
from app.config import Settings
from tests.conftest import TEST_DATABASE_URL
from tests.fakes import FakeSheets

T1 = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 11, 27, 15, 15, tzinfo=timezone.utc)


@pytest.fixture
def api(clean_db, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "missing.json"))
    db.save_quotes(clean_db, T1, {"AAPL": {"price": 100, "volume": 5, "currency": "USD"},
                                  "MSFT": {"price": 200}})
    db.save_quotes(clean_db, T2, {"AAPL": {"price": 101.5}})
    with TestClient(main.app) as client:
        yield client


@pytest.fixture(autouse=True)
def complete_rows(monkeypatch):
    """Let tests save only the attributes they care about."""
    original = db.save_quotes

    def save(pool, collected_at, quotes):
        names = db.ATTRIBUTE_NAMES
        original(pool, collected_at, {t: {n: v.get(n) for n in names} for t, v in quotes.items()})
    monkeypatch.setattr(db, "save_quotes", save)


def test_realtime_returns_the_latest_quote_as_json(api):
    body = api.get("/stocks/realtime/aapl").json()
    assert body["ticker"] == "AAPL" and body["price"] == 101.5
    assert body["collected_at"] == "2026-11-27T15:15:00Z"


def test_realtime_numbers_are_numbers(api):
    body = api.get("/stocks/snapshots/AAPL").json()[-1]
    assert body["price"] == 100.0 and body["volume"] == 5 and body["currency"] == "USD"


def test_realtime_unknown_ticker_is_404(api):
    assert api.get("/stocks/realtime/ZZZZ").status_code == 404


def test_unsafe_ticker_is_422(api):
    assert api.get('/stocks/realtime/X,"=1"').status_code == 422


def test_snapshots_by_ticker_newest_first_and_by_range(api):
    assert [q["price"] for q in api.get("/stocks/snapshots/AAPL").json()] == [101.5, 100.0]
    ranged = api.get("/stocks/snapshots/AAPL", params={"start": "2026-11-27T15:00:00Z",
                                                       "end": "2026-11-27T15:10:00Z"}).json()
    assert [q["price"] for q in ranged] == [100.0]


def test_snapshots_by_time_cover_every_ticker(api):
    run = api.get("/snapshots", params={"start": "2026-11-27T15:00:00Z", "end": "2026-11-27T15:00:01Z"}).json()
    assert sorted(q["ticker"] for q in run) == ["AAPL", "MSFT"]
    whole_day = api.get("/snapshots", params={"start": "2026-11-27"}).json()
    assert len(whole_day) == 3
    assert len(api.get("/snapshots", params={"start": "2026-11-27", "limit": 1, "offset": 1}).json()) == 1
    assert api.get("/snapshots").status_code == 422  # start is required


def test_daily_has_one_row_per_ticker_that_traded_that_day(api, clean_db):
    assert api.get("/daily/latest").status_code == 404  # the fixture's quotes have no trade time
    close = datetime(2026, 11, 30, 16, 0)
    db.save_quotes(clean_db, datetime(2026, 11, 30, 21, 30, tzinfo=timezone.utc),
                   {"AAPL": {"price": 110, "tradetime": close}, "MSFT": {"price": 210, "tradetime": close},
                    "OLDX": {"price": 5, "tradetime": datetime(2026, 11, 25, 15, 0)}})
    db.save_quotes(clean_db, datetime(2026, 11, 30, 21, 35, tzinfo=timezone.utc),
                   {"AAPL": {"price": 111, "tradetime": close}})

    day = api.get("/daily/2026-11-30").json()
    assert [(q["ticker"], q["price"]) for q in day] == [("AAPL", 111.0), ("MSFT", 210.0)]
    assert api.get("/daily/latest").json() == day
    assert [q["ticker"] for q in api.get("/daily/2026-11-25").json()] == ["OLDX"]
    assert api.get("/daily/2026-11-29").json() == []
    assert api.get("/daily/yesterday").status_code == 422


def test_history_without_google_configured_is_503(api):
    assert api.get("/stocks/historical/AAPL").status_code == 503


def test_history_with_google(api):
    sheets = FakeSheets(loading_reads=1)
    main.app.state.sheets = sheets
    response = api.get("/stocks/historical/AAPL")
    assert response.status_code == 200
    assert response.json()[0] == {"date": "2026-11-25", "open": 10.5, "high": 11.0, "low": 10.0,
                                  "close": 10.75, "volume": 1234567}
    assert api.get("/stocks/historical/BADX").status_code == 404
    assert list(sheets.tabs) == ["Sheet1"]  # temporary tabs were deleted


def test_history_still_loading_is_504(api):
    main.app.state.sheets = FakeSheets(loading_reads=10**6)
    main.app.state.settings = Settings(calculation_timeout_seconds=0)
    assert api.get("/stocks/historical/AAPL").status_code == 504


def test_docs_describe_every_attribute(api):
    assert "The 52-week high price." in api.get("/openapi.json").text
    assert api.get("/", follow_redirects=False).headers["location"] == "/docs"


def test_exchange_prefix_is_optional(api):
    assert api.get("/stocks/realtime/NASDAQ:AAPL").json()["ticker"] == "AAPL"
    assert len(api.get("/stocks/snapshots/nasdaq:aapl").json()) == 2
