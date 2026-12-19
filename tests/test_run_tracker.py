import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from operations import tracker


class FakeWorksheet:
    def __init__(self, rows):
        self.rows = rows
        self.updates = {}

    def get_all_values(self):
        return self.rows

    def update_acell(self, cell, value):
        self.updates[cell] = value


class FakeSheet:
    def __init__(self, worksheet):
        self._worksheet = worksheet

    def worksheet(self, name):
        return self._worksheet


class FakeClient:
    def __init__(self, sheet):
        self._sheet = sheet

    def open_by_key(self, key):
        return self._sheet


def build_rows(*rows):
    """19列レイアウトのヘッダー + 指定行を生成する。キーは0始まりの列index。"""
    header = [""] * 19
    data = []
    for columns in rows:
        row = [""] * 19
        for index, value in columns.items():
            row[index] = value
        data.append(row)
    return [header, *data]


class TestRunTracker(unittest.TestCase):
    def _run(self, rows, first_trade_day=("2026/12/09", 1234.0)):
        worksheet = FakeWorksheet(rows)
        client = FakeClient(FakeSheet(worksheet))
        with patch.object(tracker, "SPREADSHEET_ID", "dummy-id"), \
             patch.object(tracker, "service_account", return_value=client), \
             patch.object(tracker, "find_first_trade_day", return_value=first_trade_day):
            with redirect_stdout(io.StringIO()):
                tracker.run_tracker()
        return worksheet.updates

    def test_entry_and_exit_are_filled(self):
        rows = build_rows({1: "2026/12/07", 3: "2026/12/08", 5: "7203"})
        updates = self._run(rows)
        self.assertEqual(updates, {
            "C2": "2026/12/09",
            "M2": 1234.0,
            "E2": "2026/12/09",
            "P2": 1234.0,
        })

    def test_entry_only(self):
        rows = build_rows({1: "2026/12/07", 5: "7203"})
        updates = self._run(rows)
        self.assertEqual(updates, {"C2": "2026/12/09", "M2": 1234.0})

    def test_exit_only(self):
        rows = build_rows({3: "2026/12/08", 5: "7203"})
        updates = self._run(rows)
        self.assertEqual(updates, {"E2": "2026/12/09", "P2": 1234.0})

    def test_valid_values_are_not_overwritten(self):
        rows = build_rows({
            1: "2026/12/07",
            2: "2026/12/09",
            12: "1000",
            3: "2026/12/08",
            4: "2026/12/10",
            15: "1100",
            5: "7203",
        })
        updates = self._run(rows)
        self.assertEqual(updates, {})

    def test_missing_price_is_refilled(self):
        rows = build_rows({1: "2026/12/07", 2: "2026/12/09", 5: "7203"})
        updates = self._run(rows)
        self.assertEqual(updates.get("C2"), "2026/12/09")
        self.assertEqual(updates.get("M2"), 1234.0)

    def test_stale_entry_date_is_recalculated(self):
        rows = build_rows({1: "2026/12/07", 2: "2026/12/07", 12: "1000", 5: "7203"})
        updates = self._run(rows)
        self.assertEqual(updates.get("C2"), "2026/12/09")
        self.assertEqual(updates.get("M2"), 1234.0)

    def test_no_write_when_not_tradeable(self):
        rows = build_rows({1: "2026/12/07", 3: "2026/12/08", 5: "7203"})
        updates = self._run(rows, first_trade_day=(None, None))
        self.assertEqual(updates, {})

    def test_no_write_when_date_not_after_signal(self):
        rows = build_rows({1: "2026/12/07", 5: "7203"})
        updates = self._run(rows, first_trade_day=("2026/12/07", 999.0))
        self.assertEqual(updates, {})

    def test_rows_without_code_are_skipped(self):
        rows = build_rows({1: "2026/12/07", 3: "2026/12/08"})
        updates = self._run(rows)
        self.assertEqual(updates, {})

    def test_multiple_rows_use_correct_row_numbers(self):
        rows = build_rows(
            {1: "2026/12/07", 5: "7203"},
            {3: "2026/12/08", 5: "6758"},
        )
        updates = self._run(rows)
        self.assertEqual(updates.get("C2"), "2026/12/09")
        self.assertEqual(updates.get("E3"), "2026/12/09")
        self.assertNotIn("C3", updates)
        self.assertNotIn("E2", updates)


if __name__ == "__main__":
    unittest.main()
