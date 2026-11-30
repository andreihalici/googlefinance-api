"""A stand-in for SheetsClient that behaves like Google Sheets running GOOGLEFINANCE().

- Each formula row shows "Loading..." for the first `loading_reads` reads.
- Tickers starting with BAD return #N/A, like symbols Google doesn't know.
- Empty cells are dropped from the end of rows, as the real API does.
"""
import itertools
import re
import threading

FORMULA = re.compile(r'^=GOOGLEFINANCE\("([^"]+)", "(\w+)"\)$')
HISTORY = re.compile(r'^=GOOGLEFINANCE\("([^"]+)", "all", ')
_ids = itertools.count(1)

# 2026-11-27 16:00:00 as a Sheets serial number (days since 1899-12-30).
TRADETIME_SERIAL = 46353 + 2 / 3


def fake_value(ticker: str, attribute: str):
    if ticker.startswith("BAD"):
        return "#N/A"
    if attribute == "tradetime":
        return TRADETIME_SERIAL
    if attribute == "currency":
        return "USD"
    if attribute == "beta":
        return ""  # an attribute Google has no value for
    return sum(map(ord, ticker)) + len(attribute) + 0.25


class FakeSheets:
    def __init__(self, before_call=lambda: None, loading_reads=1):
        self.before_call = before_call
        self.loading_reads = loading_reads
        self.sheets = {}
        self.deleted = []
        self.calls = 0
        self.folder_id = "test-folder"
        # Drive folders this account can see: {id: {"name": ..., "owned": bool, "shared_with": set}}
        self.folders = {"test-folder": {"name": "googlefinance-api", "owned": False, "shared_with": set()}}
        self._lock = threading.Lock()

    def _call(self):
        self.before_call()
        with self._lock:
            self.calls += 1

    def check_folder(self):
        self._call()
        if self.folder_id not in self.folders:
            raise ValueError(f"Drive folder {self.folder_id} not found")
        return self.folders[self.folder_id]["name"]

    def find_own_folder(self, name):
        self._call()
        return next((fid for fid, f in self.folders.items() if f["name"] == name and f["owned"]), None)

    def create_folder(self, name):
        self._call()
        with self._lock:
            folder_id = f"folder-{next(_ids)}"
            self.folders[folder_id] = {"name": name, "owned": True, "shared_with": set()}
        return folder_id

    def share_folder(self, folder_id, emails):
        self._call()
        shared = self.folders[folder_id]["shared_with"]
        added = [e for e in emails if e.lower() not in shared]
        shared.update(e.lower() for e in added)
        return added

    def create_spreadsheet(self, title):
        self._call()
        spreadsheet_id = f"sheet-{next(_ids)}"
        self.sheets[spreadsheet_id] = {"cells": [], "reads": 0}
        return spreadsheet_id

    def delete_spreadsheet(self, spreadsheet_id):
        self._call()
        self.deleted.append(spreadsheet_id)
        del self.sheets[spreadsheet_id]

    def write(self, spreadsheet_id, range_name, rows):
        self._call()
        self.sheets[spreadsheet_id] = {"cells": rows, "reads": 0}

    def read(self, spreadsheet_id, range_name):
        self._call()
        sheet = self.sheets[spreadsheet_id]
        sheet["reads"] += 1
        cells = sheet["cells"]
        if sheet["reads"] <= self.loading_reads:
            return [["Loading..."] for _ in cells]

        history = HISTORY.match(str(cells[0][0])) if cells and cells[0] else None
        if history:
            if history.group(1).startswith("BAD"):
                return [["#N/A"]]
            return [["Date", "Open", "High", "Low", "Close", "Volume"],
                    [46351 + 2 / 3, 10.5, 11, 10, 10.75, 1234567],
                    [46352 + 2 / 3, 10.75, 12, 10.5, 11.5, 2345678]]

        wanted = int(re.search(r"(\d+)$", range_name).group(1))
        rows = []
        for row in cells[:wanted]:
            values = [fake_value(*FORMULA.match(f).groups()) if FORMULA.match(f) else "" for f in row]
            while values and values[-1] == "":
                values.pop()
            rows.append(values)
        while rows and not rows[-1]:
            rows.pop()
        return rows
