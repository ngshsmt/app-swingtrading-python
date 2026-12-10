# operations/tracker_validate.py_v1.0.0
#
# リスク管理シートの日付不変条件（C > B, E > D）を検証する読み取り専用スクリプト。
# CI や定期監視で利用可能。違反がある場合は終了コード 1 を返す。
#
# 使い方:
#   python operations/tracker_validate.py

import os
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from gspread import service_account

# ローカル実行時はリポジトリ直下の .env を読み込む（CI では環境変数が優先される）
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID")
SHEET_NAME = os.environ.get("SHEET_NAME", "シート1(GAS連携中)")
SERVICE_ACCOUNT_FILE = os.environ.get("SERVICE_ACCOUNT_FILE", "service_account.json")


def main():
    if not SPREADSHEET_ID:
        print("エラー: SPREADSHEET_ID が設定されていません。.env または環境変数で設定してください。")
        sys.exit(1)

    gc = service_account(filename=SERVICE_ACCOUNT_FILE)
    sh = gc.open_by_key(SPREADSHEET_ID)
    worksheet = sh.worksheet(SHEET_NAME)

    records = worksheet.get_all_values()
    if len(records) <= 1:
        print("スプレッドシートにデータ行がありません。")
        sys.exit(0)

    header = records[0]
    data = records[1:]
    violations = []

    for idx, row in enumerate(data):
        row_num = idx + 2
        if len(row) < 19:
            row += [""] * (19 - len(row))

        entry_signal = row[1].strip()
        entry_date = row[2].strip()
        exit_signal = row[3].strip()
        exit_date = row[4].strip()
        code = row[5].strip()

        if not code:
            continue

        if entry_signal and entry_date:
            if pd.to_datetime(entry_date) <= pd.to_datetime(entry_signal):
                violations.append({
                    "row": row_num,
                    "code": code,
                    "type": "エントリー",
                    "signal_col": "B",
                    "signal_date": entry_signal,
                    "exec_col": "C",
                    "exec_date": entry_date,
                })

        if exit_signal and exit_date:
            if pd.to_datetime(exit_date) <= pd.to_datetime(exit_signal):
                violations.append({
                    "row": row_num,
                    "code": code,
                    "type": "手仕舞い",
                    "signal_col": "D",
                    "signal_date": exit_signal,
                    "exec_col": "E",
                    "exec_date": exit_date,
                })

    if not violations:
        print("日付不変条件（C > B, E > D）の違反はありません。")
        sys.exit(0)

    print(f"日付不変条件の違反: {len(violations)} 件")
    print("-" * 80)
    for v in violations:
        print(
            f"行 {v['row']:>3} ({v['code']}) {v['type']}: "
            f"{v['signal_col']}={v['signal_date']} >= {v['exec_col']}={v['exec_date']}"
        )
    print("-" * 80)
    print("`operations/backfill_tracker.py --apply` で修正できます。")
    sys.exit(1)


if __name__ == "__main__":
    main()
