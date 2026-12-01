<div align="center">

  <img src="artifacts/logo.jpeg" alt="logo" width="300" height="auto" />
  <h1>googlefinance-api</h1>

  <p>
    Get realtime and historical securities information in JSON format from Google Finance using Python and the Google Sheets API.
  </p>
</div>

> [!NOTE]
> Parts of this project, including code, tests and documentation, were generated with the help of [Claude](https://www.anthropic.com/claude), an AI assistant by Anthropic, and reviewed by the maintainer.

<!-- Table of Contents -->
# Table of Contents
- [About the Project](#about-the-project)
  * [How it works](#how-it-works)
  * [Screenshots](#screenshots)
  * [Tech Stack](#tech-stack)
  * [Endpoints](#endpoints)
- [Setup](#setup)
  * [1. Google service account and spreadsheet](#1-google-service-account-and-spreadsheet)
  * [2. Development](#2-development)
  * [3. Production](#3-production)
  * [Configuration](#configuration)
- [Testing](#testing)
- [Out of Scope](#out-of-scope)
- [Acknowledgements](#acknowledgements)

<!-- About the Project -->
## About the Project
Unfortunately the "Google Finance API (both the Portfolio API and the Finance Gadgets and Tools API)" were "<a href="https://groups.google.com/g/google-finance-apis">shut down</a> on October 20, 2012". Realtime and historical data can be retrieved though using the <a href="https://support.google.com/docs/answer/3093281?hl=en">=GOOGLEFINANCE()</a> function directly in Google Sheets.

### How it works

```
                ┌──────────── PostgreSQL ────────────┐
 scheduler ───► │ jobs        (batches of tickers)   │
                │ quotes      (ticker, time, prices) │ ◄─── api (any number of containers)
                │ rate_limit  (shared call budget)   │
                └────────────────────────────────────┘
                      ▲            ▲            ▲
                  worker 1     worker 2     worker N     ← each uses its own tab
                      └──────── Google Sheets API ─┘
```

- **Scheduler** (`app/scheduler.py`): once a day at `SCHEDULE_TIME` (or every `SCHEDULE_INTERVAL_SECONDS`) it gathers the tickers, from [config/tickers.txt](config/tickers.txt) and/or every security listed on NASDAQ and the other US exchanges, splits them into batches and queues one job per batch.
- **Workers** (`app/worker.py`): each takes a job, writes one row of `GOOGLEFINANCE()` formulas per ticker into its tab of the app's spreadsheet, waits for Google to calculate them, and saves the results. A batch of 200 tickers costs about two Google API calls.
- **API** (`app/main.py`): serves the stored quotes from PostgreSQL, so requests are fast and don't use Google quota. Only daily history is fetched from Google on demand.

Run as many workers and API containers as you need; they coordinate only through PostgreSQL:
- Jobs are claimed with `FOR UPDATE SKIP LOCKED`, so each batch goes to exactly one worker. A job whose worker dies is picked up again after `JOB_TIMEOUT_SECONDS`.
- Every Google call by any container is counted in one per-minute budget (`GOOGLE_CALLS_PER_MINUTE`), so together they stay under Google's limit.

Quotes are stored once and indexed both by ticker and by time, so both kinds of search are fast without duplicating data.

See [docs/architecture.md](docs/architecture.md) for the full design: data model, rate limiting, failure handling and scaling.

<!-- Screenshots -->
### Screenshots

<div align="center">
  <img src="artifacts/screenshot-api-docs.png" alt="Interactive API docs listing the endpoints" width="auto" height="auto" />
</div>

Example response from `/stocks/realtime/TSLA` (sample data):

<div align="center">
  <img src="artifacts/screenshot-api-realtime.png" alt="Realtime quote response for TSLA" width="auto" height="auto" />
</div>

<!-- TechStack -->
### Tech Stack

<details>
  <ul>
    <li><a href="https://www.python.org/">Python 3.15</a></li>
    <li><a href="https://fastapi.tiangolo.com/">FastAPI</a></li>
    <li><a href="https://www.postgresql.org/">PostgreSQL</a> with <a href="https://www.psycopg.org/">psycopg</a></li>
    <li><a href="https://developers.google.com/sheets/api">Google Sheets API</a></li>
    <li><a href="https://docs.docker.com/compose/">Docker Compose</a></li>
  </ul>
</details>

<!-- Endpoints -->
### Endpoints

Interactive docs are at `/docs` on the API.

| Endpoint | Returns |
|---|---|
| `GET /stocks/realtime/{ticker}` | The latest collected quote: price, priceopen, high, low, volume, marketcap, tradetime, datadelay, volumeavg, pe, eps, high52, low52, change, beta, changepct, closeyest, shares and currency. |
| `GET /stocks/snapshots/{ticker}?start=&end=&limit=` | One ticker's quotes over time, newest first. |
| `GET /daily/{date}` | Every ticker that traded that day, one row each (its last quote of the day), e.g. `/daily/2026-11-30`. Empty on weekends and holidays. |
| `GET /daily/latest` | The same for the most recent trading day collected. |
| `GET /snapshots?start=&end=&limit=&offset=` | Every ticker's quotes in a time range, e.g. `?start=2026-11-27` for a whole day. |
| `GET /stocks/historical/{ticker}` | Daily open, high, low, close and volume, fetched live from Google. |

Tickers use Google Finance symbols, optionally with an exchange prefix: `AAPL`, `NASDAQ:GOOG`, `BRK.B`.

<!-- Setup -->
## Setup

Development and production run the same containers. The only difference is the database: development starts a local PostgreSQL, while production connects to your shared server. You switch between them by choosing which example `.env` file to copy.

### 1. Google service account and spreadsheet

1. In the <a href="https://console.cloud.google.com/">Google Cloud console</a>, enable the **Google Sheets API** for your project. No billing account is needed.
2. Create a **service account** with **no roles**, add a JSON key, and save it as `service-account.json` in the project root (then `chmod 600 service-account.json`). It is git-ignored and never copied into the Docker image.
3. In Google Sheets, create an empty spreadsheet (e.g. `googlefinance-api`) and **share it with the service account's email** (the `client_email` in the key) as **Editor**.
4. Copy the spreadsheet's ID from its URL, `docs.google.com/spreadsheets/d/<ID>/edit`, into `GOOGLE_SPREADSHEET_ID` in `.env` (below).

The app works only inside that spreadsheet: each worker uses its own tab (`worker-…`), and history requests use temporary tabs (`history-…`) that are removed afterwards. Your other tabs are never touched. The spreadsheet belongs to you, which Google requires: service accounts can't own files in Drive.

**Keeping credentials out of git.** `.env`, `service-account.json` and any other key file in the project root are git-ignored. As a second layer, turn on the pre-commit check once per clone:

```bash
git config core.hooksPath .githooks
```

It blocks any commit that contains a private key, a service account key, a Google token or API key, or a database URL with a real password, whatever the file is named. The same check runs on GitHub for every push (`.github/workflows/check-secrets.yml`). To check the whole repository by hand, run `scripts/check-secrets.sh --all`.

**Security.** The app never signs in as you, and the service account can't reach your Gmail or Drive, only the one spreadsheet you share with it. See [docs/security.md](docs/security.md) for what it can access, how to protect the key, and the Google Cloud settings to use.

### 2. Development

Requires Docker with Compose. To start PostgreSQL, the API, a worker and the scheduler:

```bash
git clone https://github.com/andreihalici/googlefinance-api.git
cd googlefinance-api
cp .env.development.example .env     # then set GOOGLE_SPREADSHEET_ID
docker compose up --build
```

The API is at http://localhost:8080. The first collection run starts within `SCHEDULE_INTERVAL_SECONDS`; to queue one immediately, run `docker compose exec scheduler python -m app.scheduler --once`.

**Running the Python code directly** (for debugging), with only the database in Docker. This needs Python 3.15 and <a href="https://docs.astral.sh/uv/">uv</a>:

```bash
docker compose up -d db
uv venv --python 3.15 .venv && uv pip install -r requirements.txt
uv run --env-file .env hypercorn app.main:app --reload   # API on http://127.0.0.1:8000
uv run --env-file .env python -m app.worker
uv run --env-file .env python -m app.scheduler
```

### 3. Production

Use a shared PostgreSQL server, for example Cloud SQL, Amazon RDS or your own. Create an empty database for the app; the tables are created automatically on first start.

```bash
cp .env.production.example .env      # set DATABASE_URL and GOOGLE_SPREADSHEET_ID
docker compose up -d --build
docker compose up -d --scale worker=4    # more workers, same Google budget
```

With `COMPOSE_FILE=compose.yaml` the local database is not started, and every container connects to `DATABASE_URL`. The same image runs on Kubernetes or a managed container service; give each container the same environment variables and mount the service account key at `GOOGLE_APPLICATION_CREDENTIALS`.

### Configuration

All settings are environment variables, set in `.env` (see [app/config.py](app/config.py)).

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | — | PostgreSQL connection string. Add `?sslmode=require` for remote servers. |
| `GOOGLE_SPREADSHEET_ID` | — | The spreadsheet the app works in, shared with the service account as Editor (required). |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | `./service-account.json` | Key file mounted into the containers. |
| `GOOGLE_CALLS_PER_MINUTE` | `50` | Google API calls per minute for **all containers together**. Google allows about 60 per minute per user; ask Google for a higher quota before raising this. |
| `APP_UID` / `APP_GID` | `1000` | User and group the containers run as (not root). Use your own, from `id -u` and `id -g`, so they can read the key file. |
| `API_BIND` | `127.0.0.1` | Network address the API is published on. Only set `0.0.0.0` behind an HTTPS proxy with authentication. |
| `WORKERS` | `2` | Number of worker containers. |
| `BATCH_SIZE` | `200` | Tickers per batch (rows in a worker's tab). |
| `TICKER_SOURCES` | `file` | Comma-separated: `file` ([config/tickers.txt](config/tickers.txt)), `nasdaq` (every NASDAQ-listed security, about 4,900) and `other` (every security on NYSE, NYSE American, NYSE Arca and Cboe BZX, about 7,500), from Nasdaq's daily symbol directories. |
| `INCLUDE_ETFS` | `true` | Include ETFs from the exchange lists (about 5,800 of the 12,400). |
| `SCHEDULE_TIME` | — | Run once a day at this time, e.g. `16:30`. If empty, runs every `SCHEDULE_INTERVAL_SECONDS`. |
| `SCHEDULE_TIMEZONE` | `America/New_York` | Time zone of `SCHEDULE_TIME`. |
| `SCHEDULE_DAYS` | `mon,tue,wed,thu,fri` | Days the daily run happens. |
| `SCHEDULE_INTERVAL_SECONDS` | `900` | How often a run starts when `SCHEDULE_TIME` is empty. |
| `CALCULATION_TIMEOUT_SECONDS` | `180` | How long Google may take to calculate a batch before it's retried. |
| `JOB_TIMEOUT_SECONDS` | `900` | After this, a running job is assumed abandoned and given to another worker. |
| `MAX_ATTEMPTS` | `5` | Attempts per job before it's marked failed. |
| `RETRY_DELAY_SECONDS` | `120` | Wait before retrying a failed job; doubles each attempt (2, 4, 8, 16 minutes). |

The tickers to collect are listed in [config/tickers.txt](config/tickers.txt). The containers read that file from the host, so changes apply from the next run without rebuilding.

**Every US-listed stock, every day.** Set `TICKER_SOURCES=file,nasdaq,other` and `SCHEDULE_TIME=16:30`. Before each run the scheduler downloads Nasdaq's symbol directories for NASDAQ and for the other US exchanges (test issues, warrants, units and rights are left out). A full run of about 12,450 tickers takes about 5½ minutes with 2 workers, under 200 Google calls, and stores about 3.5 MB; 99.3% of tickers come back with a price. With only `nasdaq`, it's about 4,900 tickers in under 2 minutes. If Google throttles a batch (most of it comes back empty), the worker pauses and retries it a few minutes later. Quotes are stored under the plain symbol (`AAPL`), and the API accepts it with or without the exchange prefix (`NASDAQ:AAPL`). The `daily_quotes` database view has one row per ticker per trading day. To start a run immediately: `docker compose exec scheduler python -m app.scheduler --now`.

<!-- Testing -->
## Testing

```bash
uv pip install -r requirements-dev.txt
docker compose up -d db      # tests use a separate googlefinance_test database
pytest
```

The tests use a fake Google Sheets, so they need no Google account. Live tests against Google, the Google setup and an end-to-end run are described in [docs/testing.md](docs/testing.md).

<!-- Out of Scope -->
## Out of Scope
While the API works as intended, for a production ready API please consider adding:

- <a href="https://fastapi.tiangolo.com/deployment/https/">HTTPS</a> support.
- Authentication and request rate limiting for API clients (see <a href="https://fastapi.tiangolo.com/tutorial/security">FastAPI security</a>).
- Monitoring or tracing (using your favorite platform/tools).
- `GOOGLEFINANCE()` data can be delayed by up to 20 minutes and isn't guaranteed by Google for heavy automated use; for critical uses consider a paid market-data API.

<!-- Acknowledgements -->
## Acknowledgements
https://www.youtube.com/shorts/BQU_QcxFvzA
