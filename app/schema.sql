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

-- Google API calls made per minute, shared by every container.
CREATE TABLE IF NOT EXISTS rate_limit (
    minute timestamptz PRIMARY KEY,
    calls  integer     NOT NULL
);

-- Small settings the app works out once and shares between containers,
-- e.g. the ID of the Drive folder it created.
CREATE TABLE IF NOT EXISTS app_state (
    key   text PRIMARY KEY,
    value text NOT NULL
);

-- Reusable spreadsheets, one leased to each running worker.
CREATE TABLE IF NOT EXISTS sheet_pool (
    spreadsheet_id text        PRIMARY KEY,
    leased_by      text,
    leased_until   timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);
