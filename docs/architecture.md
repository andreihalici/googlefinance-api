# Architecture

googlefinance-api reads stock data from Google Finance through the only public
route left: the `GOOGLEFINANCE()` function in Google Sheets. It writes
formulas into a spreadsheet, lets Google calculate them, reads back the
results and stores them in PostgreSQL.

## Components

```mermaid
flowchart LR
    subgraph containers [Containers: one image, three commands]
        S[scheduler<br/>python -m app.scheduler]
        W1[worker 1]
        W2[worker N]
        A[api<br/>hypercorn app.main:app]
    end
    DB[(PostgreSQL<br/>quotes · runs · jobs<br/>rate_limit · sheet_pool)]
    G[Google Sheets & Drive APIs<br/>spreadsheets in one Drive folder]
    T[config/tickers.txt]

    T --> S
    S -- queue jobs --> DB
    W1 & W2 -- claim jobs, save quotes --> DB
    W1 & W2 -- write formulas, read values --> G
    A -- read quotes --> DB
    A -- daily history only --> G
    Clients((API clients)) --> A
```

| Component | Code | What it does |
|---|---|---|
| Scheduler | `app/scheduler.py` | Every `SCHEDULE_INTERVAL_SECONDS`, creates a **run** and splits the tickers into **jobs** of `BATCH_SIZE`. |
| Worker | `app/worker.py`, `app/collector.py` | Claims a job, writes one row of formulas per ticker into its spreadsheet, waits for Google to calculate, saves the quotes. |
| API | `app/main.py` | Serves stored quotes. Fetches daily history from Google on demand. |
| Database layer | `app/db.py`, `app/schema.sql` | All SQL: schema, job queue, rate limiter, sheet pool, quote storage and queries. |
| Google client | `google_sheets/client.py` | Sheets and Drive calls with the shared rate limit and retries. |
| Settings | `app/config.py` | Every setting comes from an environment variable. |

All three containers run the same Docker image; only the command differs.
They never talk to each other directly. **PostgreSQL is the only shared
state**, which is what lets you run any number of each.

## A collection run, step by step

```mermaid
sequenceDiagram
    participant S as scheduler
    participant DB as PostgreSQL
    participant W as worker
    participant G as Google Sheets

    S->>DB: INSERT run 10:15 (ignored if it exists)
    S->>DB: INSERT jobs (200 tickers each)
    loop until the queue is empty
        W->>DB: claim oldest pending job (SKIP LOCKED)
        W->>DB: reserve 1 API call in rate_limit
        W->>G: write 200 rows of =GOOGLEFINANCE(...)
        loop until no cell says "Loading..."
            W->>DB: reserve 1 API call
            W->>G: read values
        end
        W->>DB: save quotes, mark job done
    end
```

1. **Scheduling.** `run_at` is the current time rounded down to the interval
   (10:00, 10:15, ...) and is the primary key of `runs`. A second scheduler, or
   a restarted one, inserts the same `run_at`, gets a conflict and does nothing.
2. **Claiming.** Workers run
   `UPDATE jobs ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1)`.
   Postgres hands each pending job to exactly one worker; the others skip
   locked rows instead of waiting.
3. **Collecting.** Each worker leases one spreadsheet from `sheet_pool` and
   reuses it for every job, overwriting the previous batch. A batch costs one
   write plus a few reads while Google shows `Loading...`; the reads back off
   from 2 to 15 seconds apart.
4. **Saving.** Quotes go into `quotes` with `collected_at = run_at`, so all
   tickers of a run share one timestamp. Tickers Google doesn't know
   (every cell `#N/A`) are skipped. Saving the same ticker and run again
   overwrites the row, so retries are safe.

## Data model

```sql
quotes (ticker, collected_at, price, priceopen, high, low, volume, marketcap,
        tradetime, datadelay, volumeavg, pe, eps, high52, low52, change, beta,
        changepct, closeyest, shares, currency)
  PRIMARY KEY (ticker, collected_at)        -- by ticker, then time
  INDEX quotes_by_time (collected_at, ticker)  -- by time, then ticker
```

Each snapshot is stored **once**. The primary key serves "one ticker over
time" (`/stocks/snapshots/{ticker}`); the second index serves "every ticker
at a time" (`/snapshots?start=`). An index holds only the keys, not a copy
of the row. Values are typed columns (`numeric`, `bigint`, `timestamp`), not
text, so they sort, filter and aggregate correctly. A cell Google has no value
for is `NULL`.

The other tables are bookkeeping:

| Table | Purpose |
|---|---|
| `runs` | One row per scheduled collection; prevents duplicate runs. |
| `jobs` | The work queue: tickers, status (`pending`, `running`, `done`, `failed`), attempts, worker, last error. |
| `rate_limit` | Google API calls made per minute, by all containers together. |
| `sheet_pool` | Reusable spreadsheets and which worker currently leases each. |
| `app_state` | Values the containers share, such as the ID of the Drive folder. |

The schema is in `app/schema.sql`. Every container applies it at startup
(`CREATE ... IF NOT EXISTS`, under an advisory lock), so a new database needs
no manual setup.

## Staying within Google's limits

Google allows roughly **60 Sheets API requests per minute per user**, and with
a service account every container is the same user. So the budget must be
shared:

- Before **every** Google call, a container increments the counter for the
  current minute in `rate_limit`, but only while it is below
  `GOOGLE_CALLS_PER_MINUTE` (default 50, leaving headroom). If the budget is
  spent, the container sleeps until the next minute. The check and increment
  are one SQL statement, so it stays exact with any number of containers.
- If Google still answers `429` or `5xx`, the client retries up to 5 times
  with exponential backoff (1, 2, 4, 8, 16 seconds, plus random jitter). Each
  retry counts against the budget too.

Batching is what makes this budget enough. One spreadsheet per ticker (the
original design) costs four calls per ticker; a batch of 200 costs about two
calls in total. For 11,000 tickers that is about 110 calls instead of 44,000.
Past that point the limit is how fast Google calculates the formulas, which is
why more workers help: each worker's spreadsheet calculates independently.

## Failure handling

| What goes wrong | What happens |
|---|---|
| A Google call fails with 429/5xx | Retried with backoff (up to 5 times). |
| A batch fails (Google error, values still loading after `CALCULATION_TIMEOUT_SECONDS`) | The job goes back to `pending` with the error recorded, and is retried up to `MAX_ATTEMPTS`, then marked `failed`. |
| A worker dies mid-job | The job stays `running`; after `JOB_TIMEOUT_SECONDS` another worker claims it. If the first worker was only stuck and comes back, its late "done" or "failed" update is ignored (updates check `worker = me`); any quotes it saves are the same rows the new worker writes. |
| A worker dies holding a spreadsheet | Its lease on `sheet_pool` expires and another worker reuses the sheet. |
| The worker is stopped (`docker stop`) | It finishes the current job, releases its spreadsheet and exits. |
| The database is briefly unreachable | Workers log the error and retry every few seconds. |

To see what failed: `SELECT id, run_at, attempts, error FROM jobs WHERE status = 'failed';`

## Google Drive

Everything uses a **service account**: a Google identity for the app, with a
JSON key instead of a browser login, so containers can sign in on their own.
Every spreadsheet is created in one Drive folder, so they stay in one place.
On first start the app creates a `googlefinance-api` folder and shares it with
the people in `GOOGLE_DRIVE_SHARE_WITH`, where it appears under "Shared with
me". Several containers may start at once, so this runs under a database lock,
and the folder's ID is saved in the `app_state` table: exactly one folder is
created. If the folder is deleted in Drive, the next start creates a new one.
Alternatively, `GOOGLE_DRIVE_FOLDER_ID` points the app at an existing folder.

Worker spreadsheets are kept and reused, so there are only as many as
the most workers you've run at once. Each history request adds a temporary
spreadsheet, which is deleted when the request finishes.

## Development and production

The code and containers are identical; only `.env` differs:

| | Development | Production |
|---|---|---|
| `.env` from | `.env.development.example` | `.env.production.example` |
| `COMPOSE_FILE` | `compose.yaml:compose.dev.yaml` | `compose.yaml` |
| Database | Local Postgres container from `compose.dev.yaml` | Your shared server (`DATABASE_URL`, with `sslmode=require`) |

Because containers coordinate only through PostgreSQL, the same setup runs on
one machine with `docker compose up --scale worker=N`, or on Kubernetes or a
managed container service, as long as every container reaches the same
database.

## Scaling

| To get... | Change |
|---|---|
| More tickers per run | Add them to `config/tickers.txt`; raise `BATCH_SIZE` if Google keeps up. |
| Faster runs | More workers (`WORKERS`), as long as the Google budget isn't the limit. |
| More Google calls | Ask Google for a higher Sheets API quota, then raise `GOOGLE_CALLS_PER_MINUTE`. |
| More API traffic | More `api` containers; they only read from PostgreSQL. |
| More stored history | PostgreSQL handles tens of millions of rows. Past that, partition `quotes` by month or use TimescaleDB. |

## Limits

- `GOOGLEFINANCE()` data can be delayed by up to 20 minutes, and Google
  doesn't guarantee it for heavy automated use.
- How many formulas Google calculates quickly in one spreadsheet hasn't been
  measured; tune `BATCH_SIZE` against real runs.
