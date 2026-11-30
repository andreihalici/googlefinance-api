-- Applied automatically on startup (see app/db.py). Every statement must be
-- safe to run again on an existing database.

-- One row per ticker per collection run. Searchable by ticker (primary key)
-- and by time (quotes_by_time) without storing anything twice.
CREATE TABLE IF NOT EXISTS quotes (
    ticker       text        NOT NULL,
    collected_at timestamptz NOT NULL,
    price        numeric,
    priceopen    numeric,
    high         numeric,
    low          numeric,
    volume       bigint,
    marketcap    numeric,
    tradetime    timestamp,
    datadelay    integer,
    volumeavg    bigint,
    pe           numeric,
    eps          numeric,
    high52       numeric,
    low52        numeric,
    change       numeric,
    beta         numeric,
    changepct    numeric,
    closeyest    numeric,
    shares       bigint,
    currency     text,
    PRIMARY KEY (ticker, collected_at)
);
CREATE INDEX IF NOT EXISTS quotes_by_time ON quotes (collected_at, ticker);

-- One trading day per ticker: the last snapshot of each day, by trade date.
-- With a daily run after the close, this is the day's open, high, low, close
-- (price) and volume, plus the other attributes.
CREATE OR REPLACE VIEW daily_quotes AS
SELECT DISTINCT ON (ticker, tradetime::date)
       tradetime::date AS trade_date, *
FROM quotes
WHERE tradetime IS NOT NULL
ORDER BY ticker, tradetime::date, collected_at DESC;

-- Ticker lists downloaded from exchanges (NASDAQ, other US exchanges), refreshed before each run.
CREATE TABLE IF NOT EXISTS tickers (
    source     text        NOT NULL,   -- e.g. 'nasdaq'
    symbol     text        NOT NULL,   -- e.g. 'AAPL'
    name       text,
    is_etf     boolean     NOT NULL DEFAULT false,
    active     boolean     NOT NULL DEFAULT true,   -- false once it leaves the list
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, symbol)
);
-- Google Finance exchange prefix (NASDAQ, NYSE, ...); NULL means none.
ALTER TABLE tickers ADD COLUMN IF NOT EXISTS exchange text;

-- One row per scheduled collection. run_at is aligned to the schedule
-- interval, so several schedulers can't create the same run twice.
CREATE TABLE IF NOT EXISTS runs (
    run_at     timestamptz PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- One batch of tickers for a worker to collect.
CREATE TABLE IF NOT EXISTS jobs (
    id          bigserial   PRIMARY KEY,
    run_at      timestamptz NOT NULL REFERENCES runs ON DELETE CASCADE,
    tickers     text[]      NOT NULL,
    status      text        NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts    integer     NOT NULL DEFAULT 0,
    worker      text,
    started_at  timestamptz,
    finished_at timestamptz,
    error       text
);
CREATE INDEX IF NOT EXISTS jobs_open ON jobs (id) WHERE status IN ('pending', 'running');
-- A failed job isn't retried before this time (growing delays between attempts).
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS available_at timestamptz;

-- Google API calls made per minute, shared by every container.
CREATE TABLE IF NOT EXISTS rate_limit (
    minute timestamptz PRIMARY KEY,
    calls  integer     NOT NULL
);

-- Reusable tabs in the app's spreadsheet, one leased to each running worker.
CREATE TABLE IF NOT EXISTS tab_pool (
    spreadsheet_id text        NOT NULL,
    tab            text        NOT NULL,
    leased_by      text,
    leased_until   timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (spreadsheet_id, tab)
);

-- Replaced by tab_pool: service accounts can't own spreadsheets in Drive.
DROP TABLE IF EXISTS sheet_pool;
DROP TABLE IF EXISTS app_state;
