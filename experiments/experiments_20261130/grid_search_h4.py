"""
H4 (Index Inverse Swing) のパラメータ空間をグリッド探索する。
experiments/ 内の独立スクリプトとして、既存コードは一切変更しない。
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from backtesting import Backtest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.nikkei225 import fetch_nikkei225  # noqa: E402
from experiments.strategy_lab import h4_index_inverse_swing, make_lab_strategy_class  # noqa: E402
from experiments.lab_runner import compute_pattern_metrics, evaluate_pass_criteria  # noqa: E402

PERIOD_1 = {"label": "2021-2026大上昇相場", "start": "2021-09-01", "end": "2026-08-31"}
PERIOD_2 = {"label": "2016-2021レンジ下落相場", "start": "2016-09-01", "end": "2021-08-31"}


def run_h4(params: dict, df: pd.DataFrame) -> tuple[dict | None, pd.DataFrame]:
    df_signals = h4_index_inverse_swing(df.copy(), params)
    StrategyClass = make_lab_strategy_class(
        {"be_threshold_r": 0.0, "trail_atr_mult": 0.0, "max_hold_days": params["max_hold_days"]}
    )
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
        return None, pd.DataFrame()
    trades = trades.copy()
    trades["コード"] = "^N225"
    trades["会社名"] = "日経平均"
    metrics = compute_pattern_metrics([trades])
    return metrics, trades


def main():
    print("=== H4 グリッド探索 ===")
    df_p1 = fetch_nikkei225(PERIOD_1["start"], PERIOD_1["end"])
    df_p2 = fetch_nikkei225(PERIOD_2["start"], PERIOD_2["end"])

    grid = {
        "sma_period": [20, 25],
        "macd_fast": [8, 12],
        "macd_slow": [21, 26],
        "macd_signal_period": [5, 9],
        "sl_atr_mult": [1.0, 1.5, 2.0],
        "max_hold_days": [3, 5],
        "exit_sma_period": [3, 5, 8],
    }

    results = []
    total = np.prod([len(v) for v in grid.values()])
    print(f"総組み合わせ数: {total}")

    for idx, combo in enumerate(itertools.product(*grid.values()), start=1):
        params = dict(zip(grid.keys(), combo))
        # fast < slow の整合性を強制
        if params["macd_fast"] >= params["macd_slow"]:
            continue

        m1, t1 = run_h4(params, df_p1)
        m2, t2 = run_h4(params, df_p2)
        combined = compute_pattern_metrics([t1, t2]) if (not t1.empty and not t2.empty) else None
        passed, details = evaluate_pass_criteria(m1, m2, combined)

        result = {
            "params": params,
            "p1": {
                "pf": float(m1.get("pf", 0)) if m1 else 0.0,
                "trades": int(m1.get("trades", 0)) if m1 else 0,
            },
            "p2": {
                "pf": float(m2.get("pf", 0)) if m2 else 0.0,
                "trades": int(m2.get("trades", 0)) if m2 else 0,
            },
            "combined": {
                "pf": float(combined.get("pf", 0)) if combined else 0.0,
                "win_rate": float(combined.get("win_rate", 0)) if combined else 0.0,
                "rr": float(combined.get("rr", 0)) if combined else 0.0,
                "trades": int(combined.get("trades", 0)) if combined else 0,
            },
            "passed": passed,
            "details": details,
        }
        results.append(result)

        if idx % 20 == 0 or passed:
            status = "PASS" if passed else "FAIL"
            print(
                f"[{idx}/{total}] {status} | params={params} |"
                f" P1_PF={result['p1']['pf']:.2f} P2_PF={result['p2']['pf']:.2f}"
                f" Comb_PF={result['combined']['pf']:.2f}"
                f" WR={result['combined']['win_rate']:.1%}"
                f" RR={result['combined']['rr']:.2f}"
                f" Trades={result['combined']['trades']}"
            )

    passing = [r for r in results if r["passed"]]
    print(f"\n合格パターン数: {len(passing)} / {len(results)}")

    if passing:
        best = max(passing, key=lambda r: r["combined"]["pf"])
    else:
        best = max(results, key=lambda r: r["combined"]["pf"])

    print("\n=== 最良パターン ===")
    print(json.dumps(best, ensure_ascii=False, indent=2))

    out_path = Path(__file__).resolve().parent / "logs" / "grid_search_h4.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\n結果保存先: {out_path}")


if __name__ == "__main__":
    main()
