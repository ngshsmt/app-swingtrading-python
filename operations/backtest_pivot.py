# operations/backtest_pivot.py
# strategy_no6 用 2期間自動一括並列検証ランナー

import argparse
import concurrent.futures
import datetime
import json
import os
import pickle
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.loader import load_watchlist_with_names
from core.nikkei225 import fetch_nikkei225
from operations.backtest import CustomSignalStrategy

warnings.filterwarnings("ignore", category=UserWarning)

SAVE_PATH = os.environ.get("SAVE_PATH")

CACHE_DIR = ROOT_DIR / "data" / ".pivot_cache"
LOGS_DIR = ROOT_DIR / "logs"

STRATEGY_NAME = "strategy_no6"
MODE = "short_only"

CRITERIA = {"pf": 1.2, "win_rate": 0.45, "rr": 2.0, "min_trades": 20}

PERIODS = {
    "period_2021_2026": ("2021-09-01", "2026-08-31"),
    "period_2016_2021": ("2016-09-01", "2021-08-31"),
}

FETCH_START = "2016-01-01"
FETCH_END = "2026-09-01"


def _cache_path(code: str, start: str, end: str) -> Path:
    safe_code = str(code).replace("^", "_")
    return CACHE_DIR / f"{safe_code}_{start}_{end}.pkl"


def fetch_stock_data(code: str, start: str, end: str) -> pd.DataFrame | None:
    """個別株または指数の日足データを取得する。取得結果はローカルキャッシュに保存する。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = _cache_path(code, start, end)
    if cache_path.exists():
        try:
            with open(cache_path, "rb") as f:
                df = pickle.load(f)
            if df is not None and not df.empty:
                return df
        except Exception:
            pass

    ticker_symbol = str(code) if str(code).startswith("^") else f"{code}.T"
    try:
        ticker = yf.Ticker(ticker_symbol)
        df = ticker.history(start=start, end=end, auto_adjust=True)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        required_cols = ["Open", "High", "Low", "Close"]
        if df.empty or not all(col in df.columns for col in required_cols):
            return None
        if "Volume" not in df.columns:
            df["Volume"] = 0

        df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
        if hasattr(df.index, "tz") and df.index.tz is not None:
            df.index = df.index.tz_localize(None)

        if len(df) < 60:
            return None

        with open(cache_path, "wb") as f:
            pickle.dump(df, f)
        return df
    except Exception as e:
        print(f"[fetch error] {code}: {type(e).__name__} - {e}")
        return None


def prefetch_all_stock_data(
    watchlist_items: list[tuple[str, str]], start: str, end: str, max_workers: int = 4
) -> dict[str, pd.DataFrame]:
    """ウォッチリスト全銘柄のデータを並列取得し、辞書で返す。"""
    codes = [code for code, _ in watchlist_items]
    data: dict[str, pd.DataFrame] = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
        results = list(
            executor.map(
                fetch_stock_data,
                codes,
                [start] * len(codes),
                [end] * len(codes),
                chunksize=5,
            )
        )
    for (code, _), df in zip(watchlist_items, results):
        if df is not None and not df.empty:
            data[code] = df
    return data


def _make_pattern_id(flags: dict) -> str:
    entry = flags.get("entry_type", "unknown")
    exit_ = flags.get("exit_type", "unknown")
    if flags.get("is_index_short"):
        return f"{entry}__{exit_}"
    return f"A_{entry}__B_{exit_}"


def generate_pivot_patterns() -> list[dict]:
    """検証対象の pivot_flags パターンを生成する。"""
    entries = ["overheat_rsi", "overheat_sma_divergence", "overheat_bb_reversal"]
    exits = ["time_stop_1d", "time_stop_2d", "quick_tp_1r"]
    patterns: list[dict] = []
    for entry in entries:
        for exit_ in exits:
            patterns.append(
                {"entry_type": entry, "exit_type": exit_, "is_index_short": False}
            )
    # 指数ショートパターン
    for exit_ in ["time_stop_1d", "time_stop_2d"]:
        patterns.append(
            {"entry_type": "index_n225", "exit_type": exit_, "is_index_short": True}
        )
    return patterns


def process_ticker_pivot(task: tuple) -> tuple[str, str, str, pd.DataFrame]:
    """
    1タスク（1パターン・1期間・1銘柄）のバックテストを実行する。
    戻り値: (pattern_id, period_id, code, trades_df)
    """
    pattern_id, period_id, code, name, full_df, start, end, n225_df, pivot_flags = task

    mask = (full_df.index >= start) & (full_df.index <= end)
    df = full_df.loc[mask].copy()
    if len(df) < 60:
        return pattern_id, period_id, code, pd.DataFrame()

    if not str(code).startswith("^") and n225_df is not None and not n225_df.empty:
        df["N225_Close"] = n225_df["Close"].reindex(df.index).ffill()

    try:
        CustomSignalStrategy.strategy_name = STRATEGY_NAME
        CustomSignalStrategy.mode = MODE
        CustomSignalStrategy.plan_flags = pivot_flags

        from backtesting import Backtest

        bt = Backtest(
            df, CustomSignalStrategy, cash=1_000_000, commission=0, finalize_trades=True
        )
        stats = bt.run()
        trades = stats["_trades"].copy()
        if trades.empty:
            return pattern_id, period_id, code, pd.DataFrame()

        trades["コード"] = code
        trades["会社名"] = name
        trades["バーの本数"] = trades["ExitBar"] - trades["EntryBar"]
        for col in ["EntryTime", "ExitTime"]:
            if col in trades.columns:
                trades[col] = pd.to_datetime(trades[col]).dt.strftime("%Y-%m-%d %H:%M")
        if "ReturnPct" in trades.columns:
            trades["ReturnPct"] = trades["ReturnPct"].round(4)

        rename_dict = {
            "Size": "取引株数",
            "EntryPrice": "新規建価格",
            "ExitPrice": "決済価格",
            "PnL": "損益金額",
            "ReturnPct": "損益率",
            "Commission": "手数料",
            "EntryTime": "新規建日時",
            "ExitTime": "決済日時",
            "Duration": "保有期間",
        }
        trades = trades.rename(columns=rename_dict)
        return pattern_id, period_id, code, trades
    except Exception as e:
        print(f"[backtest error] {pattern_id} {period_id} {code}: {type(e).__name__} - {e}")
        return pattern_id, period_id, code, pd.DataFrame()


def compute_pattern_metrics(all_trades_list: list[pd.DataFrame]) -> dict | None:
    """トレード詳細リストからパターン単位の評価指標を計算する。"""
    if not all_trades_list:
        return None
    df = pd.concat(all_trades_list, ignore_index=True)
    if df.empty:
        return None

    pnl = df["損益金額"]
    returns = df["損益率"]

    wins = pnl > 0
    losses = pnl < 0
    total_trades = int(len(df))

    win_rate = float(wins.mean()) if total_trades > 0 else 0.0
    avg_gain = float(returns[wins].mean()) if wins.any() else 0.0
    avg_loss = float(abs(returns[losses].mean())) if losses.any() else 0.0

    rr = avg_gain / avg_loss if avg_loss > 0 else (np.inf if avg_gain > 0 else np.nan)

    gross_profit = float(pnl[wins].sum()) if wins.any() else 0.0
    gross_loss = float(abs(pnl[losses].sum())) if losses.any() else 0.0
    pf = (
        gross_profit / gross_loss
        if gross_loss > 0
        else (np.inf if gross_profit > 0 else np.nan)
    )

    return {
        "pf": pf,
        "win_rate": win_rate,
        "rr": rr,
        "trades": total_trades,
        "avg_gain": avg_gain,
        "avg_loss": avg_loss,
    }


def period_passed(metrics: dict | None) -> bool:
    if metrics is None:
        return False
    return (
        metrics["pf"] >= CRITERIA["pf"]
        and metrics["win_rate"] >= CRITERIA["win_rate"]
        and metrics["rr"] >= CRITERIA["rr"]
        and metrics["trades"] >= CRITERIA["min_trades"]
    )


def build_summary_table(pattern_results: list[dict]) -> pd.DataFrame:
    """コンソール出力用サマリーテーブルを作成する。"""
    rows = []
    for r in pattern_results:
        rows.append(
            {
                "pattern_id": r["pattern_id"],
                "PF_21_26": r["period_2021_2026"]["pf"],
                "WR_21_26": r["period_2021_2026"]["win_rate"],
                "RR_21_26": r["period_2021_2026"]["rr"],
                "Tr_21_26": r["period_2021_2026"]["trades"],
                "P_21_26": r["period_2021_2026"]["passed"],
                "PF_16_21": r["period_2016_2021"]["pf"],
                "WR_16_21": r["period_2016_2021"]["win_rate"],
                "RR_16_21": r["period_2016_2021"]["rr"],
                "Tr_16_21": r["period_2016_2021"]["trades"],
                "P_16_21": r["period_2016_2021"]["passed"],
                "passed_both": r["passed_both"],
            }
        )
    return pd.DataFrame(rows)


def run_pivot_test(args) -> dict:
    """全パターン × 全期間 のバックテストを実行し、結果辞書を返す。"""
    watchlist_items = load_watchlist_with_names(ROOT_DIR / "data" / "watchlist_jpx400.csv")
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    print("日経平均株価データ（^N225）を取得中...")
    n225_full = fetch_nikkei225(start_date=FETCH_START, end_date=FETCH_END, period=None)
    if n225_full.empty:
        print("[警告] 日経平均データの取得に失敗しました。")
    else:
        print(f"日経平均データを取得しました（{len(n225_full)} 件）。")

    print(f"ウォッチリスト {len(watchlist_items)} 銘柄の株価データを取得・キャッシュ中...")
    stock_data = prefetch_all_stock_data(
        watchlist_items, FETCH_START, FETCH_END, max_workers=args.workers
    )
    print(f"取得完了: {len(stock_data)} / {len(watchlist_items)} 銘柄")

    patterns = generate_pivot_patterns()
    print(f"\n検証パターン数: {len(patterns)}")
    for p in patterns:
        print(f"  {_make_pattern_id(p)} -> {p}")

    # タスク構築
    tasks = []
    for pat in patterns:
        pattern_id = _make_pattern_id(pat)
        if pat.get("is_index_short"):
            universe = [("^N225", "日経平均")]
        else:
            universe = watchlist_items

        for period_id, (start, end) in PERIODS.items():
            for code, name in universe:
                full_df = n225_full if code == "^N225" else stock_data.get(code)
                if full_df is None or full_df.empty:
                    continue
                tasks.append(
                    (
                        pattern_id,
                        period_id,
                        code,
                        name,
                        full_df,
                        start,
                        end,
                        n225_full,
                        pat,
                    )
                )

    print(f"\n実行タスク数: {len(tasks)}")
    print("ProcessPoolExecutor で並列バックテストを実行中...")

    results = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as executor:
        for res in executor.map(process_ticker_pivot, tasks, chunksize=5):
            results.append(res)

    # パターン × 期間 ごとに集計
    grouped: dict[tuple[str, str], list[pd.DataFrame]] = {}
    for pattern_id, period_id, _code, trades_df in results:
        if trades_df.empty:
            continue
        grouped.setdefault((pattern_id, period_id), []).append(trades_df)

    pattern_results = []
    for pat in patterns:
        pattern_id = _make_pattern_id(pat)
        period_metrics: dict[str, dict] = {}
        for period_id in PERIODS.keys():
            metrics = compute_pattern_metrics(grouped.get((pattern_id, period_id), []))
            if metrics is None:
                metrics = {
                    "pf": 0.0,
                    "win_rate": 0.0,
                    "rr": 0.0,
                    "trades": 0,
                    "avg_gain": 0.0,
                    "avg_loss": 0.0,
                }
            metrics["passed"] = period_passed(metrics)
            period_metrics[period_id] = metrics

        passed_both = (
            period_metrics["period_2021_2026"]["passed"]
            and period_metrics["period_2016_2021"]["passed"]
        )
        pattern_results.append(
            {
                "pattern_id": pattern_id,
                "flags": pat,
                "period_2021_2026": period_metrics["period_2021_2026"],
                "period_2016_2021": period_metrics["period_2016_2021"],
                "passed_both": passed_both,
            }
        )

    # 最良パターン選定（PF 重視、トレード数、勝率の順）
    passed_patterns = [r for r in pattern_results if r["passed_both"]]
    best_pattern = None
    if passed_patterns:
        best = max(
            passed_patterns,
            key=lambda r: (
                r["period_2021_2026"]["pf"] + r["period_2016_2021"]["pf"],
                r["period_2021_2026"]["trades"] + r["period_2016_2021"]["trades"],
                r["period_2021_2026"]["win_rate"]
                + r["period_2016_2021"]["win_rate"],
            ),
        )
        best_pattern = best["pattern_id"]

    any_passed_both = best_pattern is not None

    # コンソールサマリー
    print("\n" + "=" * 120)
    print("strategy_no6 2期間自動一括検証 サマリー")
    print("=" * 120)
    df_summary = build_summary_table(pattern_results)
    if not df_summary.empty:
        # 見やすくフォーマット
        pd.set_option("display.max_columns", None)
        pd.set_option("display.width", 200)
        print(df_summary.to_string(index=False))
    else:
        print("サマリーが生成できませんでした。")

    print("\n" + "=" * 120)
    if any_passed_both:
        print(f"合格パターンあり: {best_pattern}")
        best_row = next(r for r in pattern_results if r["pattern_id"] == best_pattern)
        print(
            f"  期間① PF={best_row['period_2021_2026']['pf']:.2f} "
            f"WinRate={best_row['period_2021_2026']['win_rate']:.2%} "
            f"RR={best_row['period_2021_2026']['rr']:.2f} "
            f"Trades={best_row['period_2021_2026']['trades']}"
        )
        print(
            f"  期間② PF={best_row['period_2016_2021']['pf']:.2f} "
            f"WinRate={best_row['period_2016_2021']['win_rate']:.2%} "
            f"RR={best_row['period_2016_2021']['rr']:.2f} "
            f"Trades={best_row['period_2016_2021']['trades']}"
        )
    else:
        print("両期間同時合格パターンはありませんでした。")
    print("=" * 120)

    metrics_payload = {
        "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
        "criteria": CRITERIA,
        "results": pattern_results,
        "best_pattern": best_pattern,
        "any_passed_both": any_passed_both,
    }
    return metrics_payload


def print_ai_placeholder(best_pattern):
    flags_str = json.dumps(best_pattern, ensure_ascii=False, sort_keys=True) if best_pattern else "{}"
    print("\n--- AI CLI 呼び出しプレースホルダー ---")
    print(f"kilo ai-cli --strategy {STRATEGY_NAME} --mode {MODE} --pivot-flags '{flags_str}'")
    print(
        f"\nstrategy_no6 {MODE} の2期間並列検証で、"
        "PF>=1.2 かつ 勝率>=45% かつ RR>=2.0 かつ Trades>=20 を両期間同時に満たす合格パターンがありませんでした。"
        "現状の pivot_flags に対する改善案（新規 entry/exit 条件、パラメータ調整、条件緩和など）を提示してください。"
    )


def save_loop_metrics(metrics: dict):
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    metrics_path = LOGS_DIR / "loop_metrics_pivot.json"
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    print(f"\n[出力完了] ループメトリクスを '{metrics_path}' に保存しました。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="strategy_no6 2期間自動一括並列検証ランナー"
    )
    parser.add_argument(
        "--no-csv",
        action="store_true",
        help="CSV を出力せず、全 pivot_flags パターンを並列検証する",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="AI 呼び出しを行わず、コマンドとプロンプトのみ表示する",
    )
    parser.add_argument(
        "--max-loops",
        type=int,
        default=1,
        help="合格パターンが出ない場合の最大ループ回数",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="並列ワーカー数",
    )
    args = parser.parse_args()

    if not args.no_csv:
        parser.error("本スクリプトは --no-csv モード専用です。")

    loop_count = 0
    final_metrics = None

    while loop_count < args.max_loops:
        loop_count += 1
        print(f"\n===== ループ {loop_count} / {args.max_loops} =====")
        final_metrics = run_pivot_test(args)

        if final_metrics["any_passed_both"]:
            print("\n両期間合格パターンが見つかりました。検証を終了します。")
            break

        if args.dry_run:
            print("\n--dry-run が指定されたため、AI 呼び出しは行いません。")
            print_ai_placeholder(final_metrics["best_pattern"])
            break

        if loop_count >= args.max_loops:
            print(f"\n最大ループ回数 {args.max_loops} に到達しました。")
            print_ai_placeholder(final_metrics["best_pattern"])
        else:
            print(f"\n合格パターンが見つかりませんでした。ループを継続します ({loop_count}/{args.max_loops})")

    if final_metrics is not None:
        save_loop_metrics(final_metrics)
