# experiments/lab_runner.py
# 4仮説の自動並列検証＋自律パラメータ最適化ループ
# 既存コードベースを一切変更せず、experiments/ 内で完結させる。

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import os
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from backtesting import Backtest

warnings.filterwarnings("ignore", category=UserWarning)

# リポジトリルートをパスに追加し、core/ および operations/ 配下を import
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.loader import load_watchlist_with_names  # noqa: E402
from core.nikkei225 import fetch_nikkei225  # noqa: E402
from experiments.strategy_lab import (  # noqa: E402
    STRATEGY_REGISTRY,
    make_lab_strategy_class,
)


# =========================================================
# 設定・定数
# =========================================================
PERIOD_1 = {"label": "2021-2026大上昇相場", "start": "2021-09-01", "end": "2026-08-31"}
PERIOD_2 = {"label": "2016-2021レンジ下落相場", "start": "2016-09-01", "end": "2021-08-31"}

CACHE_DIR = ROOT_DIR / "experiments" / "logs" / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = ROOT_DIR / "experiments" / "logs" / "autonomous_search_log.json"

# パラメータ変異範囲（型, 下限, 上限）
PARAM_RANGES: dict[str, dict[str, tuple[type, float, float]]] = {
    "h1_break_even_atr_trailing": {
        "rsi_threshold": (int, 60.0, 85.0),
        "sl_atr_mult": (float, 0.5, 3.0),
        "bb_std": (float, 1.5, 2.5),
    },
    "h2_volume_climax_short": {
        "volume_mult": (float, 1.2, 3.5),
        "shadow_ratio": (float, 0.3, 0.8),
        "sl_atr_mult": (float, 0.5, 3.0),
        "max_hold_days": (int, 2.0, 5.0),
    },
    "h3_volatility_squeeze_breakdown": {
        "bandwidth_pct": (float, 10.0, 40.0),
        "sl_atr_mult": (float, 0.5, 3.0),
    },
    "h4_index_inverse_swing": {
        "sl_atr_mult": (float, 0.5, 3.0),
        "sma_period": (int, 15.0, 60.0),
        "macd_fast": (int, 8.0, 16.0),
        "macd_slow": (int, 18.0, 35.0),
        "macd_signal_period": (int, 5.0, 15.0),
        "max_hold_days": (int, 3.0, 10.0),
        "exit_sma_period": (int, 3.0, 10.0),
    },
}


# =========================================================
# データ取得・キャッシュ
# =========================================================
def _cache_path(code: str, start: str, end: str) -> Path:
    safe_code = str(code).replace("^", "_")
    return CACHE_DIR / f"{safe_code}_{start}_{end}.pkl"


def fetch_and_cache_ticker(code: str, start: str, end: str) -> pd.DataFrame | None:
    """個別株データを yfinance から取得し、experiments/logs/cache/ に保存する。"""
    cache_path = _cache_path(code, start, end)
    if cache_path.exists():
        try:
            df = pd.read_pickle(cache_path)
            if len(df) >= 60:
                return df
        except Exception:
            pass

    ticker_symbol = f"{code}.T" if not str(code).endswith(".T") else str(code)
    try:
        ticker = yf.Ticker(ticker_symbol)
        df = ticker.history(start=start, end=end, auto_adjust=True)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        if df.empty or len(df) < 60:
            return None

        df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
        if hasattr(df.index, "tz") and df.index.tz is not None:
            df.index = df.index.tz_localize(None)

        if len(df) >= 60:
            df.to_pickle(cache_path)
        return df
    except Exception as e:
        print(f"[fetch] {code}: {type(e).__name__} - {e}")
        return None


def fetch_and_cache_index(start: str, end: str) -> pd.DataFrame:
    """日経平均（^N225）を取得しキャッシュする。"""
    cache_path = _cache_path("^N225", start, end)
    if cache_path.exists():
        try:
            return pd.read_pickle(cache_path)
        except Exception:
            pass
    df = fetch_nikkei225(start_date=start, end_date=end)
    if not df.empty:
        df.to_pickle(cache_path)
    return df


def _fetch_single_item(args):
    """ProcessPoolExecutor 用 top-level フェッチワーカー。"""
    item, start, end = args
    code, name = item
    df = fetch_and_cache_ticker(code, start, end)
    if df is None:
        return None
    return (code, name, df)


def load_watchlist_data(
    watchlist_items: list[tuple[str, str]],
    start: str,
    end: str,
    max_workers: int = 4,
) -> list[tuple[str, str, pd.DataFrame]]:
    """ウォッチリスト全銘柄を並列取得し、(code, name, df) のリストを返す。"""
    tasks = [(item, start, end) for item in watchlist_items]
    results: list[tuple[str, str, pd.DataFrame]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
        for res in executor.map(_fetch_single_item, tasks, chunksize=5):
            if res is not None:
                results.append(res)
    return results


# =========================================================
# バックテストワーカー
# =========================================================
def run_backtest_worker(args) -> pd.DataFrame | None:
    """
    単一銘柄のバックテストを実行する。
    args: (code, name, df, strategy_fn, params, strategy_kwargs)
    """
    code, name, df, strategy_fn, params, strategy_kwargs = args
    try:
        df_signals = strategy_fn(df.copy(), params)
        StrategyClass = make_lab_strategy_class(strategy_kwargs)
        bt = Backtest(
            df_signals,
            StrategyClass,
            cash=1_000_000,
            commission=0,
            finalize_trades=True,
        )
        stats = bt.run()
        trades = stats.get("_trades")
        if trades is None or trades.empty:
            return None
        trades = trades.copy()
        trades["コード"] = code
        trades["会社名"] = name
        return trades
    except Exception as e:
        print(f"[backtest] {code} ({name}): {type(e).__name__} - {e}")
        return None


def _attach_n225(df: pd.DataFrame, n225_df: pd.DataFrame | None) -> pd.DataFrame:
    if n225_df is not None and not n225_df.empty and "Close" in n225_df.columns:
        df = df.copy()
        df["N225_Close"] = n225_df["Close"].reindex(df.index).ffill()
    return df


def run_watchlist_hypothesis(
    hyp_name: str,
    params: dict,
    start: str,
    end: str,
    watchlist_data: list[tuple[str, str, pd.DataFrame]],
    n225_df: pd.DataFrame | None,
    max_workers: int = 4,
) -> tuple[dict | None, pd.DataFrame]:
    """ウォッチリスト銘柄に対し1仮説を検証し、パターン単位の指標を返す。"""
    registry = STRATEGY_REGISTRY[hyp_name]
    fn = registry["fn"]
    strategy_kwargs = registry["strategy_kwargs"].copy()

    tasks = []
    for code, name, df in watchlist_data:
        df = _attach_n225(df, n225_df)
        tasks.append((code, name, df, fn, params, strategy_kwargs))

    all_trades: list[pd.DataFrame] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
        for res in executor.map(run_backtest_worker, tasks, chunksize=5):
            if res is not None:
                all_trades.append(res)

    if not all_trades:
        return None, pd.DataFrame()
    combined = pd.concat(all_trades, ignore_index=True)
    metrics = compute_pattern_metrics(all_trades)
    return metrics, combined


def run_index_hypothesis(
    hyp_name: str,
    params: dict,
    index_df: pd.DataFrame,
) -> tuple[dict | None, pd.DataFrame]:
    """指数（^N225）に対し1仮説を検証する。"""
    registry = STRATEGY_REGISTRY[hyp_name]
    fn = registry["fn"]
    strategy_kwargs = registry["strategy_kwargs"].copy()

    args = ("^N225", "日経平均", index_df, fn, params, strategy_kwargs)
    trades = run_backtest_worker(args)
    if trades is None:
        return None, pd.DataFrame()
    metrics = compute_pattern_metrics([trades])
    return metrics, trades


# =========================================================
# 指標計算
# =========================================================
def compute_pattern_metrics(all_trades_list: list[pd.DataFrame]) -> dict | None:
    """トレード詳細リストからパターン単位の評価指標を計算する。

    Backtesting.py の _trades 英語カラムをそのまま使用する。
    """
    if not all_trades_list:
        return None

    df = pd.concat(all_trades_list, ignore_index=True)
    if df.empty:
        return None

    pnl = df["PnL"]
    returns = df["ReturnPct"]

    wins = pnl > 0
    losses = pnl < 0
    total_trades = int(len(df))

    win_rate = float(wins.mean()) if total_trades > 0 else 0.0
    avg_gain = float(returns[wins].mean()) if wins.any() else 0.0
    avg_loss = float(abs(returns[losses].mean())) if losses.any() else 0.0

    if avg_loss > 0:
        rr = avg_gain / avg_loss
    else:
        rr = np.inf if avg_gain > 0 else np.nan

    gross_profit = float(pnl[wins].sum()) if wins.any() else 0.0
    gross_loss = float(abs(pnl[losses].sum())) if losses.any() else 0.0

    if gross_loss > 0:
        pf = gross_profit / gross_loss
    else:
        pf = np.inf if gross_profit > 0 else np.nan

    return {
        "pf": pf,
        "win_rate": win_rate,
        "rr": rr,
        "trades": total_trades,
        "avg_gain": avg_gain,
        "avg_loss": avg_loss,
    }


# =========================================================
# 指標・合格判定
# =========================================================
def _finite(value, default=0.0):
    if value is None:
        return default
    if isinstance(value, float):
        if np.isnan(value) or np.isinf(value):
            return default
    return value


def evaluate_pass_criteria(
    metrics_p1: dict | None,
    metrics_p2: dict | None,
    combined_metrics: dict | None,
) -> tuple[bool, dict]:
    """再定義された合格基準を満たすか判定する。"""
    details = {
        "p1_pf": 0.0,
        "p2_pf": 0.0,
        "p1_trades": 0,
        "p2_trades": 0,
        "combined_pf": 0.0,
        "combined_wr": 0.0,
        "combined_rr": 0.0,
        "type_a": False,
        "type_b": False,
        "passed": False,
    }

    if metrics_p1 is None or metrics_p2 is None or combined_metrics is None:
        return False, details

    p1_pf = _finite(metrics_p1.get("pf"), 0.0)
    p2_pf = _finite(metrics_p2.get("pf"), 0.0)
    p1_trades = int(_finite(metrics_p1.get("trades"), 0))
    p2_trades = int(_finite(metrics_p2.get("trades"), 0))

    period_ok = p1_pf >= 1.00 and p2_pf >= 1.25 and p1_trades >= 30 and p2_trades >= 30

    pf = _finite(combined_metrics.get("pf"), 0.0)
    wr = _finite(combined_metrics.get("win_rate"), 0.0)
    rr = _finite(combined_metrics.get("rr"), 0.0)

    type_a = wr >= 0.35 and rr >= 1.8 and pf >= 1.15
    type_b = wr >= 0.52 and rr >= 1.0 and pf >= 1.15

    passed = period_ok and (type_a or type_b)

    details.update(
        {
            "p1_pf": round(p1_pf, 3),
            "p2_pf": round(p2_pf, 3),
            "p1_trades": p1_trades,
            "p2_trades": p2_trades,
            "combined_pf": round(pf, 3),
            "combined_wr": round(wr, 3),
            "combined_rr": round(rr, 3),
            "type_a": type_a,
            "type_b": type_b,
            "passed": passed,
        }
    )
    return passed, details


def compute_combined_metrics(
    trades_p1: pd.DataFrame, trades_p2: pd.DataFrame
) -> dict | None:
    """2期間のトレード詳細を結合して総合指標を計算する。"""
    frames = [f for f in (trades_p1, trades_p2) if not f.empty]
    if not frames:
        return None
    return compute_pattern_metrics(frames)


def score_result(combined_metrics: dict | None) -> float:
    """最適化用スコア（combined PF を主軸とし、取引数で微調整）。"""
    if combined_metrics is None:
        return -999.0
    pf = _finite(combined_metrics.get("pf"), 0.0)
    trades = int(_finite(combined_metrics.get("trades"), 0))
    return pf + min(trades, 500) * 0.0001


# =========================================================
# パラメータ最適化
# =========================================================
def generate_variations(
    base_params: dict,
    hyp_name: str,
    cycle: int = 0,
    num_variations: int = 12,
    rng: np.random.Generator | None = None,
) -> list[dict]:
    """
    現在の最良パラメータ近辺を探索するバリエーションを生成する。
    ローカルグリッド変異に加え、周期が進むごとにランダムリスタートを増やして
    局所解に陥らないようにする。
    """
    if rng is None:
        rng = np.random.default_rng(42 + cycle)

    rules = PARAM_RANGES.get(hyp_name, {})
    if not rules:
        return [base_params.copy()]

    variations: list[dict] = [base_params.copy()]

    # 各パラメータを ±1 ステップ変化させたものを追加
    for key, (ptype, low, high) in rules.items():
        current = base_params.get(key)
        if current is None:
            continue
        if ptype is int:
            step = max(1, int((high - low) * 0.1))
            up = min(high, current + step)
            down = max(low, current - step)
        else:
            step = (high - low) * 0.1
            up = min(high, round(current + step, 2))
            down = max(low, round(current - step, 2))

        if up != current:
            p = base_params.copy()
            p[key] = int(up) if ptype is int else float(up)
            variations.append(p)
        if down != current:
            p = base_params.copy()
            p[key] = int(down) if ptype is int else float(down)
            variations.append(p)

    # ランダム変異（周期が進むほど広範囲に探索）
    exploration_ratio = min(0.5, 0.15 + cycle * 0.05)
    while len(variations) < num_variations:
        p = base_params.copy()
        num_mutations = rng.integers(1, min(4, len(rules)) + 1)
        keys = rng.choice(list(rules.keys()), size=num_mutations, replace=False)
        for key in keys:
            ptype, low, high = rules[key]
            current = p[key]
            span = high - low
            if ptype is int:
                delta = rng.integers(
                    -max(1, int(span * exploration_ratio)),
                    max(1, int(span * exploration_ratio)) + 1,
                )
                new_val = int(np.clip(current + delta, low, high))
            else:
                delta = rng.uniform(-span * exploration_ratio, span * exploration_ratio)
                new_val = float(round(np.clip(current + delta, low, high), 2))
            p[key] = new_val
        variations.append(p)

    # H4 の MACD パラメータ整合性を保証（fast < slow）
    if hyp_name == "h4_index_inverse_swing":
        for v in variations:
            if v.get("macd_fast", 0) >= v.get("macd_slow", 1):
                v["macd_slow"] = v["macd_fast"] + 1

    # 重複除去
    seen = set()
    unique = []
    for v in variations:
        key = tuple(sorted(v.items()))
        if key not in seen:
            seen.add(key)
            unique.append(v)
    return unique[:num_variations]


# =========================================================
# ロギング
# =========================================================
def load_log() -> list[dict]:
    if LOG_FILE.exists():
        try:
            with open(LOG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def append_log(entry: dict) -> None:
    log = load_log()
    log.append(entry)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2, default=str)


# =========================================================
# 実行・自律ループ
# =========================================================
def run_single_evaluation(
    hyp_name: str,
    params: dict,
    period_data: dict,
    watchlist_data: list | None,
    index_df: pd.DataFrame | None,
    max_workers: int,
    cycle: int,
    eval_index: int,
) -> dict:
    """1仮説・1パラメータセットを2期間で検証し、結果をログへ追記する。"""
    registry = STRATEGY_REGISTRY[hyp_name]

    print(
        f"\n[Cycle {cycle} Eval {eval_index}] {hyp_name} / params={params}"
    )

    if registry["is_index"]:
        m1, t1 = run_index_hypothesis(hyp_name, params, index_df[PERIOD_1["label"]])
        m2, t2 = run_index_hypothesis(hyp_name, params, index_df[PERIOD_2["label"]])
    else:
        m1, t1 = run_watchlist_hypothesis(
            hyp_name,
            params,
            PERIOD_1["start"],
            PERIOD_1["end"],
            watchlist_data[PERIOD_1["label"]],
            index_df[PERIOD_1["label"]],
            max_workers,
        )
        m2, t2 = run_watchlist_hypothesis(
            hyp_name,
            params,
            PERIOD_2["start"],
            PERIOD_2["end"],
            watchlist_data[PERIOD_2["label"]],
            index_df[PERIOD_2["label"]],
            max_workers,
        )

    combined = compute_combined_metrics(t1, t2)
    passed, details = evaluate_pass_criteria(m1, m2, combined)
    score = score_result(combined)

    entry = {
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "cycle": cycle,
        "eval_index": eval_index,
        "hypothesis": hyp_name,
        "params": params,
        "period_1": {
            "label": PERIOD_1["label"],
            "pf": _finite(m1.get("pf"), 0.0) if m1 else 0.0,
            "win_rate": _finite(m1.get("win_rate"), 0.0) if m1 else 0.0,
            "rr": _finite(m1.get("rr"), 0.0) if m1 else 0.0,
            "trades": int(_finite(m1.get("trades"), 0)) if m1 else 0,
        },
        "period_2": {
            "label": PERIOD_2["label"],
            "pf": _finite(m2.get("pf"), 0.0) if m2 else 0.0,
            "win_rate": _finite(m2.get("win_rate"), 0.0) if m2 else 0.0,
            "rr": _finite(m2.get("rr"), 0.0) if m2 else 0.0,
            "trades": int(_finite(m2.get("trades"), 0)) if m2 else 0,
        },
        "combined": {
            "pf": _finite(combined.get("pf"), 0.0) if combined else 0.0,
            "win_rate": _finite(combined.get("win_rate"), 0.0) if combined else 0.0,
            "rr": _finite(combined.get("rr"), 0.0) if combined else 0.0,
            "trades": int(_finite(combined.get("trades"), 0)) if combined else 0,
        },
        "pass_details": details,
        "score": score,
        "passed": passed,
    }
    append_log(entry)

    status = "PASS" if passed else "FAIL"
    print(
        f"  -> {status} | P1 PF={entry['period_1']['pf']:.2f}"
        f" P2 PF={entry['period_2']['pf']:.2f}"
        f" Combined PF={entry['combined']['pf']:.2f}"
        f" WR={entry['combined']['win_rate']:.2%}"
        f" RR={entry['combined']['rr']:.2f}"
        f" Trades={entry['combined']['trades']}"
    )
    return entry


def select_top_hypotheses(
    results: list[dict], top_n: int = 2
) -> list[tuple[str, dict]]:
    """combined PF スコアで上位 N 仮説を選び、(hyp_name, best_params) を返す。"""
    by_hyp: dict[str, dict] = {}
    for r in results:
        h = r["hypothesis"]
        if h not in by_hyp or r["score"] > by_hyp[h]["score"]:
            by_hyp[h] = r

    sorted_hyps = sorted(by_hyp.values(), key=lambda x: x["score"], reverse=True)
    return [(r["hypothesis"], r["params"]) for r in sorted_hyps[:top_n]]


def run_autonomous_loop(
    max_cycles: int,
    max_workers: int,
    top_n: int,
    watchlist_items: list[tuple[str, str]],
) -> list[dict]:
    """全仮説の初回検証から、上位ロジックの自律最適化ループまでを実行する。"""

    # データを2期間分取得
    print("=== データ取得フェーズ ===")
    print(f"{PERIOD_1['label']} ({PERIOD_1['start']} ~ {PERIOD_1['end']})")
    watchlist_data_p1 = load_watchlist_data(
        watchlist_items, PERIOD_1["start"], PERIOD_1["end"], max_workers
    )
    n225_p1 = fetch_and_cache_index(PERIOD_1["start"], PERIOD_1["end"])

    print(f"\n{PERIOD_2['label']} ({PERIOD_2['start']} ~ {PERIOD_2['end']})")
    watchlist_data_p2 = load_watchlist_data(
        watchlist_items, PERIOD_2["start"], PERIOD_2["end"], max_workers
    )
    n225_p2 = fetch_and_cache_index(PERIOD_2["start"], PERIOD_2["end"])

    watchlist_data = {
        PERIOD_1["label"]: watchlist_data_p1,
        PERIOD_2["label"]: watchlist_data_p2,
    }
    index_df = {
        PERIOD_1["label"]: n225_p1,
        PERIOD_2["label"]: n225_p2,
    }

    print(
        f"\n取得完了: P1={len(watchlist_data_p1)}銘柄, P2={len(watchlist_data_p2)}銘柄"
    )

    # 初回: 全4仮説をベースパラメータで検証
    print("\n=== 初回: 全4仮説一括検証 ===")
    base_results: list[dict] = []
    eval_index = 0
    for hyp_name in STRATEGY_REGISTRY.keys():
        eval_index += 1
        params = STRATEGY_REGISTRY[hyp_name]["base_params"].copy()
        entry = run_single_evaluation(
            hyp_name,
            params,
            None,
            watchlist_data,
            index_df,
            max_workers,
            cycle=0,
            eval_index=eval_index,
        )
        base_results.append(entry)
        if entry["passed"]:
            print(f"\n>>> 合格基準を達成しました: {hyp_name}")
            return base_results

    # 上位ロジックの選定
    top_hypotheses = select_top_hypotheses(base_results, top_n=top_n)
    print(f"\n=== 上位 {len(top_hypotheses)} ロジックを最適化対象とします ===")
    for h, p in top_hypotheses:
        print(f"  - {h}: base_params={p}")

    # 自律最適化ループ
    all_results = list(base_results)
    current_best: dict[str, dict] = {h: p for h, p in top_hypotheses}

    for cycle in range(1, max_cycles + 1):
        print(f"\n=== 最適化 Cycle {cycle}/{max_cycles} ===")

        cycle_results: list[dict] = []
        eval_index = 0
        for hyp_name in list(current_best.keys()):
            base_params = current_best[hyp_name]
            variations = generate_variations(
                base_params, hyp_name, cycle=cycle, num_variations=12
            )
            print(
                f"\n{hyp_name}: {len(variations)} パラメータバリエーションを評価"
            )
            best_in_hyp: dict | None = None

            for params in variations:
                eval_index += 1
                entry = run_single_evaluation(
                    hyp_name,
                    params,
                    None,
                    watchlist_data,
                    index_df,
                    max_workers,
                    cycle=cycle,
                    eval_index=eval_index,
                )
                all_results.append(entry)
                cycle_results.append(entry)

                if entry["passed"]:
                    print(f"\n>>> 合格基準を達成しました: {hyp_name} @ {params}")
                    return all_results

                if best_in_hyp is None or entry["score"] > best_in_hyp["score"]:
                    best_in_hyp = entry

            if best_in_hyp is not None:
                current_best[hyp_name] = best_in_hyp["params"]
                print(
                    f"  {hyp_name} 最良更新 -> score={best_in_hyp['score']:.4f},"
                    f" params={best_in_hyp['params']}"
                )

        if not cycle_results:
            print("  評価対象がありません。ループを終了します。")
            break

    print("\n=== 最大サイクル到達、または全探索完了 ===")
    return all_results


# =========================================================
# レポート出力
# =========================================================
def print_final_report(all_results: list[dict]) -> None:
    """全結果から最良パターンを選定し、コンソールにレポートを出力する。"""
    passing = [r for r in all_results if r.get("passed")]
    if passing:
        best = max(passing, key=lambda r: r["score"])
        print("\n" + "=" * 60)
        print("【合格パターン発見】")
        print("=" * 60)
    else:
        best = max(all_results, key=lambda r: r["score"])
        print("\n" + "=" * 60)
        print("【合格基準未達成。最もエッジに近かったパターン】")
        print("=" * 60)

    print(f"ロジック: {best['hypothesis']}")
    print(f"パラメータ: {best['params']}")
    print(f"サイクル: {best['cycle']}, 評価番号: {best['eval_index']}")
    print("-" * 60)
    print(
        f"期間① {best['period_1']['label']}:"
        f" PF={best['period_1']['pf']:.3f}"
        f" WinRate={best['period_1']['win_rate']:.2%}"
        f" RR={best['period_1']['rr']:.2f}"
        f" Trades={best['period_1']['trades']}"
    )
    print(
        f"期間② {best['period_2']['label']}:"
        f" PF={best['period_2']['pf']:.3f}"
        f" WinRate={best['period_2']['win_rate']:.2%}"
        f" RR={best['period_2']['rr']:.2f}"
        f" Trades={best['period_2']['trades']}"
    )
    print(
        f"総合: PF={best['combined']['pf']:.3f}"
        f" WinRate={best['combined']['win_rate']:.2%}"
        f" RR={best['combined']['rr']:.2f}"
        f" Trades={best['combined']['trades']}"
    )
    print(f"合格詳細: {best['pass_details']}")
    print(f"\nログ保存先: {LOG_FILE}")

    # 各仮説の最良結果サマリー
    print("\n" + "=" * 60)
    print("【仮説別 最良結果サマリー】")
    print("=" * 60)
    by_hyp: dict[str, dict] = {}
    for r in all_results:
        h = r["hypothesis"]
        if h not in by_hyp or r["score"] > by_hyp[h]["score"]:
            by_hyp[h] = r

    for h, r in by_hyp.items():
        print(
            f"{h}: P1_PF={r['period_1']['pf']:.2f}"
            f" P2_PF={r['period_2']['pf']:.2f}"
            f" Comb_PF={r['combined']['pf']:.2f}"
            f" WR={r['combined']['win_rate']:.2%}"
            f" RR={r['combined']['rr']:.2f}"
            f" Trades={r['combined']['trades']}"
            f" Passed={r['passed']}"
        )


# =========================================================
# メイン
# =========================================================
def main():
    parser = argparse.ArgumentParser(
        description="Experiments: autonomous short-selling strategy search"
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=5,
        help="合格パターンが出ない場合の最大最適化サイクル数（初回を除く）",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=4,
        help="並列ワーカー数",
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=2,
        help="最適化対象とする上位ロジック数",
    )
    args = parser.parse_args()

    # 既存ログをクリアして新規実験を開始
    if LOG_FILE.exists():
        LOG_FILE.unlink()
        print(f"[INFO] 既存ログをクリアしました: {LOG_FILE}")

    watchlist_items = load_watchlist_with_names(
        ROOT_DIR / "data" / "watchlist_jpx400.csv"
    )
    print(f"ウォッチリスト銘柄数: {len(watchlist_items)}")

    all_results = run_autonomous_loop(
        max_cycles=args.max_cycles,
        max_workers=args.max_workers,
        top_n=args.top_n,
        watchlist_items=watchlist_items,
    )

    print_final_report(all_results)


if __name__ == "__main__":
    main()
