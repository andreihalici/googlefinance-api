# Testing

There are three levels of testing, each needing a bit more setup:

| Level | Needs | Command | Time |
|---|---|---|---|
| 1. Unit tests | Python only | `pytest tests/test_quotes.py tests/test_collector.py tests/test_runtime.py` | < 1 s |
| 2. Full test suite | + PostgreSQL | `pytest` | ~1 s |
| 3. Live Google tests | + Google service account | `GOOGLE_LIVE_TESTS=1 pytest tests/test_google_live.py` | ~1 min |

Then you can run the whole system end to end (see
[End-to-end run](#end-to-end-run)).

Levels 1 and 2 never call Google: `tests/fakes.py` stands in for Google
Sheets, including the `Loading...` delay, `#N/A` for unknown tickers and the
way the real API drops empty cells.

## Setup

Requires Python 3.15, <a href="https://docs.astral.sh/uv/">uv</a>, and Docker
with Compose (for PostgreSQL).

```bash
uv venv --python 3.15 .venv
source .venv/bin/activate
uv pip install -r requirements-dev.txt
git config core.hooksPath .githooks   # blocks commits that contain credentials
```

## 1. Unit tests

```bash
pytest tests/test_quotes.py tests/test_collector.py tests/test_runtime.py
```

These cover parsing Google's values, ticker validation, batch and history
collection against the fake spreadsheet, and the startup checks for the
Google setup.

## 2. Full test suite

The database tests need PostgreSQL. The development database works:

```bash
cp .env.development.example .env     # if you haven't already
docker compose up -d db
pytest
```

The tests use a **separate database, `googlefinance_test`**, which they create
if needed and empty before every test. Your development data in
`googlefinance` is never touched. To use another server, set
`TEST_DATABASE_URL`:

```bash
TEST_DATABASE_URL=postgresql://user:password@host:5432/googlefinance_test pytest
```

As a safety check, the tests refuse to run if the database name doesn't end
in `_test`. If PostgreSQL isn't reachable, the database tests are skipped with
a message and the unit tests still run.

What the suite checks, beyond the unit tests:

- **Scheduler:** runs are split into batches, and the same interval is never queued twice.
- **Workers:** a run is collected and stored. Four workers in parallel process every job exactly once, each with its own spreadsheet.
- **Rate limiter:** with 60 calls competing, exactly the budget (25) gets through.
- **Failures:** failed jobs are retried, then marked failed. A dead worker's job is taken over, and its late result is ignored.
- **Google client:** `429`/`503` are retried, and every attempt counts against the budget.
- **API:** every endpoint works, including 404, 422, 503 and 504, and ticker validation.

## 3. Live Google tests

These make real calls (about 8) to check that your Google setup works and
that Google still returns what the app expects. They create spreadsheets in
your folder and delete them afterwards.

### Google setup

You need this for the live tests and for running the app.

1. **Create or choose a Google Cloud project** at
   <https://console.cloud.google.com/>, using the project picker at the top.
2. **Enable the APIs.** In *APIs & Services → Library*, enable the
   **Google Sheets API** and the **Google Drive API**.
3. **Create a service account.** In *IAM & Admin → Service Accounts →
   Create service account*, give it a name like `googlefinance-api`. Give it
   **no roles**: skip the optional steps. No billing account is needed. See
   [security.md](security.md) for why this is safe with a personal account.
4. **Create a key.** Open the service account, then *Keys → Add key →
   Create new key → JSON*. Save the downloaded file as `service-account.json`
   in the project root. It's git-ignored; treat it like a password, and make
   it readable only by you: `chmod 600 service-account.json`.
5. **Set your Google email** in `.env`:
   ```bash
   GOOGLE_DRIVE_SHARE_WITH=you@gmail.com
   ```
   The app creates its `googlefinance-api` Drive folder on first start and
   shares it with you. You get a sharing email from Google, and the folder
   appears under **Shared with me** in Google Drive. To see it in My Drive too,
   right-click it and choose **Organize → Add shortcut**.

   To use a folder you already have instead (for example in a shared drive),
   share it with the service account's email (`client_email` in the key file)
   as **Editor**, and set `GOOGLE_DRIVE_FOLDER_ID` to the last part of its URL.

### Running them

```bash
docker compose up -d db
GOOGLE_LIVE_TESTS=1 uv run --env-file .env pytest tests/test_google_live.py -v
```

`--env-file .env` passes `GOOGLE_APPLICATION_CREDENTIALS` and
`GOOGLE_DRIVE_SHARE_WITH` to the tests. They check that:
- The key works, and the Drive folder is created (on the first run) and shared with you.
- A batch returns real prices for `AAPL` and `MSFT` and skips an unknown ticker.
- Daily history for `AAPL` goes back years.

## End-to-end run

With the Google setup done, run the whole system the way production does, with
a short interval and two workers:

```bash
cp .env.development.example .env
# set GOOGLE_DRIVE_SHARE_WITH in .env, and for a quick test:
#   SCHEDULE_INTERVAL_SECONDS=120
#   WORKERS=2
docker compose up --build
```

Then check each part:

1. **Startup.** The logs show `Created Drive folder 'googlefinance-api'` (on the first start only) and `Spreadsheets will be created in Drive folder ...` with a link to it.
2. **Scheduling.** `Queued run ...: 20 tickers in 1 jobs` appears in the scheduler logs. To queue a run right away instead of waiting:
   ```bash
   docker compose exec scheduler python -m app.scheduler --once
   ```
3. **Collection.** A worker logs `Job 1 done: saved 20 quotes`, and a `googlefinance-api worker` spreadsheet appears in your Drive folder.
4. **The API**:
   ```bash
   curl http://localhost:8080/stocks/realtime/AAPL
   curl "http://localhost:8080/snapshots?start=$(date -u +%F)"
   curl http://localhost:8080/stocks/historical/AAPL | head -c 300
   ```
   Or open <http://localhost:8080/docs> to try them in the browser.
5. **The database**:
   ```bash
   docker compose exec db psql -U googlefinance -c \
     "SELECT status, count(*) FROM jobs GROUP BY 1;"
   docker compose exec db psql -U googlefinance -c \
     "SELECT ticker, collected_at, price FROM quotes ORDER BY collected_at DESC LIMIT 5;"
   ```

To start over with an empty database: `docker compose down -v`.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Set GOOGLE_DRIVE_SHARE_WITH to your Google account email` | Set it in `.env`, so the app can share its folder with you. |
| `Drive folder ... not found. Share it with ...` | You set `GOOGLE_DRIVE_FOLDER_ID`, but the ID is wrong or the folder isn't shared with the service account's email as Editor. |
| Can't find the folder in Drive | Look under **Shared with me**, not My Drive. The startup logs include a direct link. |
| `... is not a valid service account key` | `service-account.json` isn't a service account JSON key. Download a new key (step 4). |
| `... is a directory, not a key file` | The key file was missing when the containers started, so an empty directory was created in its place. Delete the `service-account.json` directory and put the key there. |
| `/stocks/historical` returns 503 | The API couldn't use the Google setup; its startup logs say why. |
| `Permission denied` reading files in containers (Fedora, RHEL) | SELinux: the Compose file labels its mounts (`selinux: z`). If you add mounts, label them too. |
| `Google API budget for this minute used up; waiting` | Normal when workers are busy; they continue in the next minute. If it's constant, lower `WORKERS` or `BATCH_SIZE`, or ask Google for more quota. |
| Google returns `403 ... quota` | Another app uses the same project's quota, or `GOOGLE_CALLS_PER_MINUTE` is above your real quota. |
| Jobs fail with `CalculationTimeout` | Google is slow to calculate the batch. Lower `BATCH_SIZE` or raise `CALCULATION_TIMEOUT_SECONDS`. |
| Tests stop with `must name a database ending in _test` | `TEST_DATABASE_URL` points at a real database. Use one whose name ends in `_test`. |
