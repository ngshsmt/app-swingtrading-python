import datetime
import unittest
from unittest.mock import patch

import pandas as pd

from operations.trade_timing import (
    find_first_trade_day,
    is_after_signal,
    to_date,
)


class TestDateHelpers(unittest.TestCase):
    def test_to_date_valid(self):
        self.assertEqual(to_date("2026/12/07"), datetime.date(2026, 12, 7))
        self.assertEqual(to_date("2026-12-07"), datetime.date(2026, 12, 7))

    def test_to_date_empty(self):
        self.assertIsNone(to_date(""))
        self.assertIsNone(to_date(None))

    def test_is_after_signal_true(self):
        self.assertTrue(is_after_signal("2026/12/08", "2026/12/07"))
        self.assertTrue(is_after_signal("2026-12-08", "2026-12-07"))

    def test_is_after_signal_same_day(self):
        self.assertFalse(is_after_signal("2026/12/07", "2026/12/07"))

    def test_is_after_signal_before(self):
        self.assertFalse(is_after_signal("2026/12/06", "2026/12/07"))

    def test_is_after_signal_empty(self):
        self.assertFalse(is_after_signal("", "2026/12/07"))
        self.assertFalse(is_after_signal("2026/12/08", ""))


class TestFindFirstTradeDay(unittest.TestCase):
    def _make_df(self, rows):
        """rows: [(date_str, open, volume), ...]"""
        index = pd.to_datetime([d for d, _o, _v in rows])
        data = {
            "Open": [o for _d, o, _v in rows],
            "Volume": [v for _d, _o, v in rows],
        }
        return pd.DataFrame(data, index=index)

    @patch("operations.trade_timing.yf.download")
    def test_normal_next_day(self, mock_download):
        mock_download.return_value = self._make_df([
            ("2026-12-08", 13300.0, 549600),
            ("2026-12-09", 13500.0, 500000),
        ])
        d, p = find_first_trade_day("7550", "2026/12/07")
        self.assertEqual(d, "2026/12/08")
        self.assertEqual(p, 13300.0)

    @patch("operations.trade_timing.yf.download")
    def test_previous_day_fallback_is_ignored(self, mock_download):
        """
        yfinance が前営業日（シグナル日当日）のバーを返してきた場合、
        それを無視して翌営業日を採用すること。
        """
        mock_download.return_value = self._make_df([
            ("2026-12-07", 13125.0, 549600),  # シグナル日当日（前日バー相当）
            ("2026-12-08", 13300.0, 549600),
        ])
        d, p = find_first_trade_day("7550", "2026/12/07")
        self.assertEqual(d, "2026/12/08")
        self.assertEqual(p, 13300.0)

    @patch("operations.trade_timing.yf.download")
    def test_same_day_partial_bar_is_accepted(self, mock_download):
        """
        取引時間中に当日の暫定バーが返ってきた場合、その始値を採用する（日中実行）。
        """
        mock_download.return_value = self._make_df([
            ("2026-12-10", 3342.0, 6756400),
        ])
        d, p = find_first_trade_day("7203", "2026/12/09")
        self.assertEqual(d, "2026/12/10")
        self.assertEqual(p, 3342.0)

    @patch("operations.trade_timing.yf.download")
    def test_weekend_signal_next_monday(self, mock_download):
        mock_download.return_value = self._make_df([
            ("2026-12-07", 13125.0, 549600),  # 月曜
        ])
        d, p = find_first_trade_day("7550", "2026/12/04")  # 金曜シグナル
        self.assertEqual(d, "2026/12/07")
        self.assertEqual(p, 13125.0)

    @patch("operations.trade_timing.yf.download")
    def test_no_data_after_signal(self, mock_download):
        """シグナル日以降のデータがない場合は None を返す。"""
        mock_download.return_value = self._make_df([
            ("2026-12-07", 13125.0, 549600),
        ])
        d, p = find_first_trade_day("7550", "2026/12/07")
        self.assertIsNone(d)
        self.assertIsNone(p)

    @patch("operations.trade_timing.yf.download")
    def test_empty_dataframe(self, mock_download):
        mock_download.return_value = pd.DataFrame()
        d, p = find_first_trade_day("7550", "2026/12/07")
        self.assertIsNone(d)
        self.assertIsNone(p)

    @patch("operations.trade_timing.yf.download")
    def test_zero_volume_day_is_skipped(self, mock_download):
        mock_download.return_value = self._make_df([
            ("2026-12-08", 13300.0, 0),       # 寄らず（Volume=0）
            ("2026-12-09", 13500.0, 500000),  # 翌営業日
        ])
        d, p = find_first_trade_day("7550", "2026/12/07")
        self.assertEqual(d, "2026/12/09")
        self.assertEqual(p, 13500.0)


if __name__ == "__main__":
    unittest.main()
