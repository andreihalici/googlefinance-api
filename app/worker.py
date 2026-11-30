"""Worker: takes batches of tickers from the job queue and collects their quotes.

Run as many workers as you like (docker compose up --scale worker=N); they
coordinate through PostgreSQL. Each worker leases one reusable spreadsheet.
"""
import logging
import signal
import threading

from app import db
from app.collector import collect_batch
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
        self.spreadsheet_id = None
        # The lease outlives the longest job, so it can only expire if this worker dies.
        self.lease_seconds = settings.job_timeout_seconds + 60

    def lease_spreadsheet(self) -> str:
        spreadsheet_id = db.lease_sheet(self.pool, self.settings.worker_id, self.lease_seconds)
        if spreadsheet_id:
            log.info("Reusing spreadsheet %s", spreadsheet_id)
            return spreadsheet_id
        spreadsheet_id = self.client.create_spreadsheet("googlefinance-api worker")
        db.add_leased_sheet(self.pool, spreadsheet_id, self.settings.worker_id, self.lease_seconds)
        log.info("Created spreadsheet %s", spreadsheet_id)
        return spreadsheet_id

    def run_once(self) -> bool:
        """Process one job. Returns False if the queue was empty."""
        s = self.settings
        if not self.spreadsheet_id or not db.renew_sheet(self.pool, self.spreadsheet_id, s.worker_id,
                                                         self.lease_seconds):
            self.spreadsheet_id = self.lease_spreadsheet()

        job = db.claim_job(self.pool, s.worker_id, s.job_timeout_seconds, s.max_attempts)
        if not job:
            return False
        log.info("Job %s: %d tickers for run %s (attempt %d)",
                 job["id"], len(job["tickers"]), job["run_at"], job["attempts"])
        try:
            quotes = collect_batch(self.client, self.spreadsheet_id, job["tickers"],
                                   s.batch_size, s.calculation_timeout_seconds)
            db.save_quotes(self.pool, job["run_at"], quotes)
            db.finish_job(self.pool, job["id"], s.worker_id)
            log.info("Job %s done: saved %d quotes", job["id"], len(quotes))
        except Exception as error:
            log.error("Job %s failed", job["id"], exc_info=True)
            db.fail_job(self.pool, job["id"], s.worker_id, f"{type(error).__name__}: {error}", s.max_attempts)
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
            if self.spreadsheet_id:
                db.release_sheet(self.pool, self.spreadsheet_id, self.settings.worker_id)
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
