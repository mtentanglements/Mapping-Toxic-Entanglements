"""
sheet_io.py - read the sheet's tabs, add newly found places, and write each row's check result back.

Two sources, same interface:
  GoogleSheet  the live Google Sheet, through a Google service account (used by the GitHub workflow)
  LocalFiles   CSV files on your computer (for trying things out without Google)
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from places import PLACES_COLUMNS, starter_rows


def _records(values: list[list[str]]) -> tuple[list[str], list[dict]]:
    if not values:
        return [], []
    header = [h.strip() for h in values[0]]
    rows = []
    for v in values[1:]:
        v = list(v) + [""] * (len(header) - len(v))
        rows.append({h: v[i] for i, h in enumerate(header) if h})
    return header, rows


class GoogleSheet:
    def __init__(self, sheet_id: str, service_account_json: str, data_tab: str, places_tab: str):
        import gspread

        try:
            info = json.loads(service_account_json)
        except json.JSONDecodeError:
            raise SystemExit("The GOOGLE_SERVICE_ACCOUNT_JSON secret isn't valid JSON. Paste the whole key file into it again.")
        self.robot = info.get("client_email", "the service account")
        client = gspread.service_account_from_dict(info)
        try:
            self.book = client.open_by_key(sheet_id)
        except (gspread.exceptions.APIError, PermissionError) as e:
            raise SystemExit(f"Couldn't open the Google Sheet ({e}). Check that the sheet is shared with "
                             f"{self.robot} as an Editor, and that the Google Sheets API is enabled.")
        self.data_tab, self.places_tab = data_tab, places_tab

    def read_data(self) -> tuple[list[str], list[dict]]:
        import gspread
        try:
            ws = self.book.worksheet(self.data_tab)
        except gspread.exceptions.WorksheetNotFound:
            raise SystemExit(f"The sheet has no tab called '{self.data_tab}'. Rename it back, or change data_tab in config.json.")
        return _records(ws.get_all_values())

    def read_tab(self, name: str) -> list[dict] | None:
        """Rows of an optional tab, or None if the sheet has no such tab."""
        import gspread
        try:
            return _records(self.book.worksheet(name).get_all_values())[1]
        except gspread.exceptions.WorksheetNotFound:
            return None

    def write_results(self, tab: str, header: str, results: dict[int, str], default: str = "") -> None:
        """Fill one column (found or added by its header) with a message per sheet row; other rows get `default`."""
        import gspread
        from gspread.utils import rowcol_to_a1
        try:
            ws = self.book.worksheet(tab)
        except gspread.exceptions.WorksheetNotFound:
            return
        values = ws.get_all_values()
        if not values:
            return
        head = values[0]
        if header in head:
            col = head.index(header) + 1
        else:
            col = len(head) + 1
            if col > ws.col_count:
                ws.add_cols(col - ws.col_count)
            ws.update(range_name=rowcol_to_a1(1, col), values=[[header]], value_input_option="RAW")
        last = max([i + 1 for i, row in enumerate(values) if any(c.strip() for c in row[:col - 1])] + [1])
        if last < 2:
            return
        column = [[results.get(r, default if any(c.strip() for c in values[r - 1][:col - 1]) else "")]
                  for r in range(2, last + 1)]
        ws.update(range_name=f"{rowcol_to_a1(2, col)}:{rowcol_to_a1(last, col)}", values=column, value_input_option="RAW")

    def _places_ws(self):
        import gspread
        try:
            return self.book.worksheet(self.places_tab)
        except gspread.exceptions.WorksheetNotFound:
            ws = self.book.add_worksheet(title=self.places_tab, rows=200, cols=len(PLACES_COLUMNS))
            rows = [PLACES_COLUMNS] + [[r[c] for c in PLACES_COLUMNS] for r in starter_rows()]
            ws.update(range_name="A1", values=rows, value_input_option="RAW")
            return ws

    def read_places(self) -> list[dict]:
        return _records(self._places_ws().get_all_values())[1]

    def add_places(self, rows: list[dict]) -> None:
        if rows:
            # RAW keeps numbers as typed text, so the sheet's locale can't turn 14.64 into 1464
            self._places_ws().append_rows([[r[c] for c in PLACES_COLUMNS] for r in rows],
                                          value_input_option="RAW", table_range="A1")


class LocalFiles:
    def __init__(self, data_csv: Path, places_csv: Path, tabs: dict[str, Path] | None = None):
        self.data_csv, self.places_csv, self.tabs = data_csv, places_csv, tabs or {}
        self.results: dict[str, dict[int, str]] = {}      # what would be written back, for tests

    def write_results(self, tab: str, header: str, results: dict[int, str], default: str = "") -> None:
        self.results[tab] = results

    def read_tab(self, name: str) -> list[dict] | None:
        path = self.tabs.get(name)
        if not path or not path.exists():
            return None
        with path.open(encoding="utf-8-sig", newline="") as f:
            return _records(list(csv.reader(f)))[1]

    def read_data(self) -> tuple[list[str], list[dict]]:
        with self.data_csv.open(encoding="utf-8-sig", newline="") as f:
            return _records(list(csv.reader(f)))

    def read_places(self) -> list[dict]:
        if not self.places_csv.exists():
            self._write(starter_rows())
        with self.places_csv.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    def add_places(self, rows: list[dict]) -> None:
        if rows:
            self._write(self.read_places() + rows)

    def _write(self, rows: list[dict]) -> None:
        with self.places_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=PLACES_COLUMNS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
