# experiments/strategy_lab.py
# 日本株空売り戦略の4仮説を隔離実験環境で実装する。
# 既存コードベース（core/, operations/backtest.py 等）は一切変更せず、
# import して活用する。

from __future__ import annotations

import numpy as np
import pandas as pd
from backtesting import Strategy

from core.indicators import add_indicators


# =========================================================
# テクニカル指標ヘルパー
# =========================================================
def calculate_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """標準的なRSI（平滑化移動平均版）を計算する。"""
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = (-delta).where(delta < 0, 0.0)
    avg_gain = gain.rolling(window=period, min_periods=1).mean()
    avg_loss = loss.rolling(window=period, min_periods=1).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return rsi


def calculate_bollinger(
    close: pd.Series, period: int = 20, std_dev: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """ボリンジャーバンド（上限、下限、中央線）を計算する。"""
    middle = close.rolling(window=period, min_periods=1).mean()
    std = close.rolling(window=period, min_periods=1).std()
    upper = middle + std_dev * std
    lower = middle - std_dev * std
    return upper, lower, middle


def calculate_macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[pd.Series, pd.Series]:
    """MACDラインとシグナルラインを計算する。"""
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    macd = ema_fast - ema_slow
    macd_signal = macd.ewm(span=signal, adjust=False).mean()
    return macd, macd_signal


def _validate_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """必要なカラムを確認し、MultiIndex を平坦化する。"""
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    required = {"Open", "High", "Low", "Close"}
    if not required.issubset(df.columns):
        raise ValueError(f"必要なカラムが不足しています: {required - set(df.columns)}")
    if "Volume" not in df.columns:
        df["Volume"] = 0
    return df[["Open", "High", "Low", "Close", "Volume"]].dropna()


# =========================================================
# Backtesting.py 用汎用ストラテジクラス
# =========================================================
class LabSignalStrategy(Strategy):
    """
    strategy_lab で生成したシグナルカラムを使う汎用ショート専用ストラテジ。

    クラス属性で動作を切り替える:
      - be_threshold_r: 0 より大きい場合、含み益が be_threshold_r * shortRisk1R
                        に達したら SL を建値に移動（ブレイクイーブン）。
      - trail_atr_mult: 0 より大きい場合、最安値 + trail_atr_mult * ATR で
                        トレイリングストップを更新。
      - max_hold_days: 0 より大きい場合、建ててから max_hold_days バーで
                       強制手仕舞いする。
    """

    be_threshold_r: float = 0.0
    trail_atr_mult: float = 0.0
    max_hold_days: int = 0

    def init(self):
        df = self.data.df
        sig_code = np.zeros(len(df), dtype=int)
        sig_code[df.get("shortExitSignal", pd.Series(False, index=df.index))] = -2
        sig_code[df.get("shortEntrySignal", pd.Series(False, index=df.index))] = 2
        self.signal = self.I(lambda: sig_code, name="Signal")

        n = len(df)
        self.short_sl_arr = self.I(
            lambda: df.get("shortSL", pd.Series(np.nan, index=df.index))
            .to_numpy(dtype=float),
            name="shortSL",
        )
        self.short_r_arr = self.I(
            lambda: df.get("shortRisk1R", pd.Series(np.nan, index=df.index))
            .to_numpy(dtype=float),
            name="shortRisk1R",
        )
        self.atr_arr = self.I(
            lambda: df.get("ATR", pd.Series(np.nan, index=df.index))
            .to_numpy(dtype=float),
            name="ATR",
        )

        self._active_1r = np.nan
        self._trail_phase = 0
        self._lowest_low_since_entry = np.nan
        self._entry_bar: int | None = None

    def _reset_trailing_state(self, risk_1r: float):
        if pd.notnull(risk_1r) and risk_1r > 0:
            self._active_1r = float(risk_1r)
        else:
            self._active_1r = np.nan
        self._trail_phase = 0
        self._lowest_low_since_entry = np.nan
        self._entry_bar = None

    def next(self):
        # --- トレイリングストップの更新 ---
        if self.position and self.position.is_short and not np.isnan(self._active_1r):
            trade = self.trades[-1]
            entry_price = trade.entry_price
            r_unit = self._active_1r
            current_low = self.data.Low[-1]

            if np.isnan(self._lowest_low_since_entry):
                self._lowest_low_since_entry = current_low
            else:
                self._lowest_low_since_entry = min(
                    self._lowest_low_since_entry, current_low
                )

            # ブレイクイーブン
            if (
                self.be_threshold_r > 0
                and self._trail_phase < 1
                and (entry_price - current_low) >= self.be_threshold_r * r_unit
            ):
                self._trail_phase = 1
                trade.sl = entry_price

            # ATR トレイリング（建値移動後のみ）
            if self.trail_atr_mult > 0 and self._trail_phase >= 1:
                atr = self.atr_arr[-1]
                if pd.notnull(atr) and not np.isnan(self._lowest_low_since_entry):
                    trail_sl = (
                        self._lowest_low_since_entry + self.trail_atr_mult * atr
                    )
                    if pd.isnull(trade.sl) or trail_sl < trade.sl:
                        trade.sl = trail_sl

        # 最大保有日数による強制手仕舞い
        if (
            self.max_hold_days > 0
            and self.position
            and self.position.is_short
            and self._entry_bar is not None
            and (len(self.data) - 1 - self._entry_bar) >= self.max_hold_days
        ):
            self.position.close()
            self._reset_trailing_state(np.nan)

        sig = self.signal[-1]

        if sig == 2 and not self.position:
            sl_val = self.short_sl_arr[-1]
            self.sell(sl=float(sl_val) if pd.notnull(sl_val) else None)
            self._reset_trailing_state(self.short_r_arr[-1])
            self._entry_bar = len(self.data) - 1

        elif sig == -2 and self.position.is_short:
            self.position.close()
            self._reset_trailing_state(np.nan)


def make_lab_strategy_class(strategy_kwargs: dict | None = None) -> type:
    """LabSignalStrategy のクラス属性を設定したサブクラスを生成する。"""
    kwargs = strategy_kwargs or {}
    class_name = "ConfiguredLabStrategy_" + "_".join(
        f"{k}={v}" for k, v in sorted(kwargs.items())
    )
    return type(class_name, (LabSignalStrategy,), kwargs)


# =========================================================
# Hypothesis 1: Break-Even + ATR Trailing
# =========================================================
def h1_break_even_atr_trailing(
    df: pd.DataFrame, params: dict | None = None
) -> pd.DataFrame:
    """
    エントリ: RSI(14) >= 70 または BB +2σ からの陰線反落。
    エグジット: 含み益が +1.0 * shortRisk1R になったら建値SL移動、
                その後は最安値 + trail_atr_mult * ATR のトレイリング。
    """
    params = params or {}
    rsi_period = int(params.get("rsi_period", 14))
    rsi_threshold = float(params.get("rsi_threshold", 70.0))
    bb_period = int(params.get("bb_period", 20))
    bb_std = float(params.get("bb_std", 2.0))
    sl_atr_mult = float(params.get("sl_atr_mult", 1.5))

    df = _validate_ohlcv(df)
    df = add_indicators(df)

    close = df["Close"]
    open_ = df["Open"]
    high = df["High"]

    df["RSI"] = calculate_rsi(close, rsi_period)
    df["BB_Upper"], df["BB_Lower"], df["BB_Middle"] = calculate_bollinger(
        close, bb_period, bb_std
    )

    overbought_rsi = df["RSI"] >= rsi_threshold
    bb_above = close > df["BB_Upper"]
    bearish_reversal = close < open_

    df["shortEntrySignal"] = overbought_rsi | (bb_above & bearish_reversal)
    df["shortExitSignal"] = False

    df["shortSL"] = high + sl_atr_mult * df["ATR"]
    df["shortRisk1R"] = df["shortSL"] - close

    df["longEntrySignal"] = False
    df["longExitSignal"] = False
    return df


# =========================================================
# Hypothesis 2: Volume Climax Short
# =========================================================
def h2_volume_climax_short(
    df: pd.DataFrame, params: dict | None = None
) -> pd.DataFrame:
    """
    エントリ: 出来高が過去20日平均の volume_mult 倍以上 かつ
              高値圏の上ヒゲ陰線。
    エグジット: 直近安値更新後の反発、または終値がSMA5を上抜け。
    """
    params = params or {}
    volume_mult = float(params.get("volume_mult", 2.0))
    lookback = int(params.get("lookback", 20))
    shadow_ratio = float(params.get("shadow_ratio", 0.5))
    near_high_pct = float(params.get("near_high_pct", 0.98))
    sl_atr_mult = float(params.get("sl_atr_mult", 1.5))

    df = _validate_ohlcv(df)
    df = add_indicators(df)

    close = df["Close"]
    open_ = df["Open"]
    high = df["High"]
    low = df["Low"]
    volume = df["Volume"]

    vol_avg = volume.rolling(window=lookback, min_periods=1).mean()
    volume_spike = volume >= vol_avg * volume_mult

    recent_high = high.rolling(window=lookback, min_periods=1).max()
    near_high = high >= recent_high * near_high_pct

    total_range = high - low
    upper_shadow = high - np.maximum(open_, close)
    upper_shadow_ratio = np.where(
        total_range > 0, upper_shadow / total_range, 0.0
    )
    long_upper_shadow = pd.Series(upper_shadow_ratio, index=df.index) >= shadow_ratio

    bearish = close < open_

    df["shortEntrySignal"] = volume_spike & near_high & long_upper_shadow & bearish

    # 直近安値更新後の反発、または SMA5 回復
    new_low = low < low.rolling(window=lookback, min_periods=1).min().shift(1)
    rebound = close > open_
    df["shortExitSignal"] = (new_low & rebound) | (close > df["SMA5"])

    df["shortSL"] = recent_high + sl_atr_mult * df["ATR"]
    df["shortRisk1R"] = df["shortSL"] - close

    df["longEntrySignal"] = False
    df["longExitSignal"] = False
    return df


# =========================================================
# Hypothesis 3: Volatility Squeeze Breakdown
# =========================================================
def h3_volatility_squeeze_breakdown(
    df: pd.DataFrame, params: dict | None = None
) -> pd.DataFrame:
    """
    エントリ: ボリンジャーバンド幅が過去60日の下位 bandwidth_pct% に収縮後、
              終値が下バンドをブレイク。
    エグジット: 終値がSMA5を上抜け。
    """
    params = params or {}
    bb_period = int(params.get("bb_period", 20))
    bb_std = float(params.get("bb_std", 2.0))
    bandwidth_lookback = int(params.get("bandwidth_lookback", 60))
    bandwidth_pct = float(params.get("bandwidth_pct", 20.0))
    sl_atr_mult = float(params.get("sl_atr_mult", 1.5))

    df = _validate_ohlcv(df)
    df = add_indicators(df)

    close = df["Close"]
    high = df["High"]

    upper, lower, middle = calculate_bollinger(close, bb_period, bb_std)
    df["BB_Upper"] = upper
    df["BB_Lower"] = lower
    df["BB_Middle"] = middle

    bandwidth = (upper - lower) / middle.replace(0, np.nan)
    bandwidth_threshold = bandwidth.rolling(
        window=bandwidth_lookback, min_periods=1
    ).quantile(bandwidth_pct / 100.0)
    squeeze = bandwidth <= bandwidth_threshold

    breakdown = close < lower

    df["shortEntrySignal"] = squeeze.shift(1).fillna(False) & breakdown
    df["shortExitSignal"] = close > df["SMA5"]

    recent_high = high.rolling(window=bb_period, min_periods=1).max()
    df["shortSL"] = recent_high + sl_atr_mult * df["ATR"]
    df["shortRisk1R"] = df["shortSL"] - close

    df["longEntrySignal"] = False
    df["longExitSignal"] = False
    return df


# =========================================================
# Hypothesis 4: Index Inverse Swing (^N225)
# =========================================================
def h4_index_inverse_swing(
    df: pd.DataFrame, params: dict | None = None
) -> pd.DataFrame:
    """
    エントリ: 日経平均（^N225）が25日線下 かつ MACD デッドクロス。
    エグジット: 終値が exit_sma_period 日線を上抜け（または max_hold_days 強制）。
    """
    params = params or {}
    sma_period = int(params.get("sma_period", 25))
    macd_fast = int(params.get("macd_fast", 12))
    macd_slow = int(params.get("macd_slow", 26))
    macd_signal_period = int(params.get("macd_signal_period", 9))
    sl_atr_mult = float(params.get("sl_atr_mult", 1.5))
    exit_sma_period = int(params.get("exit_sma_period", 5))

    df = _validate_ohlcv(df)
    df = add_indicators(df)

    close = df["Close"]
    high = df["High"]

    sma25 = close.rolling(window=sma_period, min_periods=1).mean()
    macd, macd_signal = calculate_macd(
        close, macd_fast, macd_slow, macd_signal_period
    )

    below_sma25 = close < sma25
    dead_cross = (macd < macd_signal) & (macd.shift(1) >= macd_signal.shift(1))

    df["shortEntrySignal"] = below_sma25 & dead_cross
    exit_sma = close.rolling(window=exit_sma_period, min_periods=1).mean()
    df["shortExitSignal"] = close > exit_sma

    recent_high = high.rolling(window=20, min_periods=1).max()
    df["shortSL"] = recent_high + sl_atr_mult * df["ATR"]
    df["shortRisk1R"] = df["shortSL"] - close

    df["longEntrySignal"] = False
    df["longExitSignal"] = False
    return df


# =========================================================
# レジストリ
# =========================================================
STRATEGY_REGISTRY = {
    "h1_break_even_atr_trailing": {
        "fn": h1_break_even_atr_trailing,
        "is_index": False,
        "base_params": {
            "rsi_period": 14,
            "rsi_threshold": 70.0,
            "bb_period": 20,
            "bb_std": 2.0,
            "sl_atr_mult": 1.5,
        },
        "strategy_kwargs": {"be_threshold_r": 1.0, "trail_atr_mult": 1.5},
    },
    "h2_volume_climax_short": {
        "fn": h2_volume_climax_short,
        "is_index": False,
        "base_params": {
            "volume_mult": 2.0,
            "lookback": 20,
            "shadow_ratio": 0.5,
            "near_high_pct": 0.98,
            "sl_atr_mult": 1.5,
            "max_hold_days": 3,
        },
        "strategy_kwargs": {
            "be_threshold_r": 0.0,
            "trail_atr_mult": 0.0,
            "max_hold_days": 3,
        },
    },
    "h3_volatility_squeeze_breakdown": {
        "fn": h3_volatility_squeeze_breakdown,
        "is_index": False,
        "base_params": {
            "bb_period": 20,
            "bb_std": 2.0,
            "bandwidth_lookback": 60,
            "bandwidth_pct": 20.0,
            "sl_atr_mult": 1.5,
        },
        "strategy_kwargs": {"be_threshold_r": 0.0, "trail_atr_mult": 0.0},
    },
    "h4_index_inverse_swing": {
        "fn": h4_index_inverse_swing,
        "is_index": True,
        "base_params": {
            "sma_period": 25,
            "macd_fast": 12,
            "macd_slow": 26,
            "macd_signal_period": 9,
            "sl_atr_mult": 1.5,
            "max_hold_days": 5,
            "exit_sma_period": 5,
        },
        "strategy_kwargs": {
            "be_threshold_r": 0.0,
            "trail_atr_mult": 0.0,
            "max_hold_days": 5,
        },
    },
}
