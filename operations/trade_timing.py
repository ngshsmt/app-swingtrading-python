# trade_timing.py_v1.0.0
# DEVAPP-20:
#   シグナル点灯日から「翌営業日以降の最初の約定可能日」と「始値(Open)」を解決する
#   ロジックを、UI・Notion・Googleスプレッドシートに依存しない単一責任モジュールとして
#   切り出したもの。operations/tracker.py と operations/app.py の双方から利用する。

import datetime

import pandas as pd
import yfinance as yf

JST = datetime.timezone(datetime.timedelta(hours=9))


def to_date(date_str):
    """文字列を datetime.date に変換。空・不正な値は None を返す。"""
    if date_str is None:
        return None
    try:
        if pd.isna(date_str):
            return None
    except (TypeError, ValueError):
        pass
    s = str(date_str).strip()
    if s == "" or s.lower() in ("none", "nan", "nat"):
        return None
    try:
        parsed = pd.to_datetime(s, errors="coerce")
        return None if pd.isna(parsed) else parsed.date()
    except Exception:
        return None


def is_after_signal(actual_date_str, signal_date_str):
    """
    actual_date が signal_date より後の営業日なら True。
    空欄・同日・以前は False（再計算対象）。
    """
    actual = to_date(actual_date_str)
    signal = to_date(signal_date_str)
    if actual is None or signal is None:
        return False
    return actual > signal


def normalize_ticker(ticker_symbol):
    """日本株の 4 桁コードに .T を付与する（既に付与済みならそのまま）。"""
    symbol = str(ticker_symbol).strip()
    return symbol if symbol.endswith(".T") else f"{symbol}.T"


def fetch_price_history(ticker_symbol, start_date, end_date):
    """
    yfinance から日足を取得する。MultiIndex のカラムは平坦化して返す。
    start_date は取得開始日（含む）、end_date は取得終了日（排他的）。
    """
    df = yf.download(
        normalize_ticker(ticker_symbol),
        start=start_date,
        end=end_date,
        progress=False,
    )
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df


def resolve_first_trade_day(price_df, signal_date):
    """
    日足 DataFrame から、シグナル日より後の最初の約定可能日
    （Volume > 0 かつ始値が存在する日）と始値(Open)を返す。

    Args:
        price_df: Open/Volume 列を持つ日足 DataFrame（DatetimeIndex）。
        signal_date: datetime.date（シグナル点灯日）。

    Returns:
        (trade_date_str, open_price): trade_date_str は "YYYY/MM/DD"。
        該当なしの場合は (None, None)。
    """
    if price_df is None or price_df.empty or signal_date is None:
        return None, None
    if pd.isna(signal_date):
        return None, None

    df = price_df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index, errors="coerce")
    df = df[df.index.notna()]
    if df.empty:
        return None, None

    # ★ シグナル日以前のバーを厳格に除外（前日フォールバック対策）
    df = df[df.index.date > signal_date]
    if df.empty:
        return None, None

    # 出来高 Volume > 0 かつ 始値 Open が存在する最初の行を探す
    if "Volume" in df.columns:
        traded_df = df[(df["Volume"] > 0) & (df["Open"].notnull())]
    else:
        traded_df = df[df["Open"].notnull()]
    if traded_df.empty:
        return None, None  # まだ寄り付いていない（寄らずストップ高/安が継続中）

    # 最初に寄り付いた営業日の日付と始値
    first_date_dt = traded_df.index[0]
    if first_date_dt.date() <= signal_date:
        return None, None

    return first_date_dt.strftime("%Y/%m/%d"), float(traded_df.iloc[0]["Open"])


def find_first_trade_day(ticker_symbol, signal_date_str):
    """
    点灯日付の翌営業日以降、初めて Volume > 0（売買成立）となった営業日と
    始値(Open)を特定する。
    yfinance がシグナル日当日や前日の日足を返してきた場合も、signal_date より
    後のバーのみを採用する。
    """
    try:
        signal_date = to_date(signal_date_str)
        if signal_date is None:
            return None, None

        # 点灯日付の翌日から、JST基準の「明日」までの株価データを取得
        start_date = signal_date + datetime.timedelta(days=1)
        today_jst = datetime.datetime.now(JST).date()
        end_date = today_jst + datetime.timedelta(days=1)

        df = fetch_price_history(
            ticker_symbol,
            start_date.strftime("%Y-%m-%d"),
            end_date.strftime("%Y-%m-%d"),
        )
        if df.empty:
            return None, None

        return resolve_first_trade_day(df, signal_date)

    except Exception as e:
        print(f"Error checking market data for {ticker_symbol}: {e}")
        return None, None
