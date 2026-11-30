"""A stand-in for SheetsClient: one spreadsheet whose tabs behave like Google
Sheets running GOOGLEFINANCE().

- Formula cells show "Loading..." for the first `loading_reads` reads after a write.
- Tickers starting with BAD return #N/A, like symbols Google doesn't know.
- Empty cells are dropped from the end of rows, as the real API does.
- Writing to or reading from a tab that doesn't exist fails with HTTP 400.
- With `throttled = True`, every attribute but the currency comes back #N/A,
  as when Google limits GOOGLEFINANCE() after heavy use.
"""
import itertools
import re
import threading
from unittest import mock

from googleapiclient.errors import HttpError

FORMULA = re.compile(r'^=GOOGLEFINANCE\("([^"]+)", "(\w+)"\)$')
HISTORY = re.compile(r'^=GOOGLEFINANCE\("([^"]+)", "all", ')
RANGE = re.compile(r"^'([^']+)'!?(.*)$")
CELLS = re.compile(r"^([A-Z]+)(\d*)(?::([A-Z]+)(\d*))?$")
_sheet_ids = itertools.count(100)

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


def column_number(letters):
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def bad_request(message):
    return HttpError(mock.Mock(status=400, reason=message), b"")


class FakeSheets:
    def __init__(self, before_call=lambda: None, loading_reads=1, spreadsheet_id="test-sheet"):
        self.before_call = before_call
        self.loading_reads = loading_reads
        self.spreadsheet_id = spreadsheet_id
        self.throttled = False
        self.title = "googlefinance-api"
        self.shared = True
        self.tabs = {"Sheet1": {"sheet_id": 0, "rows": 1000, "columns": 26, "cells": [], "reads": 0}}
        self.deleted_tabs = []
        self.calls = 0
        self._lock = threading.Lock()

    def _call(self):
        self.before_call()
        with self._lock:
            self.calls += 1

    def _tab(self, range_name):
        title, cells = RANGE.match(range_name).groups()
        if title not in self.tabs:
            raise bad_request(f"Unable to parse range: {range_name}")
        return self.tabs[title], cells

    def check_spreadsheet(self):
        self._call()
        if not self.shared:
            raise ValueError(f"Spreadsheet {self.spreadsheet_id} not found, or not shared with the service account")
        return self.title

    def list_tabs(self):
        self._call()
        keys = ("sheet_id", "rows", "columns", "frozen_rows", "frozen_columns")
        return {t: {k: tab.get(k, 0) for k in keys} for t, tab in self.tabs.items()}

    def add_tab(self, title, rows, columns=26, frozen_rows=0, frozen_columns=0):
        self._call()
        with self._lock:
            if title in self.tabs:
                raise bad_request(f'A sheet with the name "{title}" already exists')
            sheet_id = next(_sheet_ids)
            self.tabs[title] = {"sheet_id": sheet_id, "rows": rows, "columns": columns, "cells": [],
                                "reads": 0, "frozen_rows": frozen_rows, "frozen_columns": frozen_columns}
        return sheet_id

    def ensure_tab(self, title, rows, columns=26, frozen_rows=0, frozen_columns=0):
        tab = self.list_tabs().get(title)
        if tab is None:
            self.add_tab(title, rows, columns, frozen_rows, frozen_columns)
        else:
            self._call()
            self.tabs[title].update(rows=max(rows, tab["rows"]), columns=max(columns, tab["columns"]),
                                    frozen_rows=frozen_rows, frozen_columns=frozen_columns)

    def delete_tab(self, sheet_id):
        self._call()
        with self._lock:
            title = next(t for t, tab in self.tabs.items() if tab["sheet_id"] == sheet_id)
            del self.tabs[title]
            self.deleted_tabs.append(title)

    def write(self, range_name, rows):
        """Writes always start at A1 in this app, so the written rows are the whole grid."""
        self._call()
        tab, cells = self._tab(range_name)
        last_row = int(re.search(r"(\d+)$", cells).group(1)) if re.search(r"\d+$", cells) else len(rows)
        width = max((len(r) for r in rows), default=0)
        if last_row > tab["rows"] or width > tab["columns"]:
            raise bad_request(f"Range {range_name} exceeds grid limits")
        tab["cells"], tab["reads"] = rows, 0

    def read(self, range_name):
        self._call()
        tab, cells = self._tab(range_name)
        tab["reads"] += 1
        if tab["reads"] <= self.loading_reads:
            return [["Loading..."] for _ in tab["cells"]]

        written = tab["cells"]
        history = HISTORY.match(str(written[0][0])) if written and written[0] else None
        if history:
            if history.group(1).startswith("BAD"):
                return [["#N/A"]]
            return [["Date", "Open", "High", "Low", "Close", "Volume"],
                    [46351 + 2 / 3, 10.5, 11, 10, 10.75, 1234567],
                    [46352 + 2 / 3, 10.75, 12, 10.5, 11.5, 2345678]]

        # Evaluate the whole grid as Sheets would, then cut out the requested range.
        grid = []
        for row in written:
            values = []
            for cell in row:
                formula = FORMULA.match(str(cell))
                if formula and self.throttled and formula.group(2) != "currency":
                    values.append("#N/A")
                elif formula:
                    values.append(fake_value(*formula.groups()))
                else:  # a leading ' marks text and isn't part of the value
                    values.append(cell[1:] if isinstance(cell, str) and cell.startswith("'") else cell)
            grid.append(values)
        first_col, first_row, last_col, last_row = CELLS.match(cells).groups()
        c1, c2 = column_number(first_col), column_number(last_col or first_col)
        r1, r2 = int(first_row or 1), int(last_row or len(grid))
        rows = []
        for row in grid[r1 - 1:r2]:
            values = row[c1 - 1:c2]
            while values and values[-1] == "":
                values.pop()
            rows.append(values)
        while rows and not rows[-1]:
            rows.pop()
        return rows
