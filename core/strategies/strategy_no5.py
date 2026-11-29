# strategy_no5
# strategy_no4 の複製。plan_flags による改善案 ON/OFF に対応。
# 戻り売りエントリー（タイムスパン0〜3日） ＋ 地合いフィルター ＋ SMA10エグジット ＋ 可変SL

import numpy as np
import pandas as pd
from core.indicators import add_indicators


def evaluate_conditions(df: pd.DataFrame, plan_flags: dict[str, bool] | None = None) -> pd.DataFrame:
    """
    テクニカル指標を付与し、各日の売買条件（ブール値フラグ）を計算する。
    plan_flags で各改善案を ON/OFF する。None の場合は全て OFF として扱う。
    """
    if plan_flags is None:
        plan_flags = {}

    df = add_indicators(df)
    close = df["Close"]
    open_ = df["Open"]
    high = df["High"]
    low = df["Low"]

    # Supertrend 方向判定 (-1: Buy, 1: Sell)
    df["isStBuy"] = df["ST_Direction"] == -1
    df["isStSell"] = df["ST_Direction"] == 1

    # パーフェクトオーダー条件（買い）
    df["isSimplePO"] = (
        (df["SMA5"] > df["SMA10"])
        & (df["SMA10"] > df["SMA20"])
        & (close > df["SMA50"])
    )

    # 転換・クロス条件（買い）
    df["st_turn_buy"] = (df["ST_Direction"].shift(1) == 1) & (df["ST_Direction"] == -1)
    df["sma_cross_buy"] = (df["SMA5"].shift(1) <= df["SMA10"].shift(1)) & (
        df["SMA5"] > df["SMA10"]
    )

    # 買いエントリー / 手仕舞い条件
    df["longEntryCond"] = (
        df["isStBuy"] & df["isSimplePO"] & (df["st_turn_buy"] | df["sma_cross_buy"])
    )
    df["longExitCond"] = (df["SMA5"] < df["SMA20"]) | (~df["isStBuy"])

    # --- 空売り条件 ---
    # 1. 市場地合いフィルター
    if "N225_Close" in df.columns:
        n225_sma25 = df["N225_Close"].rolling(window=25, min_periods=1).mean()
        is_market_bearish = df["N225_Close"] < n225_sma25

        if plan_flags.get("plan3", False):
            n225_sma5 = df["N225_Close"].rolling(window=5, min_periods=1).mean()
            is_market_bearish = is_market_bearish & (df["N225_Close"] < n225_sma5)
    else:
        # N225_Close が未付与の場合はフィルターをスキップ（常に True）
        is_market_bearish = pd.Series(True, index=df.index)

    # 2. 個別銘柄の大局環境: 50日線の下 かつ Supertrend Sell継続
    is_downtrend = (close < df["SMA50"]) & df["isStSell"]

    # 3. 戻り検知 (Setup: 当日を含む直近4営業日[0〜3日前]の間に10日線タッチ実績)
    touch_sma10 = high >= df["SMA10"]
    rebound_valid = touch_sma10.rolling(window=4, min_periods=1).max().astype(bool)

    # 4. 陰線転落トリガー (Trigger)
    if plan_flags.get("plan1", False):
        # Plan1: 厳格化版トリガー
        # 条件A: 当日終値 <= 過去3営業日の安値の最小値
        low_3min = low.rolling(window=3, min_periods=1).min().shift(1)
        cond_a = close <= low_3min

        # 条件B: 高値がSMA10以上 かつ 上ヒゲ率 >= 60% かつ 陰線
        cond_b_high = high >= df["SMA10"]
        total_range = high - low
        upper_shadow = high - open_
        upper_shadow_ratio = np.where(total_range > 0, upper_shadow / total_range, 0.0)
        cond_b_shadow = pd.Series(upper_shadow_ratio, index=df.index) >= 0.6
        cond_b_bearish = close < open_
        cond_b = cond_b_high & cond_b_shadow & cond_b_bearish

        bearish_turn = cond_a | cond_b
    else:
        # デフォルト: 当日陰線 かつ 5日線割れ
        bearish_turn = (close < open_) & (close < df["SMA5"])

    # 空売りエントリー条件 (地合いフィルター ＋ 戻り売り)
    df["shortEntryCond"] = is_market_bearish & is_downtrend & rebound_valid & bearish_turn

    # 空売り手仕舞い条件 (10日線を終値で上抜け、またはSupertrendのSell終了)
    df["shortExitCond"] = (close > df["SMA10"]) | (~df["isStSell"])

    # 初期ストップロス (SL) および 1Rリスク幅
    if plan_flags.get("plan2", False):
        recent_high = high.rolling(window=5, min_periods=1).max().shift(1)
        # shortSL はエントリー価格（当日終値基準）より上に配置する必要がある。
        # recent_high + 0.2*ATR が終値を下回る稀なケースでは、終値 + 0.2*ATR に引き上げる。
        df["shortSL"] = np.maximum(recent_high + (0.2 * df["ATR"]), close + (0.2 * df["ATR"]))
        df["shortRisk1R"] = df["shortSL"] - close
    else:
        df["shortSL"] = close + (1.5 * df["ATR"])
        df["shortRisk1R"] = 1.5 * df["ATR"]

    return df
