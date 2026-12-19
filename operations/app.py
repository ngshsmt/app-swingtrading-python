# app.py_v1.2.0

import os
import json
import datetime
import requests
import numpy as np
import pandas as pd
import yfinance as yf
import streamlit as st
import plotly.graph_objects as go
from st_aggrid import AgGrid, GridOptionsBuilder, JsCode
from dotenv import load_dotenv
from gspread import service_account, service_account_from_dict

# 翌営業日（寄り付き成立日）・始値の解決モジュール
try:
    from trade_timing import fetch_price_history, resolve_first_trade_day, to_date as _trade_to_date
except ImportError:  # pragma: no cover - 実行経路によって解決先が変わる
    from operations.trade_timing import fetch_price_history, resolve_first_trade_day, to_date as _trade_to_date

# ローカル実行時はリポジトリ直下の .env を読み込む（Cloud では Secrets / 環境変数を使用）
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))


def _get_config(key):
    """設定値を 環境変数 → Streamlit secrets の順で取得する。"""
    value = os.environ.get(key)
    if value:
        return value
    try:
        if key in st.secrets:
            return st.secrets[key]
    except Exception:
        pass
    return None


def _get_gspread_client():
    """gspread クライアントを取得する（Streamlit secrets → 環境変数 → ファイルの順で解決）。"""
    # 1) Streamlit secrets の [gcp_service_account] テーブル（Community Cloud 推奨）
    try:
        if "gcp_service_account" in st.secrets:
            return service_account_from_dict(dict(st.secrets["gcp_service_account"]))
    except Exception:
        pass

    # 2) サービスアカウントJSON文字列（CI/Cloud の GCP_SA_KEY 等）
    sa_json = None
    try:
        if "GCP_SA_KEY" in st.secrets:
            sa_json = st.secrets["GCP_SA_KEY"]
    except Exception:
        pass
    if not sa_json:
        sa_json = os.environ.get("GCP_SA_KEY")
    if sa_json:
        try:
            return service_account_from_dict(json.loads(sa_json))
        except Exception:
            pass

    # 3) 明示ファイル（SERVICE_ACCOUNT_FILE）または既定候補
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = []
    sa_file = os.environ.get("SERVICE_ACCOUNT_FILE")
    if sa_file:
        candidates.append(sa_file)
    candidates.extend([
        os.path.join(repo_root, "service_account.json"),
        "service_account.json",
        os.path.expanduser("~/.config/gspread/service_account.json"),
    ])
    for path in candidates:
        if path and os.path.exists(path):
            return service_account(filename=path)

    # 4) gspread 既定の解決（見つからなければ例外）
    return service_account()

# ==========================================
# 1. ページ基本設定 (高密度・エンタープライズスタイル & 高視認性)
# ==========================================
st.set_page_config(
    page_title="銘柄選定精度 比較分析ダッシュボード",
    layout="wide",
    initial_sidebar_state="collapsed"
)

st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=BIZ+UDGothic:wght@400;700&display=swap');

    html, body, .stApp,
    .stApp div, .stApp span, .stApp button, .stApp input {
        font-family: 'BIZ UDGothic', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif !important;
        color: #111827;
        font-size: 16px !important;
    }
    
    * {
        border-radius: 0px !important;
    }
    
    .block-container {
        padding-top: 2.5rem !important;
        padding-bottom: 2rem !important;
        padding-left: 1.5rem !important;
        padding-right: 1.5rem !important;
        max-width: 100% !important;
    }
    
    .app-header {
        background-color: #1e293b;
        color: #ffffff !important;
        padding: 10px 18px;
        margin-bottom: 14px;
        display: flex;
        justify-content: space-between;
        align-items: center;
    }
    .app-title {
        font-size: 20px !important;
        font-weight: 700;
        letter-spacing: 0.5px;
        color: #ffffff !important;
    }
    .app-sync-time {
        font-size: 16px !important;
        color: #ffffff !important;
    }

    .section-header {
        font-size: 18px !important;
        font-weight: 700;
        color: #111827;
        margin-bottom: 8px;
        padding-left: 8px;
        border-left: 4px solid #059669;
    }
    
    .kpi-card {
        background-color: #ffffff;
        border: 1px solid #374151;
        padding: 10px 14px;
        height: 100%;
    }
    .kpi-title {
        font-size: 16px !important;
        color: #374151;
        font-weight: 700;
        margin-bottom: 6px;
    }
    .kpi-value-user {
        font-size: 26px !important;
        font-weight: 700;
        color: #059669;
        font-family: "Courier New", Consolas, monospace !important;
    }
    .kpi-value-bm {
        font-size: 16px !important;
        color: #6b7280;
        font-family: "Courier New", Consolas, monospace !important;
    }
    .kpi-diff {
        font-size: 16px !important;
        font-weight: 700;
        margin-top: 4px;
    }
    .diff-positive { color: #059669; }
    .diff-negative { color: #dc2626; }

    .annotation-text {
        font-size: 16px !important;
        color: #4b5563;
        font-weight: 700;
        margin-top: 6px;
        margin-bottom: 6px;
        background-color: #f3f4f6;
        padding: 6px 10px;
        border-left: 3px solid #6b7280;
    }

    .stButton > button {
        border: 1px solid #059669 !important;
        background-color: #ffffff !important;
        color: #059669 !important;
        font-weight: 700 !important;
        font-size: 16px !important;
        padding: 4px 12px !important;
        height: 38px !important;
        width: 100% !important;
    }
    .stButton > button:hover:not(:disabled) {
        background-color: #059669 !important;
        color: #ffffff !important;
    }
    .stButton > button:disabled {
        opacity: 0.4 !important;
        cursor: not-allowed !important;
        border-color: #9ca3af !important;
        color: #9ca3af !important;
        background-color: #f3f4f6 !important;
    }

    .mono-val {
        font-family: "Courier New", Consolas, monospace !important;
    }
</style>
""", unsafe_allow_html=True)

# ==========================================
# 2. データ取得 & 照合処理 (Notion & Google Sheets)
# ==========================================
NOTION_API_KEY = _get_config("NOTION_API_KEY")
NOTION_DATABASE_ID = _get_config("NOTION_DATABASE_ID")
SPREADSHEET_ID = _get_config("SPREADSHEET_ID")

@st.cache_data(ttl=300)
def fetch_latest_close_prices(codes):
    """未決済銘柄の直近営業日終値を yfinance からバッチ取得"""
    prices = {}
    if not codes:
        return prices
    for code in codes:
        try:
            ticker = yf.Ticker(f"{code}.T")
            hist = ticker.history(period="5d")
            if not hist.empty:
                prices[code] = float(hist["Close"].iloc[-1])
        except Exception:
            continue
    return prices

@st.cache_data(ttl=1800, show_spinner=False)
def fetch_bm_price_history(code, start_date_str, end_date_str):
    # 全シグナル(BM)の翌営業日始値算出用に、銘柄ごとの日足をキャッシュ付きで取得する。
    return fetch_price_history(code, start_date_str, end_date_str)


def _to_num(value):
    """スプレッドシートの数値セルを安全に float 化（カンマ・記号・空欄対応）。"""
    if value is None:
        return np.nan
    s = str(value).strip()
    if s in ("", "None", "nan", "NaN", "NaT", "-", "－", "—"):
        return np.nan
    s = s.replace(",", "").replace("，", "").replace("￥", "").replace("¥", "").replace("%", "").strip()
    if s in ("", "-", "－"):
        return np.nan
    try:
        return float(s)
    except (TypeError, ValueError):
        return np.nan

def _norm_date_key(value):
    """日付文字列を突合キー 'YYYY-MM-DD' に正規化（不能なら空文字）。"""
    s = str(value).strip()
    if not s or s in ("None", "nan", "NaN", "NaT"):
        return ""
    d = pd.to_datetime(s, errors="coerce")
    return d.strftime("%Y-%m-%d") if pd.notna(d) else ""

def attach_unrealized_returns(df, latest_prices):
    """未決済レコードの return_pct を直近終値ベースの含み損益率で更新"""
    if df.empty:
        return df
    df = df.copy()
    df["unrealized_calculated"] = False

    mask = df["exit_date"].isna()
    df.loc[mask, "latest_price"] = df.loc[mask, "code"].map(latest_prices)
    df.loc[mask, "return_pct"] = np.nan

    calc_mask = mask & df["latest_price"].notna() & df["entry_price"].notna() & (df["entry_price"] > 0)
    long_mask = calc_mask & (df["signal"] == "Long")
    short_mask = calc_mask & (df["signal"] == "Short")

    df.loc[long_mask, "return_pct"] = ((df.loc[long_mask, "latest_price"] - df.loc[long_mask, "entry_price"]) / df.loc[long_mask, "entry_price"]) * 100
    df.loc[short_mask, "return_pct"] = ((df.loc[short_mask, "entry_price"] - df.loc[short_mask, "latest_price"]) / df.loc[short_mask, "entry_price"]) * 100
    df.loc[calc_mask, "unrealized_calculated"] = True

    return df

def _apply_next_open_basis(df_bm):
    # ベンチマーク(df_bm)の約定日・約定価格を「翌営業日（寄り付き成立日）の始値」基準へ変換する。
    if df_bm.empty:
        return df_bm

    df_bm = df_bm.copy()
    jst = datetime.timezone(datetime.timedelta(hours=9))
    today_jst = datetime.datetime.now(jst).date()
    end_date_str = (today_jst + datetime.timedelta(days=1)).strftime("%Y-%m-%d")

    # 銘柄ごとに、必要な最小シグナル日から最新までの日足を 1 回だけ取得する
    histories = {}
    for code, group in df_bm.groupby("code"):
        signal_dates = []
        for val in list(group["signal_entry_date"]) + list(group["signal_exit_date"]):
            d = _trade_to_date(val)
            if d is not None:
                signal_dates.append(d)
        if not signal_dates:
            continue
        start_date_str = min(signal_dates).strftime("%Y-%m-%d")
        histories[code] = fetch_bm_price_history(code, start_date_str, end_date_str)

    entry_dates, entry_prices, exit_dates, exit_prices = [], [], [], []
    returns, holds = [], []

    for _, row in df_bm.iterrows():
        hist = histories.get(row["code"])
        has_hist = hist is not None and not hist.empty

        sig_in = _trade_to_date(row.get("signal_entry_date"))
        sig_out = _trade_to_date(row.get("signal_exit_date"))

        if has_hist and sig_in is not None:
            exec_in_date, exec_in_price = resolve_first_trade_day(hist, sig_in)
        else:
            exec_in_date, exec_in_price = None, None

        if has_hist and sig_out is not None:
            exec_out_date, exec_out_price = resolve_first_trade_day(hist, sig_out)
        else:
            exec_out_date, exec_out_price = None, None

        entry_dates.append(exec_in_date)
        entry_prices.append(exec_in_price)
        exit_dates.append(exec_out_date)
        exit_prices.append(exec_out_price)

        if exec_in_date and exec_out_date and exec_in_price and exec_out_price and float(exec_in_price) > 0:
            if row["signal"] == "Long":
                ret = ((float(exec_out_price) - float(exec_in_price)) / float(exec_in_price)) * 100
            else:
                ret = ((float(exec_in_price) - float(exec_out_price)) / float(exec_in_price)) * 100
            d_in = pd.to_datetime(exec_in_date, errors="coerce")
            d_out = pd.to_datetime(exec_out_date, errors="coerce")
            hold = (d_out - d_in).days if pd.notna(d_in) and pd.notna(d_out) else np.nan
        elif exec_out_date:
            # 手仕舞いは解決できたがエントリー約定日が未確定 → 計算対象外
            ret = np.nan
            hold = np.nan
        else:
            # 未決済（手仕舞い未発生）。含み損益計算のために一旦 0/0 とする。
            ret = 0.0
            hold = 0

        returns.append(ret)
        holds.append(hold)

    df_bm["entry_date"] = entry_dates
    df_bm["entry_price"] = entry_prices
    df_bm["exit_date"] = exit_dates
    df_bm["exit_price"] = exit_prices
    df_bm["return_pct"] = returns
    df_bm["holding_days"] = holds

    return df_bm

@st.cache_data(ttl=300)
def load_and_process_data():
    """Notion DB (全シグナル) と スプレッドシート (実トレード) からデータを取得・照合"""
    
    # A. Notion DB から全シグナルレコードを全件取得
    raw_notion = []
    if NOTION_API_KEY and NOTION_DATABASE_ID:
        url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
        headers = {
            "Authorization": f"Bearer {NOTION_API_KEY}",
            "Content-Type": "application/json",
            "Notion-Version": "2022-06-28"
        }
        has_more = True
        next_cursor = None
        
        while has_more:
            payload = {"page_size": 100}
            if next_cursor:
                payload["start_cursor"] = next_cursor
            res = requests.post(url, headers=headers, json=payload)
            if res.status_code == 200:
                data = res.json()
                for page in data.get("results", []):
                    props = page.get("properties", {})
                    title_text = props.get("銘柄", {}).get("title", [{}])[0].get("plain_text", "")
                    code_match = title_text.split(" ")[0] if title_text else ""
                    
                    entry_date = props.get("日付", {}).get("date", {}).get("start")
                    signal = props.get("シグナル", {}).get("select", {}).get("name")
                    close_price = props.get("終値", {}).get("number")
                    stop_loss = props.get("想定損切り価格", {}).get("number")
                    status_val = props.get("ステータス", {}).get("status", {}).get("name") if props.get("ステータス", {}).get("status") else "未対応"
                    
                    if entry_date and code_match:
                        raw_notion.append({
                            "code": str(code_match).strip(),
                            "date": str(entry_date).strip(),
                            "signal": signal,
                            "price": close_price,
                            "stop_loss": stop_loss,
                            "status": status_val
                        })
                has_more = data.get("has_more", False)
                next_cursor = data.get("next_cursor")
            else:
                has_more = False

    df_raw = pd.DataFrame(raw_notion)
    if df_raw.empty:
        df_raw = pd.DataFrame(columns=["code", "date", "signal", "price", "stop_loss", "status"])

    # B. Notionシグナルのペアリング（1トレード＝1行化）
    bm_trades = []
    if not df_raw.empty:
        for code, group in df_raw.groupby("code"):
            group = group.sort_values("date")
            current = None
            for _, row in group.iterrows():
                sig = row["signal"]
                if sig in ["Long", "Short"]:
                    if current:
                        bm_trades.append(current)
                    current = {
                        "code": code,
                        "signal": sig,
                        "entry_date": row["date"],
                        "signal_entry_date": row["date"],
                        "exit_date": None,
                        "signal_exit_date": None,
                        "entry_price": row["price"],
                        "exit_price": None,
                        "stop_loss": row["stop_loss"],
                        "status": row.get("status", "未対応"),
                        "adoption": "採用" if row.get("status") in ["注文済", "転記済", "採用"] else "見送り",
                        "return_pct": 0.0,
                        "holding_days": 0
                    }
                elif sig in ["Exit L", "Exit S"] and current:
                    current["exit_date"] = row["date"]
                    current["signal_exit_date"] = row["date"]
                    current["exit_price"] = row["price"]
                    bm_trades.append(current)
                    current = None

            if current:
                bm_trades.append(current)

    df_bm = pd.DataFrame(bm_trades)
    if df_bm.empty:
        df_bm = pd.DataFrame(columns=["code", "signal", "entry_date", "signal_entry_date", "exit_date", "signal_exit_date", "entry_price", "exit_price", "stop_loss", "status", "adoption", "return_pct", "holding_days"])

    # シグナル点灯日ベースでペアリングした後、約定日・約定価格を翌営業日始値基準へ変換する
    df_bm = _apply_next_open_basis(df_bm)

    # C. Googleスプレッドシート（リスク管理シート）データの取得
    try:
        gc = _get_gspread_client()
        sh = gc.open_by_key(SPREADSHEET_ID)
        worksheet = sh.worksheet("シート1(GAS連携中)")
        records = worksheet.get_all_records()
        df_user_raw = pd.DataFrame(records)
        
        # 必須ヘッダの存在確認（欠落時は無言の全0にせず明示通知）
        if not df_user_raw.empty:
            required_cols = ["エントリー日付", "手仕舞い日付", "銘柄コード", "エントリー点灯日付（注文前日）"]
            missing_cols = [c for c in required_cols if c not in df_user_raw.columns]
            if missing_cols:
                st.warning("リスク管理シートに必要な列が見つかりません: " + ", ".join(missing_cols))

        user_trades = []
        for _, row in df_user_raw.iterrows():
            try:
                # 実約定日（C/E）。C 未記入＝実トレードなしとして除外する。
                e_date = str(row.get("エントリー日付", "")).strip()
                x_date = str(row.get("手仕舞い日付", "")).strip()
                x_date = x_date if x_date and x_date != "None" and x_date != "" else None

                # シグナル日（B/D）。個別ログの突合キーとして保持する。
                e_signal = str(row.get("エントリー点灯日付（注文前日）", "")).strip()
                x_signal = str(row.get("消灯日付", "")).strip()
                x_signal = x_signal if x_signal and x_signal != "None" and x_signal != "" else ""

                # 価格は実約定価格（M=エントリー, P=手仕舞い）を参照し、数値正規化する。
                p_in = _to_num(row.get("エントリー価格"))
                p_out = _to_num(row.get("手仕舞い価格"))
                code_val = str(row.get("銘柄コード", row.get("code", ""))).strip()
                sig_val = str(row.get("売買方向", row.get("signal", "Long"))).strip() or "Long"

                if e_date and code_val:
                    ret_pct = 0.0
                    h_days = 0
                    if x_date:
                        d_in = pd.to_datetime(e_date, errors="coerce")
                        d_out = pd.to_datetime(x_date, errors="coerce")
                        if pd.notna(d_in) and pd.notna(d_out):
                            h_days = (d_out - d_in).days
                        if pd.notna(p_in) and pd.notna(p_out) and p_in > 0:
                            if sig_val == "Short":
                                ret_pct = ((p_in - p_out) / p_in) * 100
                            else:
                                ret_pct = ((p_out - p_in) / p_in) * 100

                    user_trades.append({
                        "code": code_val,
                        "signal": sig_val,
                        "entry_date": e_date,
                        "exit_date": x_date,
                        "entry_price": p_in,
                        "exit_price": p_out if x_date else None,
                        "stop_loss": row.get("想定損切り価格", row.get("stop_loss")),
                        "status": "転記済",
                        "adoption": "採用",
                        "return_pct": ret_pct,
                        "holding_days": h_days,
                        "signal_entry_date": e_signal,
                        "signal_exit_date": x_signal
                    })
            except Exception:
                # 1行の異常で df_user 全体を失わない
                continue
        df_user = pd.DataFrame(user_trades)
    except Exception as e:
        # スプレッドシート読み込み失敗時は空のユーザーデータとし、ベンチマークデータをフォールバックでコピーしない
        st.warning(
            f"リスク管理シートの読み込みに失敗しました: {e} "
            "/ 認証情報を確認してください（Streamlit Cloud は Secrets の [gcp_service_account] か GCP_SA_KEY、"
            "ローカルは SERVICE_ACCOUNT_FILE またはリポジトリ直下の service_account.json）。"
        )
        df_user = pd.DataFrame(columns=["code", "signal", "entry_date", "exit_date", "entry_price", "exit_price", "stop_loss", "status", "adoption", "return_pct", "holding_days"])

    # 日付型の変換
    for df_item in [df_bm, df_user]:
        if not df_item.empty:
            df_item["entry_date_dt"] = pd.to_datetime(df_item["entry_date"], errors="coerce")
            df_item["exit_date_dt"] = pd.to_datetime(df_item["exit_date"], errors="coerce")
            if "signal_entry_date" in df_item.columns:
                df_item["signal_entry_date_dt"] = pd.to_datetime(df_item["signal_entry_date"], errors="coerce")
            else:
                df_item["signal_entry_date_dt"] = pd.Series(dtype="datetime64[ns]", index=df_item.index)
        else:
            df_item["entry_date_dt"] = pd.Series(dtype="datetime64[ns]")
            df_item["exit_date_dt"] = pd.Series(dtype="datetime64[ns]")
            df_item["signal_entry_date_dt"] = pd.Series(dtype="datetime64[ns]")

    # 未決済銘柄の直近終値を取得し、含み損益率を計算
    open_codes = set()
    for df_item in [df_bm, df_user]:
        if not df_item.empty:
            open_codes.update(df_item[df_item["exit_date"].isna()]["code"].unique())
    latest_prices = fetch_latest_close_prices(list(open_codes))
    df_bm = attach_unrealized_returns(df_bm, latest_prices)
    df_user = attach_unrealized_returns(df_user, latest_prices)

    now_jst = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    fetch_time = now_jst.strftime("%Y-%m-%d %H:%M:%S JST")

    return df_bm, df_user, fetch_time


# ==========================================
# 3. メイン処理呼び出し & UIレイアウト
# ==========================================
df_bm_all, df_user_all, last_sync_time = load_and_process_data()

st.markdown(f"""
<div class="app-header">
    <div class="app-title">■ 銘柄選定評価ダッシュボード (選定アルファ検証)</div>
    <div class="app-sync-time">最終同期: {last_sync_time}</div>
</div>
""", unsafe_allow_html=True)

# 1. 期間ボタンコントロール
# 全シグナル(BM)は「シグナル点灯日」を基準に期間判定する（約定は翌営業日のため）
min_bm = df_bm_all["signal_entry_date_dt"].min() if not df_bm_all.empty else pd.to_datetime("2026-01-01")
min_usr = df_user_all["entry_date_dt"].min() if not df_user_all.empty else pd.to_datetime("2026-01-01")
min_date = min(min_bm, min_usr).date() if pd.notnull(min_bm) and pd.notnull(min_usr) else datetime.date(2026, 1, 1)
max_date = datetime.date.today()

data_days = (max_date - min_date).days

if "selected_preset" not in st.session_state:
    st.session_state["selected_preset"] = "全期間"

b_col1, b_col2, b_col3, b_col4, f_start, f_end, f_reload = st.columns([1.5, 1.5, 1.5, 1.5, 2, 2, 1.5])

with b_col1:
    btn_1m = st.button("直近1ヶ月", disabled=(data_days < 30), use_container_width=True)
    if btn_1m: st.session_state["selected_preset"] = "直近1ヶ月"

with b_col2:
    btn_3m = st.button("直近3ヶ月", disabled=(data_days < 90), use_container_width=True)
    if btn_3m: st.session_state["selected_preset"] = "直近3ヶ月"

with b_col3:
    btn_year = st.button("今年", disabled=(data_days < 365), use_container_width=True)
    if btn_year: st.session_state["selected_preset"] = "今年"

with b_col4:
    btn_all = st.button("全期間", use_container_width=True)
    if btn_all: st.session_state["selected_preset"] = "全期間"

preset = st.session_state["selected_preset"]

if preset == "直近1ヶ月":
    start_calculated = max_date - datetime.timedelta(days=30)
elif preset == "直近3ヶ月":
    start_calculated = max_date - datetime.timedelta(days=90)
elif preset == "今年":
    start_calculated = datetime.date(2026, 1, 1)
else:
    start_calculated = min_date

start_default = max(start_calculated, min_date)

with f_start:
    start_date = st.date_input("計測開始日", value=start_default, min_value=min_date, max_value=max_date)
with f_end:
    end_date = st.date_input("計測終了日", value=max_date, min_value=min_date, max_value=max_date)
with f_reload:
    if st.button("データ再取得", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

start_dt = pd.to_datetime(start_date)
end_dt = pd.to_datetime(end_date)

df_bm = df_bm_all[(df_bm_all["signal_entry_date_dt"] >= start_dt) & (df_bm_all["signal_entry_date_dt"] <= end_dt)].copy()
df_user = df_user_all[(df_user_all["entry_date_dt"] >= start_dt) & (df_user_all["entry_date_dt"] <= end_dt)].copy()

# 未決済レコードの保有日数を計測終了日まで更新
for df_item in [df_bm, df_user]:
    if not df_item.empty:
        mask_open = df_item["exit_date"].isna()
        df_item.loc[mask_open, "holding_days"] = (end_dt - pd.to_datetime(df_item.loc[mask_open, "entry_date"])).dt.days

# ==========================================
# 4. 指標計算ロジック（確定損益＋含み損益）
# ==========================================
def compute_metrics(df, eval_date):
    if len(df) == 0:
        return {k: 0 for k in ["count", "win_rate", "avg_profit", "avg_loss", "max_profit", "max_loss",
                               "rr_ratio", "pf", "max_dd", "max_consec_losses", "avg_hold", "avg_win_hold", "avg_loss_hold", "total_return"]}

    df_eval = df.copy()
    # 未決済レコードの保有日数を評価日まで更新
    mask_open = df_eval["exit_date"].isna()
    df_eval.loc[mask_open, "holding_days"] = (eval_date - pd.to_datetime(df_eval.loc[mask_open, "entry_date"])).dt.days

    count = len(df_eval)
    valid_returns = df_eval["return_pct"].dropna()

    if len(valid_returns) == 0:
        return {k: 0 for k in ["count", "win_rate", "avg_profit", "avg_loss", "max_profit", "max_loss",
                               "rr_ratio", "pf", "max_dd", "max_consec_losses", "avg_hold", "avg_win_hold", "avg_loss_hold", "total_return"]}

    wins = df_eval[df_eval["return_pct"] > 0]
    losses = df_eval[df_eval["return_pct"] <= 0]

    win_rate = (len(wins) / len(valid_returns)) * 100
    avg_profit = wins["return_pct"].mean() if len(wins) > 0 else 0.0
    avg_loss = losses["return_pct"].mean() if len(losses) > 0 else 0.0
    max_profit = valid_returns.max()
    max_loss = valid_returns.min()

    rr_ratio = (avg_profit / abs(avg_loss)) if avg_loss != 0 else 0.0

    total_p = wins["return_pct"].sum()
    total_l = abs(losses["return_pct"].sum())
    pf = (total_p / total_l) if total_l != 0 else 0.0

    # 最大ドローダウン：確定損益を exit_date 順に累積し、最後に未決済含み損益を一括加算
    closed_df = df_eval[df_eval["exit_date"].notnull()].sort_values("exit_date_dt")
    unrealized_sum = df_eval[df_eval["exit_date"].isna()]["return_pct"].sum()

    if len(closed_df) > 0:
        cum_closed = closed_df["return_pct"].cumsum()
        cum_returns = pd.concat([cum_closed, pd.Series([cum_closed.iloc[-1] + unrealized_sum])], ignore_index=True)
    else:
        cum_returns = pd.Series([unrealized_sum])

    peak = cum_returns.cummax()
    dd = cum_returns - peak
    max_dd = dd.min() if len(dd) > 0 else 0.0

    is_loss = (closed_df["return_pct"] <= 0).astype(int)
    if unrealized_sum < 0:
        is_loss = pd.concat([is_loss, pd.Series([1])], ignore_index=True)
    elif unrealized_sum > 0:
        is_loss = pd.concat([is_loss, pd.Series([0])], ignore_index=True)
    max_consec_losses = (is_loss.groupby((is_loss != is_loss.shift()).cumsum()).cumsum()).max() if len(is_loss) > 0 else 0

    avg_hold = df_eval["holding_days"].mean()
    avg_win_hold = wins["holding_days"].mean() if len(wins) > 0 else 0.0
    avg_loss_hold = losses["holding_days"].mean() if len(losses) > 0 else 0.0

    return {
        "count": count,
        "win_rate": win_rate,
        "avg_profit": avg_profit,
        "avg_loss": avg_loss,
        "max_profit": max_profit,
        "max_loss": max_loss,
        "rr_ratio": rr_ratio,
        "pf": pf,
        "max_dd": max_dd,
        "max_consec_losses": max_consec_losses,
        "avg_hold": avg_hold,
        "avg_win_hold": avg_win_hold,
        "avg_loss_hold": avg_loss_hold,
        "total_return": cum_returns.iloc[-1] if len(cum_returns) > 0 else 0.0
    }

m_bm = compute_metrics(df_bm, end_dt)
m_user = compute_metrics(df_user, end_dt)

# ==========================================
# 5. 上部 コアKPI サマリーカード
# ==========================================
k1, k2, k3, k4 = st.columns(4)

with k1:
    alpha_ret = m_user["total_return"] - m_bm["total_return"]
    diff_class = "diff-positive" if alpha_ret >= 0 else "diff-negative"
    st.markdown(f"""
    <div class="kpi-card">
        <div class="kpi-title">通算損益率 (Alpha)</div>
        <div class="kpi-value-user">{m_user['total_return']:+.1f}%</div>
        <div class="kpi-value-bm">全体: {m_bm['total_return']:+.1f}%</div>
        <div class="kpi-diff {diff_class}">選定効果: {alpha_ret:+.1f}%</div>
    </div>
    """, unsafe_allow_html=True)

with k2:
    diff_wr = m_user["win_rate"] - m_bm["win_rate"]
    diff_class = "diff-positive" if diff_wr >= 0 else "diff-negative"
    st.markdown(f"""
    <div class="kpi-card">
        <div class="kpi-title">勝率 (Win Rate)</div>
        <div class="kpi-value-user">{m_user['win_rate']:.1f}%</div>
        <div class="kpi-value-bm">全体: {m_bm['win_rate']:.1f}%</div>
        <div class="kpi-diff {diff_class}">差分: {diff_wr:+.1f}% pt</div>
    </div>
    """, unsafe_allow_html=True)

with k3:
    diff_pf = m_user["pf"] - m_bm["pf"]
    diff_class = "diff-positive" if diff_pf >= 0 else "diff-negative"
    st.markdown(f"""
    <div class="kpi-card">
        <div class="kpi-title">プロフィットファクター (PF)</div>
        <div class="kpi-value-user">{m_user['pf']:.2f}</div>
        <div class="kpi-value-bm">全体: {m_bm['pf']:.2f}</div>
        <div class="kpi-diff {diff_class}">差分: {diff_pf:+.2f}</div>
    </div>
    """, unsafe_allow_html=True)

with k4:
    diff_rr = m_user["rr_ratio"] - m_bm["rr_ratio"]
    diff_class = "diff-positive" if diff_rr >= 0 else "diff-negative"
    st.markdown(f"""
    <div class="kpi-card">
        <div class="kpi-title">リスクリワード比 (R/R)</div>
        <div class="kpi-value-user">{m_user['rr_ratio']:.2f}</div>
        <div class="kpi-value-bm">全体: {m_bm['rr_ratio']:.2f}</div>
        <div class="kpi-diff {diff_class}">差分: {diff_rr:+.2f}</div>
    </div>
    """, unsafe_allow_html=True)

st.markdown("<div style='margin-bottom: 14px;'></div>", unsafe_allow_html=True)

# ==========================================
# 6. メイン分析エリア (左: 折れ線チャート / 右: 深掘り比較テーブル)
# ==========================================
chart_col, table_col = st.columns([7, 5])

with chart_col:
    st.markdown('<div class="section-header">■ 累積損益率推移 (%)</div>', unsafe_allow_html=True)
    
    date_range = pd.date_range(start=start_dt, end=end_dt, freq="D")
    df_time = pd.DataFrame({"date": date_range})
    
    def get_cum_series(trade_df, dates):
        res = []
        if trade_df.empty:
            return [0.0] * len(dates)
        closed_df = trade_df[trade_df["exit_date"].notnull()].copy()
        unrealized_sum = trade_df[trade_df["exit_date"].isna()]["return_pct"].sum()
        for i, d in enumerate(dates):
            sub = closed_df[closed_df["exit_date_dt"] <= d]
            val = sub["return_pct"].sum() if len(sub) > 0 else 0.0
            if i == len(dates) - 1:
                val += unrealized_sum
            res.append(val)
        return res

    df_time["BM"] = get_cum_series(df_bm, df_time["date"])
    df_time["USER"] = get_cum_series(df_user, df_time["date"])

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df_time["date"], y=df_time["BM"],
        mode="lines", name="全シグナル (ベンチマーク)",
        line=dict(color="#6b7280", width=1.8, dash="dash")
    ))
    fig.add_trace(go.Scatter(
        x=df_time["date"], y=df_time["USER"],
        mode="lines", name="リスク管理シート (選定後)",
        line=dict(color="#059669", width=2.8)
    ))

    fig.update_layout(
        margin=dict(l=40, r=20, t=15, b=30),
        height=360,
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=16)),
        xaxis=dict(showgrid=True, gridcolor="#e5e7eb", zeroline=False, tickfont=dict(size=14)),
        yaxis=dict(showgrid=True, gridcolor="#e5e7eb", zeroline=True, zerolinecolor="#111827", zerolinewidth=1, tickfont=dict(size=14)),
        plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff"
    )
    st.plotly_chart(fig, use_container_width=True)
    st.markdown('<div class="annotation-text">※ 未決済ポジションの評価損益は保有途中の日次推移には含めず、グラフ右端（最新日）に一括加算しています。</div>', unsafe_allow_html=True)

with table_col:
    st.markdown('<div class="section-header">■ 深掘り指標比較 (全13項目 ＋ 選定差分)</div>', unsafe_allow_html=True)
    
    metrics_data = [
        {"指標名": "トレード回数", "全シグナル(BM)": f"{m_bm['count']} 件", "リスク管理シート": f"{m_user['count']} 件", "選定差分 (Diff)": f"{m_user['count'] - m_bm['count']} 件"},
        {"指標名": "勝率 [%]", "全シグナル(BM)": f"{m_bm['win_rate']:.1f}%", "リスク管理シート": f"{m_user['win_rate']:.1f}%", "選定差分 (Diff)": f"{m_user['win_rate'] - m_bm['win_rate']:+.1f}% pt"},
        {"指標名": "平均利益 [%]", "全シグナル(BM)": f"{m_bm['avg_profit']:+.2f}%", "リスク管理シート": f"{m_user['avg_profit']:+.2f}%", "選定差分 (Diff)": f"{m_user['avg_profit'] - m_bm['avg_profit']:+.2f}%"},
        {"指標名": "平均損失 [%]", "全シグナル(BM)": f"{m_bm['avg_loss']:+.2f}%", "リスク管理シート": f"{m_user['avg_loss']:+.2f}%", "選定差分 (Diff)": f"{m_user['avg_loss'] - m_bm['avg_loss']:+.2f}%"},
        {"指標名": "最大利益 [%]", "全シグナル(BM)": f"{m_bm['max_profit']:+.2f}%", "リスク管理シート": f"{m_user['max_profit']:+.2f}%", "選定差分 (Diff)": f"{m_user['max_profit'] - m_bm['max_profit']:+.2f}%"},
        {"指標名": "最大損失 [%]", "全シグナル(BM)": f"{m_bm['max_loss']:+.2f}%", "リスク管理シート": f"{m_user['max_loss']:+.2f}%", "選定差分 (Diff)": f"{m_user['max_loss'] - m_bm['max_loss']:+.2f}%"},
        {"指標名": "リスクリワード比", "全シグナル(BM)": f"{m_bm['rr_ratio']:.2f}", "リスク管理シート": f"{m_user['rr_ratio']:.2f}", "選定差分 (Diff)": f"{m_user['rr_ratio'] - m_bm['rr_ratio']:+.2f}"},
        {"指標名": "プロフィットファクター", "全シグナル(BM)": f"{m_bm['pf']:.2f}", "リスク管理シート": f"{m_user['pf']:.2f}", "選定差分 (Diff)": f"{m_user['pf'] - m_bm['pf']:+.2f}"},
        {"指標名": "最大ドローダウン [%]", "全シグナル(BM)": f"{m_bm['max_dd']:.1f}%", "リスク管理シート": f"{m_user['max_dd']:.1f}%", "選定差分 (Diff)": f"{m_user['max_dd'] - m_bm['max_dd']:.1f}% pt"},
        {"指標名": "最大連敗数", "全シグナル(BM)": f"{m_bm['max_consec_losses']} 連敗", "リスク管理シート": f"{m_user['max_consec_losses']} 連敗", "選定差分 (Diff)": f"{m_user['max_consec_losses'] - m_bm['max_consec_losses']} 連敗"},
        {"指標名": "平均保有日数", "全シグナル(BM)": f"{m_bm['avg_hold']:.1f} 日", "リスク管理シート": f"{m_user['avg_hold']:.1f} 日", "選定差分 (Diff)": f"{m_user['avg_hold'] - m_bm['avg_hold']:+.1f} 日"},
        {"指標名": "平均含み益保有日数", "全シグナル(BM)": f"{m_bm['avg_win_hold']:.1f} 日", "リスク管理シート": f"{m_user['avg_win_hold']:.1f} 日", "選定差分 (Diff)": f"{m_user['avg_win_hold'] - m_bm['avg_win_hold']:+.1f} 日"},
        {"指標名": "平均含み損保有日数", "全シグナル(BM)": f"{m_bm['avg_loss_hold']:.1f} 日", "リスク管理シート": f"{m_user['avg_loss_hold']:.1f} 日", "選定差分 (Diff)": f"{m_user['avg_loss_hold'] - m_bm['avg_loss_hold']:+.1f} 日"}
    ]
    
    df_metrics = pd.DataFrame(metrics_data)

    # 選定差分の優劣色分け定義（第2要素: True=値が大きい方が優位 / False=値が小さい方が優位）
    diff_metric_defs = {
        "勝率 [%]": ("win_rate", True),
        "平均利益 [%]": ("avg_profit", True),
        "平均損失 [%]": ("avg_loss", True),
        "最大利益 [%]": ("max_profit", True),
        "最大損失 [%]": ("max_loss", True),
        "リスクリワード比": ("rr_ratio", True),
        "プロフィットファクター": ("pf", True),
        "最大ドローダウン [%]": ("max_dd", True),
        "最大連敗数": ("max_consec_losses", False),
    }
    
    table_html = "<table style='width:100%; font-size:16px; border-collapse:collapse; border:1px solid #374151; text-align:right;'>"
    table_html += "<tr style='background-color:#e2e8f0; font-weight:bold; border-bottom:2px solid #1e293b;'><th style='text-align:left; padding:6px 8px;'>指標名</th><th style='padding:6px 8px;'>全シグナル(BM)</th><th style='padding:6px 8px;'>リスク管理シート</th><th style='padding:6px 8px;'>選定差分 (Diff)</th></tr>"
    
    for idx, row in df_metrics.iterrows():
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        diff_color = "#111827"
        if row["指標名"] in diff_metric_defs:
            metric_key, higher_is_better = diff_metric_defs[row["指標名"]]
            user_val = m_user[metric_key]
            bm_val = m_bm[metric_key]
            if user_val != bm_val:
                is_better = user_val > bm_val if higher_is_better else user_val < bm_val
                diff_color = "#059669" if is_better else "#dc2626"
        table_html += f"<tr style='background-color:{bg}; border-bottom:1px solid #cbd5e1; height:28px;'>"
        table_html += f"<td style='text-align:left; padding:4px 8px; font-weight:700;'>{row['指標名']}</td>"
        table_html += f"<td style='padding:4px 8px;' class='mono-val'>{row['全シグナル(BM)']}</td>"
        table_html += f"<td style='padding:4px 8px;' class='mono-val'>{row['リスク管理シート']}</td>"
        table_html += f"<td style='padding:4px 8px; font-weight:bold; color:{diff_color};' class='mono-val'>{row['選定差分 (Diff)']}</td>"
        table_html += "</tr>"
    table_html += "</table>"
    
    st.markdown(table_html, unsafe_allow_html=True)
    st.markdown('<div class="annotation-text">※「トレード回数」には、手仕舞い前（ポジション保有中）のトレードも含まれます。損益率には未決済ポジションの含み損益（直近終値ベース）を含みます。</div>', unsafe_allow_html=True)

# ==========================================
# 7. 個別トレード照合データグリッド (採用・見送り判定カラムの復元)
# ==========================================
st.markdown("<hr style='margin: 20px 0 16px 0; border: none; border-top: 1px solid #9ca3af;'>", unsafe_allow_html=True)
st.markdown('<div class="section-header">■ 個別トレードログ (全照合データ)</div>', unsafe_allow_html=True)

if not df_bm.empty:
    # ベンチマーク(df_bm)とリスク管理シート(df_user)を突合し、
    # 一致行は実約定日(C/E)・実約定価格(M/P)・実損益へ差し替える（見送り行は df_bm を維持）。
    # 突合キーは「シグナル点灯日」を使う（エントリー日は翌営業日のため約定日とズレる）。
    df_log = df_bm.copy()
    df_log["_code_key"] = df_log["code"].astype(str).str.strip()
    df_log["_sig_key"] = df_log["signal_entry_date"].map(_norm_date_key)

    if not df_user_all.empty and "signal_entry_date" in df_user_all.columns:
        df_usr = df_user_all.copy()
        df_usr["_code_key"] = df_usr["code"].astype(str).str.strip()
        df_usr["_sig_key"] = df_usr["signal_entry_date"].map(_norm_date_key)
        df_usr = df_usr[df_usr["_sig_key"] != ""].drop_duplicates(subset=["_code_key", "_sig_key"], keep="last")
        df_usr = df_usr[["_code_key", "_sig_key", "entry_date", "exit_date", "entry_price", "exit_price", "return_pct", "holding_days", "adoption"]].rename(columns={
            "entry_date": "_u_entry_date",
            "exit_date": "_u_exit_date",
            "entry_price": "_u_entry_price",
            "exit_price": "_u_exit_price",
            "return_pct": "_u_return_pct",
            "holding_days": "_u_holding_days",
            "adoption": "_u_adoption"
        })
        df_log = df_log.merge(df_usr, on=["_code_key", "_sig_key"], how="left", indicator="_matched")
        matched = df_log["_matched"] == "both"
        df_log.loc[matched, "entry_date"] = df_log.loc[matched, "_u_entry_date"]
        df_log.loc[matched, "exit_date"] = df_log.loc[matched, "_u_exit_date"]
        df_log.loc[matched, "entry_price"] = df_log.loc[matched, "_u_entry_price"]
        df_log.loc[matched, "exit_price"] = df_log.loc[matched, "_u_exit_price"]
        df_log.loc[matched, "return_pct"] = df_log.loc[matched, "_u_return_pct"]
        df_log.loc[matched, "holding_days"] = df_log.loc[matched, "_u_holding_days"]
        df_log.loc[matched, "adoption"] = df_log.loc[matched, "_u_adoption"]
    else:
        matched = pd.Series(False, index=df_log.index)

    # Notionステータスが「注文済」「転記済」等（採用）でも、リスク管理シートに実約定（C）が無い行は
    # 個別トレードログ上では「未約定（計算対象外）」として扱う（df_bm 側の集計は翌営業日始値のまま）。
    unfilled = (~matched) & (df_log["adoption"] == "採用")
    df_log.loc[unfilled, "adoption"] = "未約定（計算対象外）"
    for _col in ["entry_date", "exit_date", "entry_price", "exit_price", "return_pct", "holding_days"]:
        df_log.loc[unfilled, _col] = np.nan

    grid_df = df_log[["entry_date", "exit_date", "code", "signal", "adoption", "entry_price", "stop_loss", "exit_price", "return_pct", "holding_days"]].copy()

    unfilled_mask = grid_df["adoption"] == "未約定（計算対象外）"

    exit_raw = grid_df["exit_date"]
    exit_is_open = exit_raw.isna() | exit_raw.astype(str).str.strip().str.lower().isin(["", "none", "nat"])
    exit_is_open = exit_is_open & (~unfilled_mask)

    grid_df["entry_date"] = pd.to_datetime(grid_df["entry_date"], errors="coerce", format="mixed").dt.strftime("%Y-%m-%d").fillna("")
    grid_df["exit_date"] = pd.to_datetime(grid_df["exit_date"], errors="coerce", format="mixed").dt.strftime("%Y-%m-%d")
    grid_df.loc[exit_is_open, "exit_date"] = "保有中(未決済)"
    grid_df["exit_date"] = grid_df["exit_date"].fillna("")

    for col in ["entry_price", "stop_loss", "exit_price", "return_pct", "holding_days"]:
        grid_df[col] = pd.to_numeric(grid_df[col], errors="coerce")

    grid_df["code"] = grid_df["code"].fillna("").astype(str).str.strip()
    grid_df["signal"] = grid_df["signal"].fillna("").astype(str)
    grid_df["adoption"] = grid_df["adoption"].fillna("").astype(str)

    grid_df = grid_df.rename(columns={
        "entry_date": "エントリー日付",
        "exit_date": "手仕舞い日付",
        "code": "銘柄コード",
        "signal": "売買方向",
        "adoption": "判定(採用/見送り)",
        "entry_price": "エントリー価格",
        "stop_loss": "想定損切り価格",
        "exit_price": "手仕舞い価格",
        "return_pct": "損益率",
        "holding_days": "保有日数"
    })
else:
    grid_df = pd.DataFrame(columns=["エントリー日付", "手仕舞い日付", "銘柄コード", "売買方向", "判定(採用/見送り)", "エントリー価格", "想定損切り価格", "手仕舞い価格", "損益率", "保有日数"])

price_formatter = JsCode("""
function(params) {
    if (params.value === null || params.value === undefined || params.value === '') { return '-'; }
    return Math.round(params.value).toLocaleString('ja-JP') + ' 円';
}
""")
return_formatter = JsCode("""
function(params) {
    if (params.value === null || params.value === undefined || params.value === '') { return '-'; }
    var v = Number(params.value);
    return (v > 0 ? '+' : '') + v.toFixed(2) + '%';
}
""")
date_comparator = JsCode("""
function(filterLocalDateAtMidnight, cellValue) {
    if (!cellValue) { return -1; }
    var parts = String(cellValue).split('-');
    if (parts.length !== 3) { return -1; }
    var y = parseInt(parts[0], 10), m = parseInt(parts[1], 10), d = parseInt(parts[2], 10);
    if (isNaN(y) || isNaN(m) || isNaN(d)) { return -1; }
    var cellDate = new Date(y, m - 1, d);
    var filterDate = new Date(filterLocalDateAtMidnight.getFullYear(), filterLocalDateAtMidnight.getMonth(), filterLocalDateAtMidnight.getDate());
    if (cellDate < filterDate) { return -1; }
    if (cellDate > filterDate) { return 1; }
    return 0;
}
""")

grid_builder = GridOptionsBuilder.from_dataframe(grid_df, editable=False)
grid_builder.configure_default_column(sortable=True, filter=True, resizable=True, minWidth=90)
grid_builder.configure_grid_options(rowHeight=32, headerHeight=40, suppressCellFocus=True)
grid_builder.configure_column("エントリー日付", filter="agDateColumnFilter", filterParams={"comparator": date_comparator}, sort="desc", minWidth=130)
grid_builder.configure_column("手仕舞い日付", filter="agDateColumnFilter", filterParams={"comparator": date_comparator}, minWidth=150)
grid_builder.configure_column("銘柄コード", filter="agTextColumnFilter", minWidth=110)
grid_builder.configure_column("売買方向", filter="agTextColumnFilter", minWidth=100)
grid_builder.configure_column("判定(採用/見送り)", filter="agTextColumnFilter", minWidth=160)
grid_builder.configure_column("エントリー価格", filter="agNumberColumnFilter", valueFormatter=price_formatter, minWidth=130)
grid_builder.configure_column("想定損切り価格", filter="agNumberColumnFilter", valueFormatter=price_formatter, minWidth=140)
grid_builder.configure_column("手仕舞い価格", filter="agNumberColumnFilter", valueFormatter=price_formatter, minWidth=130)
grid_builder.configure_column("損益率", filter="agNumberColumnFilter", valueFormatter=return_formatter, minWidth=110)
grid_builder.configure_column("保有日数", filter="agNumberColumnFilter", minWidth=100)

grid_custom_css = """
@import url('https://fonts.googleapis.com/css2?family=BIZ+UDGothic:wght@400;700&display=swap');
.ag-theme-streamlit, .ag-theme-streamlit * {
    font-family: 'BIZ UDGothic', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif !important;
}
.ag-theme-streamlit {
    --ag-font-size: 16px;
    --ag-border-radius: 0px;
    font-size: 16px;
}
.ag-theme-streamlit .ag-root-wrapper,
.ag-theme-streamlit .ag-popup,
.ag-theme-streamlit .ag-menu {
    border-radius: 0px !important;
}
"""

with st.container(key="trade_log_fullscreen_container"):
    fullscreen = st.toggle("全画面表示", key="trade_log_fullscreen")

    if fullscreen:
        st.markdown("""
        <style>
        .st-key-trade_log_fullscreen_container {
            position: fixed !important;
            inset: 0 !important;
            z-index: 1000000 !important;
            background: #ffffff !important;
            padding: 12px 18px 18px 18px !important;
            overflow: auto !important;
            box-sizing: border-box !important;
        }
        .st-key-trade_log_fullscreen_container div[data-testid="stCustomComponentV1"] {
            height: calc(100vh - 110px) !important;
        }
        .st-key-trade_log_fullscreen_container iframe {
            height: calc(100vh - 110px) !important;
            width: 100% !important;
        }
        </style>
        """, unsafe_allow_html=True)

    AgGrid(
        grid_df,
        gridOptions=grid_builder.build(),
        height=1200 if fullscreen else 400,
        data_return_mode="FILTERED_AND_SORTED",
        update_mode="NO_UPDATE",
        allow_unsafe_jscode=True,
        enable_enterprise_modules=False,
        theme="streamlit",
        custom_css=grid_custom_css,
        show_toolbar=False,
        show_search=False,
        show_download_button=False,
        key="trade_log_aggrid"
    )
