# tracker.py_v1.1.0

import os
import datetime
from pathlib import Path

from dotenv import load_dotenv
from gspread import service_account

# 単体実行（python operations/tracker.py）とパッケージ参照（operations.tracker）の両対応
try:
    from trade_timing import find_first_trade_day, is_after_signal as _is_after_signal
except ImportError:  # pragma: no cover - 実行経路によって解決先が変わる
    from operations.trade_timing import find_first_trade_day, is_after_signal as _is_after_signal

# ローカル実行時はリポジトリ直下の .env を読み込む（CI では環境変数が優先される）
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# ==========================================
# 1. 環境変数・設定値
# ==========================================
SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID")
SHEET_NAME = os.environ.get("SHEET_NAME", "シート1(GAS連携中)")
SERVICE_ACCOUNT_FILE = os.environ.get("SERVICE_ACCOUNT_FILE", "service_account.json")

JST = datetime.timezone(datetime.timedelta(hours=9))


# ==========================================
# 2. メイン処理：スプレッドシートの追跡・更新
# ==========================================
def run_tracker():
    if not SPREADSHEET_ID:
        print("エラー: SPREADSHEET_ID が設定されていません。.env または環境変数で設定してください。")
        return

    # Google Sheets API 認証とシート取得
    try:
        gc = service_account(filename=SERVICE_ACCOUNT_FILE)
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet(SHEET_NAME)
    except Exception as e:
        import traceback

        print(f"Google Sheets 接続エラー [{type(e).__name__}]: {repr(e)}")
        traceback.print_exc()
        return

    # 全データ（A列〜S列）を取得
    records = worksheet.get_all_values()
    if len(records) <= 1:
        print("スプレッドシートにデータ行がありません。")
        return

    header = records[0]
    data_rows = records[1:]

    print(f"[{datetime.datetime.now(JST).strftime('%Y-%m-%d %H:%M:%S')}] スキャン開始 (対象行数: {len(data_rows)})")

    # 1行ずつ追跡対象（未確定セル or 誤値）があるか判定
    for idx, row in enumerate(data_rows):
        row_num = idx + 2  # ヘッダーが1行目のため、実際のシート行番号は idx + 2

        # 19列未満の空行はスキップ
        if len(row) < 19:
            row += [""] * (19 - len(row))

        # カラムマッピング (0始まりインデックス)
        # B(1): エントリー点灯日付, C(2): エントリー日付, D(3): 消灯日付, E(4): 手仕舞い日付
        # F(5): 銘柄コード, L(11): 想定エントリー価格, M(12): エントリー価格, P(15): 手仕舞い価格
        entry_signal_date = row[1].strip()
        entry_date = row[2].strip()
        exit_signal_date = row[3].strip()
        exit_date = row[4].strip()
        code = row[5].strip()
        entry_price = row[12].strip()
        exit_price = row[15].strip()

        if not code:
            continue

        # ----------------------------------------------------
        # A. エントリー追跡：点灯日(B列)があり、エントリー日付(C列)または価格(M列)が空欄、
        #    または C列 <= B列（誤値）の場合に再計算
        # ----------------------------------------------------
        entry_stale = not _is_after_signal(entry_date, entry_signal_date)
        if entry_signal_date and (not entry_date or not entry_price or entry_stale):
            print(f"行 {row_num} ({code}): エントリー寄り付き確認中 (点灯日: {entry_signal_date})...")
            if entry_stale:
                print(f"  -> 警告: C列={entry_date} が B列={entry_signal_date} 以前になっています。再計算します。")
            trade_date, open_price = find_first_trade_day(code, entry_signal_date)

            if trade_date and open_price and _is_after_signal(trade_date, entry_signal_date):
                # C列（エントリー日付）と M列（エントリー価格）をピンポイント更新
                worksheet.update_acell(f"C{row_num}", trade_date)
                worksheet.update_acell(f"M{row_num}", open_price)
                print(f" -> 【エントリー確定】 行 {row_num} ({code}): C列={trade_date}, M列={open_price}")
            elif entry_stale:
                print(f" -> 【保留】 行 {row_num} ({code}): 有効な翌営業日が取得できなかったため上書きしません")

        # ----------------------------------------------------
        # B. 手仕舞い追跡：消灯日(D列)があり、手仕舞い日付(E列)または価格(P列)が空欄、
        #    または E列 <= D列（誤値）の場合に再計算
        # ----------------------------------------------------
        exit_stale = not _is_after_signal(exit_date, exit_signal_date)
        if exit_signal_date and (not exit_date or not exit_price or exit_stale):
            print(f"行 {row_num} ({code}): 手仕舞い寄り付き確認中 (消灯日: {exit_signal_date})...")
            if exit_stale:
                print(f"  -> 警告: E列={exit_date} が D列={exit_signal_date} 以前になっています。再計算します。")
            trade_date, open_price = find_first_trade_day(code, exit_signal_date)

            if trade_date and open_price and _is_after_signal(trade_date, exit_signal_date):
                # E列（手仕舞い日付）と P列（手仕舞い価格）をピンポイント更新
                worksheet.update_acell(f"E{row_num}", trade_date)
                worksheet.update_acell(f"P{row_num}", open_price)
                print(f" -> 【手仕舞い確定】 行 {row_num} ({code}): E列={trade_date}, P列={open_price}")
            elif exit_stale:
                print(f" -> 【保留】 行 {row_num} ({code}): 有効な翌営業日が取得できなかったため上書きしません")

    print(f"[{datetime.datetime.now(JST).strftime('%Y-%m-%d %H:%M:%S')}] トラッキング処理完了。")


if __name__ == "__main__":
    run_tracker()
