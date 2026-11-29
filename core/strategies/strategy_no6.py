# strategy_no6
# 日本株空売り戦略の抜本的ピボット検証用ストラテジ
# pivot_flags で エントリー/エグジット/指数ショート を切り替える

from typing import Any

import numpy as np
import pandas as pd

from core.indicators import add_indicators


def _calculate_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """単純移動平均ベースの RSI(14) を計算する。"""
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0).rolling(window=period, min_periods=1).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(window=period, min_periods=1).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def _calculate_macd(
    close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series]:
    """MACD ラインとシグナルラインを計算する。"""
    ema_fast = close.ewm(span=fast, adjust=False, min_periods=1).mean()
    ema_slow = close.ewm(span=slow, adjust=False, min_periods=1).mean()
    macd_line = ema_fast - ema_slow
    macd_signal = macd_line.ewm(span=signal, adjust=False, min_periods=1).mean()
    return macd_line, macd_signal


def evaluate_conditions(
    df: pd.DataFrame,
    pivot_flags: dict[str, Any] | None = None,
    plan_flags: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """
    テクニカル指標を付与し、各日の売買条件（ブール値フラグ）を計算する。

    pivot_flags / plan_flags:
        - entry_type: "rebound_v5" | "overheat_rsi" | "overheat_sma_divergence" | "overheat_bb_reversal" | "index_n225"
        - exit_type: "sma10_cross" | "time_stop_1d" | "time_stop_2d" | "quick_tp_1r"
        - is_index_short: bool

    plan_flags は operations/backtest.py からの既存呼び出し互換用。
    """
    if pivot_flags is None and plan_flags is not None:
        pivot_flags = plan_flags
    if pivot_flags is None:
        pivot_flags = {}

    df = add_indicators(df)
    close = df["Close"]
    open_ = df["Open"]
    high = df["High"]
    low = df["Low"]

    # 共通方向フラグ
    is_st_buy = df["ST_Direction"] == -1
    is_st_sell = df["ST_Direction"] == 1

    # 追加指標
    sma25 = close.rolling(window=25, min_periods=1).mean()
    sma50 = df["SMA50"]
    rsi14 = _calculate_rsi(close, period=14)

    sma20 = df["SMA20"]
    std20 = close.rolling(window=20, min_periods=1).std()
    bb_upper2 = sma20 + 2.0 * std20

    macd_line, macd_signal = _calculate_macd(close)
    macd_dead_cross = (macd_line.shift(1) >= macd_signal.shift(1)) & (
        macd_line < macd_signal
    )

    entry_type = pivot_flags.get("entry_type", "rebound_v5")
    exit_type = pivot_flags.get("exit_type", "sma10_cross")
    is_index_short = bool(pivot_flags.get("is_index_short", False))

    # 初期ストップロス（直近3営業日の最高値 + 0.2 × ATR）
    recent_high_3 = high.rolling(window=3, min_periods=1).max().shift(1)
    df["shortSL"] = np.maximum(
        recent_high_3 + (0.2 * df["ATR"]), close + (0.2 * df["ATR"])
    )
    df["shortSL"] = df["shortSL"].fillna(close + (0.2 * df["ATR"]))
    df["shortRisk1R"] = df["shortSL"] - close

    # 買いは使用しない
    df["longEntryCond"] = False
    df["longExitCond"] = False

    # ------------------------------------------------------------------
    # エントリー条件
    # ------------------------------------------------------------------
    if is_index_short or entry_type == "index_n225":
        # 指数ショート：日経25日線割れ or MACDデッドクロス
        short_entry_cond = (close < sma25) | macd_dead_cross

    elif entry_type == "rebound_v5":
        # strategy_no5 デフォルト（戻り売り・比較用ベースライン）
        if "N225_Close" in df.columns:
            n225_sma25 = df["N225_Close"].rolling(window=25, min_periods=1).mean()
            is_market_bearish = df["N225_Close"] < n225_sma25
        else:
            is_market_bearish = pd.Series(True, index=df.index)

        is_downtrend = (close < sma50) & is_st_sell
        touch_sma10 = high >= df["SMA10"]
        rebound_valid = touch_sma10.rolling(window=4, min_periods=1).max().astype(bool)
        bearish_turn = (close < open_) & (close < df["SMA5"])
        short_entry_cond = is_market_bearish & is_downtrend & rebound_valid & bearish_turn

    elif entry_type == "overheat_rsi":
        # 上昇トレンド中の RSI 過熱後の反落
        is_uptrend = (close > sma50) | is_st_buy
        overheated_recently = rsi14.rolling(window=3, min_periods=1).max() >= 70.0
        bearish_turn = (close < open_) & (close < low.shift(1))
        short_entry_cond = is_uptrend & overheated_recently & bearish_turn

    elif entry_type == "overheat_sma_divergence":
        # SMA25 上方乖離 + 上ヒゲ/大陰線反落
        divergence = (close - sma25) / sma25 * 100.0
        was_overextended = (
            divergence.rolling(window=5, min_periods=1).max().shift(1) >= 8.0
        )
        total_range = high - low
        upper_shadow_ratio = np.where(
            total_range > 0, (high - open_) / total_range, 0.0
        )
        upper_shadow = pd.Series(upper_shadow_ratio, index=df.index) >= 0.6
        bearish_candle = close < open_
        big_bearish = bearish_candle & ((open_ - close) / open_ >= 0.02)
        reversal = close < sma25
        short_entry_cond = was_overextended & reversal & (upper_shadow | big_bearish)

    elif entry_type == "overheat_bb_reversal":
        # ボリンジャーバンド +2σ ブレイク失敗の天井形成
        was_above_bb = (
            (close > bb_upper2)
            .rolling(window=5, min_periods=1)
            .max()
            .shift(1)
            .fillna(0.0)
            .astype(bool)
        )
        reenter_band = close <= bb_upper2
        bearish_candle = close < open_
        short_entry_cond = was_above_bb & reenter_band & bearish_candle

    else:
        short_entry_cond = pd.Series(False, index=df.index)

    short_entry_cond = short_entry_cond.fillna(False)

    # ------------------------------------------------------------------
    # エグジット条件
    # ------------------------------------------------------------------
    short_exit_cond = pd.Series(False, index=df.index)

    if exit_type == "sma10_cross":
        # 10日線回復 or Supertrend Buy 転換まで保有
        short_exit_cond = (close > df["SMA10"]) | (~is_st_sell)
    else:
        # 時間軸短縮・利確はエントリー日以降の状態管理が必要なためループで生成
        in_short = False
        entry_idx = -1
        entry_price = np.nan
        entry_risk = np.nan

        for i in range(len(df)):
            if in_short:
                # エントリー中は再エントリーシグナルを抑制
                short_entry_cond.iloc[i] = False

                if exit_type == "time_stop_1d":
                    if i - entry_idx >= 1:
                        short_exit_cond.iloc[i] = True
                        in_short = False
                elif exit_type == "time_stop_2d":
                    if i - entry_idx >= 2:
                        short_exit_cond.iloc[i] = True
                        in_short = False
                elif exit_type == "quick_tp_1r":
                    tp_target = entry_price - entry_risk
                    if pd.notnull(tp_target) and close.iloc[i] <= tp_target:
                        short_exit_cond.iloc[i] = True
                        in_short = False

            if (not in_short) and short_entry_cond.iloc[i]:
                in_short = True
                entry_idx = i
                entry_price = close.iloc[i]
                entry_risk = df["shortRisk1R"].iloc[i]

    df["shortEntryCond"] = short_entry_cond
    df["shortExitCond"] = short_exit_cond.fillna(False)

    return df
