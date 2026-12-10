# operations/backfill_tracker.py_v1.0.0
# DEVGAS-6 既存データ是正用スクリプト
#
# 使い方（dry-run）
#   python operations/backfill_tracker.py
#
# 使い方（本実行）
#   python operations/backfill_tracker.py --apply
#
# 対象: C列 <= B列、または E列 <= D列、または C/E/M/P が空欄の行。
# 上記に該当する行について、tracker と同じロジックで翌営業日始値を再計算し、
# シートへ書き込む（--apply 時）。

import argparse
import os
import sys

from gspread import service_account

# operations 配下から tracker の関数を使う
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tracker import (
    JST,
    SERVICE_ACCOUNT_FILE,
    SHEET_NAME,
    SPREADSHEET_ID,
    _is_after_signal,
    find_first_trade_day,
)


def build_proposal(code, signal_date, current_date, current_price, target_col_date, target_col_price, row_num):
    """
    1行分の更新提案を生成する。再計算結果が有効で、かつ current より正しい場合のみ辞書を返す。
    """
    if not signal_date:
        return None
    is_stale = not _is_after_signal(current_date, signal_date)
    needs_price = not current_price
    if not is_stale and not needs_price:
        return None

    trade_date, open_price = find_first_trade_day(code, signal_date)
    if not trade_date or not open_price:
        return None
    if not _is_after_signal(trade_date, signal_date):
        return None

    return {
        "row": row_num,
        "code": code,
        "type": "entry" if target_col_date == "C" else "exit",
        "signal_date": signal_date,
        "current_date": current_date,
        "current_price": current_price,
        "new_date": trade_date,
        "new_price": open_price,
        "date_cell": f"{target_col_date}{row_num}",
        "price_cell": f"{target_col_price}{row_num}",
    }


def main():
    parser = argparse.ArgumentParser(description="DEVGAS-6 既存データ是正スクリプト")
    parser.add_argument("--apply", action="store_true", help="dry-run ではなく実際にシートを更新する")
    args = parser.parse_args()

    if not SPREADSHEET_ID:
        print("エラー: SPREADSHEET_ID が設定されていません。.env または環境変数で設定してください。")
        sys.exit(1)

    gc = service_account(filename=SERVICE_ACCOUNT_FILE)
    sh = gc.open_by_key(SPREADSHEET_ID)
    worksheet = sh.worksheet(SHEET_NAME)

    records = worksheet.get_all_values()
    if len(records) <= 1:
        print("スプレッドシートにデータ行がありません。")
        return

    data_rows = records[1:]
    proposals = []

    for idx, row in enumerate(data_rows):
        row_num = idx + 2
        if len(row) < 19:
            row += [""] * (19 - len(row))

        entry_signal_date = row[1].strip()
        entry_date = row[2].strip()
        exit_signal_date = row[3].strip()
        exit_date = row[4].strip()
        code = row[5].strip()
        entry_price = row[12].strip()
        exit_price = row[15].strip()

        if not code:
            continue

        # エントリー側
        entry_prop = build_proposal(
            code, entry_signal_date, entry_date, entry_price, "C", "M", row_num
        )
        if entry_prop:
            proposals.append(entry_prop)

        # 手仕舞い側
        exit_prop = build_proposal(
            code, exit_signal_date, exit_date, exit_price, "E", "P", row_num
        )
        if exit_prop:
            proposals.append(exit_prop)

    if not proposals:
        print("是正が必要な行はありません。")
        return

    print(f"{'【dry-run】' if not args.apply else '【本実行】'} 更新対象: {len(proposals)} 件")
    print("-" * 80)
    for p in proposals:
        type_label = "エントリー" if p["type"] == "entry" else "手仕舞い"
        print(
            f"行 {p['row']:>3} ({p['code']}) {type_label}: "
            f"{p['date_cell']} {p['current_date'] or '(空)'} -> {p['new_date']}, "
            f"{p['price_cell']} {p['current_price'] or '(空)'} -> {p['new_price']}"
        )
    print("-" * 80)

    if not args.apply:
        print("\n※ これは dry-run です。--apply を付けて実行するとシートを更新します。")
        print("※ 価格が実約定と異なる行は、本実行後に手動で修正してください。")
        return

    # batch_update でまとめて更新
    batch = []
    for p in proposals:
        batch.append({"range": p["date_cell"], "values": [[p["new_date"]]]})
        batch.append({"range": p["price_cell"], "values": [[p["new_price"]]]})

    worksheet.batch_update(batch, value_input_option="USER_ENTERED")
    print(f"\n{len(proposals)} 件のセルを更新しました。")
    print("※ 価格が実約定と異なる行は、必要に応じて手動で修正してください。")


if __name__ == "__main__":
    main()
