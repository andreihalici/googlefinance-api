"""Worker: takes batches of tickers from the job queue and collects their quotes.

Run as many workers as you like (docker compose up --scale worker=N); they
coordinate through PostgreSQL. Each worker leases one reusable tab in the
app's spreadsheet.
"""
import logging
import secrets
import signal
import threading

from app import db
from app.collector import BATCH_COLUMNS, GoogleThrottled, batch_tab_rows, collect_batch
from app.config import Settings
from app.runtime import open_database, setup_logging, sheets_client

log = logging.getLogger("worker")

IDLE_SECONDS = 5


class Worker:
    def __init__(self, settings: Settings, pool, client):
        self.settings = settings
        self.pool = pool
        self.client = client
        self.stop = threading.Event()
        self.tab = None
        self.tab_checked = False
        # The lease outlives the longest job, so it can only expire if this worker dies.
        self.lease_seconds = settings.job_timeout_seconds + 60

    @property
    def spreadsheet_id(self) -> str:
        return self.client.spreadsheet_id

    def lease_tab(self) -> str:
        s = self.settings
        tab = db.lease_tab(self.pool, self.spreadsheet_id, s.worker_id, self.lease_seconds)
        if tab:
            log.info("Reusing tab %s", tab)
        else:
            tab = self.adopt_tab() or self.new_tab()
        self.tab_checked = False
        return tab

    def adopt_tab(self) -> str | None:
        """Take over a worker tab the database doesn't know about, e.g. after the database
        was reset, so old tabs are reused instead of piling up in the spreadsheet."""
        for title in self.client.list_tabs():
            if title.startswith("worker-") and db.add_leased_tab(
                    self.pool, self.spreadsheet_id, title, self.settings.worker_id, self.lease_seconds):
                log.info("Adopted existing tab %s", title)
                return title
        return None

    def new_tab(self) -> str:
        while True:
            tab = f"worker-{secrets.token_hex(3)}"
            if db.add_leased_tab(self.pool, self.spreadsheet_id, tab, self.settings.worker_id, self.lease_seconds):
                log.info("Using new tab %s", tab)
                return tab

    def run_once(self) -> bool:
        """Process one job. Returns False if the queue was empty."""
        s = self.settings
        if not self.tab or not db.renew_tab(self.pool, self.spreadsheet_id, self.tab, s.worker_id,
                                            self.lease_seconds):
            self.tab = self.lease_tab()
        if not self.tab_checked:
            # Creates the tab if it's new, or if someone deleted it in the spreadsheet.
            self.client.ensure_tab(self.tab, rows=batch_tab_rows(s.batch_size), columns=BATCH_COLUMNS,
                                   frozen_rows=1, frozen_columns=1)
            self.tab_checked = True

        job = db.claim_job(self.pool, s.worker_id, s.job_timeout_seconds, s.max_attempts)
        if not job:
            return False
        log.info("Job %s: %d tickers for run %s (attempt %d)",
                 job["id"], len(job["tickers"]), job["run_at"], job["attempts"])
        try:
            quotes = collect_batch(self.client, self.tab, job["tickers"],
                                   s.batch_size, s.calculation_timeout_seconds)
            db.save_quotes(self.pool, job["run_at"], quotes)
            db.finish_job(self.pool, job["id"], s.worker_id)
            log.info("Job %s done: saved %d quotes", job["id"], len(quotes))
        except Exception as error:
            delay = s.retry_delay_seconds * 2 ** (job["attempts"] - 1)
            if isinstance(error, GoogleThrottled):
                log.warning("Job %s throttled by Google (%s); retrying in %ds", job["id"], error, delay)
            else:
                log.error("Job %s failed; retrying in %ds", job["id"], delay, exc_info=True)
            db.fail_job(self.pool, job["id"], s.worker_id, f"{type(error).__name__}: {error}",
                        s.max_attempts, retry_delay_seconds=delay)
            self.tab_checked = False  # the tab may have been deleted; check before the next job
            if isinstance(error, GoogleThrottled):
                # Give Google a break before the next batch too.
                self.stop.wait(s.retry_delay_seconds)
        return True

    def run(self) -> None:
        log.info("Worker %s started", self.settings.worker_id)
        try:
            while not self.stop.is_set():
                try:
                    if not self.run_once():
                        self.stop.wait(IDLE_SECONDS)
                except Exception:
                    # e.g. the database or Google is briefly unreachable; try again shortly
                    log.error("Worker loop error", exc_info=True)
                    self.stop.wait(IDLE_SECONDS)
        finally:
            if self.tab:
                db.release_tab(self.pool, self.spreadsheet_id, self.tab, self.settings.worker_id)
            log.info("Worker %s stopped", self.settings.worker_id)


def main() -> None:
    setup_logging()
    settings = Settings()
    pool = open_database(settings)
    try:
        worker = Worker(settings, pool, sheets_client(settings, pool))
        # docker stop sends SIGTERM: finish the current job, then exit cleanly.
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: worker.stop.set())
        worker.run()
    finally:
        pool.close()


if __name__ == "__main__":
    main()
