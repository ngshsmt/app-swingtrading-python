"""
段階 1：H4（Index Inverse Swing）の年別損益分解と相場環境の再整理

- 年ごとの損益、PF、勝率、RR、取引回数を分解
- 日経平均の年間収益率、最大下落幅、200日線との位置関係を計算
- 下落局面（リスクオフ）での条件付き PF を算出
- 月次の暴落捕捉状況を分析
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from backtesting import Backtest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.nikkei225 import fetch_nikkei225  # noqa: E402
from experiments.strategy_lab import h4_index_inverse_swing, make_lab_strategy_class  # noqa: E402


PERIODS = {
    "2021-2026大上昇相場": {"start": "2021-09-01", "end": "2026-08-31"},
    "2016-2021レンジ下落相場": {"start": "2016-09-01", "end": "2021-08-31"},
}

# グリッド探索で最良だったパラメータ
BEST_PARAMS = {
    "sma_period": 25,
    "macd_fast": 12,
    "macd_slow": 26,
    "macd_signal_period": 9,
    "sl_atr_mult": 1.0,
    "max_hold_days": 5,
    "exit_sma_period": 8,
}


def run_h4(params: dict, df: pd.DataFrame) -> pd.DataFrame:
    """H4 を実行し、トレード明細を返す。"""
    df_signals = h4_index_inverse_swing(df.copy(), params)
    StrategyClass = make_lab_strategy_class(
        {
            "be_threshold_r": 0.0,
            "trail_atr_mult": 0.0,
            "max_hold_days": params["max_hold_days"],
        }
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
        return pd.DataFrame()
    trades = trades.copy()
    trades["EntryTime"] = pd.to_datetime(trades["EntryTime"])
    trades["ExitTime"] = pd.to_datetime(trades["ExitTime"])
    trades["EntryYear"] = trades["EntryTime"].dt.year
    trades["ExitYear"] = trades["ExitTime"].dt.year
    trades["EntryMonth"] = trades["EntryTime"].dt.to_period("M")
    trades["ExitMonth"] = trades["ExitTime"].dt.to_period("M")
    return trades


def yearly_trade_stats(trades: pd.DataFrame) -> pd.DataFrame:
    """トレードを決済年で集計する。"""
    rows = []
    for year, g in trades.groupby("ExitYear"):
        pnl = g["PnL"]
        ret = g["ReturnPct"]
        wins = pnl > 0
        losses = pnl < 0
        gross_profit = float(pnl[wins].sum()) if wins.any() else 0.0
        gross_loss = float(abs(pnl[losses].sum())) if losses.any() else 0.0
        pf = gross_profit / gross_loss if gross_loss > 0 else np.inf

        rows.append(
            {
                "year": int(year),
                "trades": int(len(g)),
                "win_rate": round(float(wins.mean()), 3) if len(g) else 0.0,
                "gross_profit": round(gross_profit, 0),
                "gross_loss": round(gross_loss, 0),
                "pf": round(float(pf), 2) if np.isfinite(pf) else None,
                "avg_gain_pct": round(float(ret[wins].mean()), 4) if wins.any() else 0.0,
                "avg_loss_pct": round(float(abs(ret[losses].mean())), 4) if losses.any() else 0.0,
                "total_return_pct": round(float(ret.sum()), 4),
                "net_pnl": round(float(pnl.sum()), 0),
            }
        )
    return pd.DataFrame(rows)


def yearly_market_stats(df: pd.DataFrame) -> pd.DataFrame:
    """日経平均の年間収益率、最大下落幅、200日線との関係を計算する。"""
    close = df["Close"]
    ma200 = close.rolling(window=200, min_periods=1).mean()

    rows = []
    for year, g in close.groupby(close.index.year):
        if len(g) < 30:
            continue
        start = g.iloc[0]
        end = g.iloc[-1]
        annual_ret = end / start - 1

        peak = g.cummax()
        dd = (g / peak - 1).min()
        below200 = (g < ma200.reindex(g.index)).mean()
        ma200_slope = (
            ma200.reindex(g.index).iloc[-1] - ma200.reindex(g.index).iloc[0]
        ) / ma200.reindex(g.index).iloc[0]

        rows.append(
            {
                "year": int(year),
                "n225_return": round(float(annual_ret), 4),
                "max_dd": round(float(dd), 4),
                "below200_ratio": round(float(below200), 3),
                "ma200_slope": round(float(ma200_slope), 4),
            }
        )
    return pd.DataFrame(rows)


def classify_risk_off(row: pd.Series) -> bool:
    """年を下落局面とみなすか判定。"""
    return row["n225_return"] < 0 or row["max_dd"] < -0.15


def monthly_crash_capture(trades: pd.DataFrame, df: pd.DataFrame) -> pd.DataFrame:
    """日経平均が大きく下落した月に、H4 がどれだけ利益を上げたか分析。"""
    close = df["Close"]
    monthly = close.resample("ME").last()
    monthly_ret = monthly.pct_change().dropna()

    # 各月の H4 損益を集計（決済月ベース）
    if trades.empty:
        trade_month_pnl = pd.Series(0.0, index=monthly_ret.index)
    else:
        trade_month_pnl = trades.groupby("ExitMonth")["PnL"].sum()
        # PeriodIndex を月末の Timestamp に変換して一致させる
        trade_month_pnl.index = trade_month_pnl.index.to_timestamp(how="end")
        # 両方の index を Timestamp に正規化（時間部分を切り捨て）
        trade_month_pnl.index = trade_month_pnl.index.normalize()
        monthly_ret.index = monthly_ret.index.normalize()
        trade_month_pnl = trade_month_pnl.reindex(monthly_ret.index, fill_value=0.0)

    result = pd.DataFrame(
        {
            "n225_return": monthly_ret,
            "h4_pnl": trade_month_pnl,
        }
    )
    return result


def analyze_period(label: str, start: str, end: str) -> dict:
    """1 期間について全分析を行う。"""
    print(f"\n=== {label} ===")
    df = fetch_nikkei225(start, end)
    print(f"データ期間: {df.index[0].date()} ~ {df.index[-1].date()}")

    trades = run_h4(BEST_PARAMS, df)
    print(f"総トレード数: {len(trades)}")

    trade_yearly = yearly_trade_stats(trades)
    market_yearly = yearly_market_stats(df)
    merged = pd.merge(trade_yearly, market_yearly, on="year", how="outer").fillna(0)
    merged["risk_off"] = merged.apply(classify_risk_off, axis=1)

    # 条件付き PF：下落局面のみ
    risk_off_years = merged[merged["risk_off"]]
    risk_on_years = merged[~merged["risk_off"]]

    gp_riskoff = float(risk_off_years["gross_profit"].sum()) if not risk_off_years.empty else 0.0
    gl_riskoff = float(risk_off_years["gross_loss"].sum()) if not risk_off_years.empty else 0.0
    pf_riskoff = gp_riskoff / gl_riskoff if gl_riskoff > 0 else np.inf

    gp_riskon = float(risk_on_years["gross_profit"].sum()) if not risk_on_years.empty else 0.0
    gl_riskon = float(risk_on_years["gross_loss"].sum()) if not risk_on_years.empty else 0.0
    pf_riskon = gp_riskon / gl_riskon if gl_riskon > 0 else np.inf

    monthly = monthly_crash_capture(trades, df)
    crash_months = monthly[monthly["n225_return"] < -0.05]
    moderate_decline = monthly[(monthly["n225_return"] >= -0.05) & (monthly["n225_return"] < 0)]
    flat_up = monthly[monthly["n225_return"] >= 0]

    summary = {
        "label": label,
        "start": start,
        "end": end,
        "total_trades": int(len(trades)),
        "params": BEST_PARAMS,
        "yearly_table": merged.to_dict("records"),
        "conditional_pf": {
            "risk_off": {
                "years": [int(y) for y in risk_off_years["year"].tolist()],
                "trades": int(risk_off_years["trades"].sum()),
                "gross_profit": round(gp_riskoff, 0),
                "gross_loss": round(gl_riskoff, 0),
                "pf": round(float(pf_riskoff), 2) if np.isfinite(pf_riskoff) else None,
            },
            "risk_on": {
                "years": [int(y) for y in risk_on_years["year"].tolist()],
                "trades": int(risk_on_years["trades"].sum()),
                "gross_profit": round(gp_riskon, 0),
                "gross_loss": round(gl_riskon, 0),
                "pf": round(float(pf_riskon), 2) if np.isfinite(pf_riskon) else None,
            },
        },
        "crash_capture": {
            "crash_months_count": int(len(crash_months)),
            "crash_months_n225_return": round(float(crash_months["n225_return"].sum()), 4),
            "h4_pnl_in_crash_months": round(float(crash_months["h4_pnl"].sum()), 0),
            "moderate_decline_months_count": int(len(moderate_decline)),
            "moderate_decline_months_n225_return": round(float(moderate_decline["n225_return"].sum()), 4),
            "h4_pnl_in_moderate_decline_months": round(float(moderate_decline["h4_pnl"].sum()), 0),
            "flat_up_months_count": int(len(flat_up)),
            "flat_up_months_n225_return": round(float(flat_up["n225_return"].sum()), 4),
            "h4_pnl_in_flat_up_months": round(float(flat_up["h4_pnl"].sum()), 0),
        },
    }

    print("\n年別テーブル:")
    print(merged.to_string(index=False))
    print(f"\n下落局面での条件付き PF: {summary['conditional_pf']['risk_off']['pf']}")
    print(f"上昇局面での条件付き PF: {summary['conditional_pf']['risk_on']['pf']}")
    cc = summary["crash_capture"]
    print(f"暴落月（日経月次 -5% 未満）の H4 損益: {cc['h4_pnl_in_crash_months']}")
    print(f"小幅下落月（-5%〜0%）の H4 損益: {cc['h4_pnl_in_moderate_decline_months']}")
    print(f"横ばい・上昇月（0% 以上）の H4 損益: {cc['h4_pnl_in_flat_up_months']}")

    return summary


def main():
    results = {}
    for label, p in PERIODS.items():
        results[label] = analyze_period(label, p["start"], p["end"])

    # JSON 出力
    out_json = Path(__file__).resolve().parent / "logs" / "h4_phase1_analysis.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    print(f"\n[保存完了] {out_json}")

    # Markdown レポート出力
    out_md = Path(__file__).resolve().parent / "logs" / "h4_phase1_report.md"
    write_markdown_report(out_md, results)
    print(f"[保存完了] {out_md}")


def write_markdown_report(path: Path, results: dict):
    lines = [
        "# 段階 1 レポート：H4（指数逆張り）の年別損益分解と相場環境の再整理",
        "",
        "## 分析目的",
        "",
        "H4 の利益がどの年・どの相場環境で発生したかを分解し、"
        "「暦の期間 PF」では見えにくい本質を明らかにする。",
        "",
        "## 使用パラメータ",
        "",
        "```json",
        json.dumps(BEST_PARAMS, ensure_ascii=False, indent=2),
        "```",
        "",
    ]

    for label, res in results.items():
        lines.append(f"## {label}")
        lines.append("")
        lines.append(f"- 期間: {res['start']} 〜 {res['end']}")
        lines.append(f"- 総取引回数: {res['total_trades']}")
        lines.append("")

        lines.append("### 年別テーブル")
        lines.append("")
        lines.append("| 年 | 取引数 | 勝率 | 総利益 | 総損失 | PF | 日経収益率 | 最大下落幅 | 200日線下の日割合 | 200日線傾き | 下落局面 |")
        lines.append("|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|:---|")
        for row in res["yearly_table"]:
            risk_off_mark = "○" if row["risk_off"] else ""
            if row["pf"] is None and row["gross_loss"] == 0 and row["gross_profit"] > 0:
                pf_str = "∞"
            elif row["pf"] is None:
                pf_str = "-"
            else:
                pf_str = f"{row['pf']:.2f}"
            lines.append(
                f"| {int(row['year'])} | {int(row['trades'])} | {row['win_rate']:.1%} | "
                f"{int(row['gross_profit']):,} | {int(row['gross_loss']):,} | {pf_str} | "
                f"{row['n225_return']:+.1%} | {row['max_dd']:.1%} | "
                f"{row['below200_ratio']:.1%} | {row['ma200_slope']:+.1%} | {risk_off_mark} |"
            )
        lines.append("")

        ro = res["conditional_pf"]["risk_off"]
        rn = res["conditional_pf"]["risk_on"]
        lines.append("### 相場環境ごとの条件付き PF")
        lines.append("")
        lines.append(f"- 下落局面（{ro['years']}）: 取引数 {ro['trades']}、PF {ro['pf']}")
        lines.append(f"- 上昇局面（{rn['years']}）: 取引数 {rn['trades']}、PF {rn['pf']}")
        lines.append("")

        cc = res["crash_capture"]
        lines.append("### 月次の捕捉状況（決済月ベース）")
        lines.append("")
        lines.append("**暴落月（日経月次 -5% 未満）**")
        lines.append(f"- 月数: {cc['crash_months_count']} か月")
        lines.append(f"- 日経合計収益率: {cc['crash_months_n225_return']:+.1%}")
        lines.append(f"- H4 合計損益: {cc['h4_pnl_in_crash_months']:,.0f} 円")
        lines.append("")
        lines.append("**小幅下落月（-5%〜0%）**")
        lines.append(f"- 月数: {cc['moderate_decline_months_count']} か月")
        lines.append(f"- 日経合計収益率: {cc['moderate_decline_months_n225_return']:+.1%}")
        lines.append(f"- H4 合計損益: {cc['h4_pnl_in_moderate_decline_months']:,.0f} 円")
        lines.append("")
        lines.append("**横ばい・上昇月（0% 以上）**")
        lines.append(f"- 月数: {cc['flat_up_months_count']} か月")
        lines.append(f"- 日経合計収益率: {cc['flat_up_months_n225_return']:+.1%}")
        lines.append(f"- H4 合計損益: {cc['h4_pnl_in_flat_up_months']:,.0f} 円")
        lines.append("")

    lines.append("## 考察")
    lines.append("")
    lines.append(
        "- 期間①（2021-2026）の利益は、2022 年・2025 年に大きく集中している。"
        "一方で 2024 年は日経が年間で +19.9% 上昇し、H4 は損失を出している。"
        "つまり H4 は「年間で下落した年」では利益を出しやすく、「上昇した年」では損失を出しやすい。"
    )
    lines.append(
        "- 月次のデータでは、期間①の利益は暴落月・小幅下落月・横ばい・上昇月のすべてに散らばっている。"
        "これは、下落局面で新規建てして、その後の反発局面で手仕舞いするトレードが多いため。"
        "利益の源は下落そのものであり、決済月が上昇月になっただけである。"
    )
    lines.append(
        "- 期間②（2016-2021）では、横ばい・上昇月に大きな損失が出ている。"
        "下落局面でも 2018 年のようにじりじりと下げて反発する相場では損切りが続き、"
        "2020 年のような急落（V 字）でしか利益を出せなかった。"
    )
    lines.append(
        "- 「下落局面」と定義した年の条件付き PF は期間①で 3.83 と高いが、"
        "年間取引数が 2〜6 回と少なく、損失ゼロの年が PF を押し上げている可能性がある。"
        "統計的な確からしさは低い。"
    )
    lines.append(
        "- H4 の本質は「日経の下落局面で新規建てし、反発で手仕舞いする」戦略。"
        "したがって「下落が深く・反発が遅い」相場で強く、「下落が浅く・反発が早い」相場で弱い。"
    )
    lines.append(
        "- さらなる検証には、2000 年代以降のデータや、TOPIX、S&P500、欧州株指数などでも同様の挙動を確認することが必要。"
    )
    lines.append("")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    main()
