#!/usr/bin/env python3
"""
outputs/*_all_trades.csv の保有日数（バーの本数）分布を集計し、
mini先物/CFD/1356 ETF のトレード単位コストを比較する。
"""

from pathlib import Path
import json
import pandas as pd
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "experiments" / "experiments_20261201"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# ------------------------------------------------------------------
# 1. 保有日数分布の集計
# ------------------------------------------------------------------
csv_files = sorted((ROOT / "outputs").glob("*_all_trades.csv"))

dist_rows = []
all_short_bars = []
for f in csv_files:
    try:
        df = pd.read_csv(f, encoding="utf-8-sig")
    except Exception as e:
        print(f"skip {f.name}: {e}")
        continue
    if "バーの本数" not in df.columns:
        continue
    bars = pd.to_numeric(df["バーの本数"], errors="coerce").dropna().astype(int)
    if len(bars) == 0:
        continue

    name = f.stem
    is_short = "short_only" in name
    if is_short:
        all_short_bars.extend(bars.tolist())

    dist_rows.append({
        "file": name,
        "n": len(bars),
        "mean": round(bars.mean(), 2),
        "median": int(bars.median()),
        "std": round(bars.std(), 2),
        "min": int(bars.min()),
        "max": int(bars.max()),
        "p25": int(bars.quantile(0.25)),
        "p75": int(bars.quantile(0.75)),
        "p90": int(bars.quantile(0.90)),
        "p95": int(bars.quantile(0.95)),
        "=1d": int((bars == 1).sum()),
        "2-3d": int(((bars >= 2) & (bars <= 3)).sum()),
        "4-5d": int(((bars >= 4) & (bars <= 5)).sum()),
        "6-10d": int(((bars >= 6) & (bars <= 10)).sum()),
        "11-20d": int(((bars >= 11) & (bars <= 20)).sum()),
        ">20d": int((bars > 20).sum()),
        "is_short": is_short,
    })

df_dist = pd.DataFrame(dist_rows)
if all_short_bars:
    bars_all = pd.Series(all_short_bars)
    df_dist = pd.concat([
        df_dist,
        pd.DataFrame([{
            "file": "short_only_combined",
            "n": len(bars_all),
            "mean": round(bars_all.mean(), 2),
            "median": int(bars_all.median()),
            "std": round(bars_all.std(), 2),
            "min": int(bars_all.min()),
            "max": int(bars_all.max()),
            "p25": int(bars_all.quantile(0.25)),
            "p75": int(bars_all.quantile(0.75)),
            "p90": int(bars_all.quantile(0.90)),
            "p95": int(bars_all.quantile(0.95)),
            "=1d": int((bars_all == 1).sum()),
            "2-3d": int(((bars_all >= 2) & (bars_all <= 3)).sum()),
            "4-5d": int(((bars_all >= 4) & (bars_all <= 5)).sum()),
            "6-10d": int(((bars_all >= 6) & (bars_all <= 10)).sum()),
            "11-20d": int(((bars_all >= 11) & (bars_all <= 20)).sum()),
            ">20d": int((bars_all > 20).sum()),
            "is_short": True,
        }])
    ], ignore_index=True)

# ------------------------------------------------------------------
# 2. コスト比較表
# ------------------------------------------------------------------
INDEX_REF = 40_000

def fmt_pct(x: float) -> str:
    return f"{x*100:.3f}%"

instruments = {
    "日経225mini先物": {
        "multiplier": 100,
        "commission_side_yen": 38.5,
        "tick_pts": 5,
        "daily_carry_pct": 0.0,
        "note": "手数料38.5円/枚・片道、1tick=5pt=500円",
    },
    "日経225マイクロ先物（参考）": {
        "multiplier": 10,
        "commission_side_yen": 11.0,
        "tick_pts": 5,
        "daily_carry_pct": 0.0,
        "note": "strategy_no8採用想定。手数料11円/枚・片道、1tick=5pt=50円",
    },
    "楽天CFD日経225（想定）": {
        "multiplier": 100,
        "commission_side_yen": 0.0,
        "tick_pts": 5,  # スプレッド5pt（楽観的）
        "daily_carry_pct": 0.0001,  # 0.01%/日
        "note": "スプレッド5pt・日次ファイナンス0.01%（仮定）",
    },
    "1356 日経225インバースETF（想定）": {
        "multiplier": None,  # 直接株価ベースで換算
        "commission_side_yen": 0.0,
        "spread_pct_side": 0.001667,  # 株価600円・1円スプレッド
        "daily_carry_pct": 0.0055 / 365,  # 経費率0.55%/年
        "note": "現物買い。株価600円・1円スプレッド、経費率0.55%/年（仮定）",
    },
}

def cost_for_hold(name: str, cfg: dict, hold_days: int) -> dict:
    multiplier = cfg.get("multiplier", 100)
    notional = INDEX_REF * multiplier if multiplier else INDEX_REF * 100
    if "spread_pct_side" in cfg:
        spread_side_pct = cfg["spread_pct_side"]
        spread_rt_pct = spread_side_pct * 2
    else:
        tick_value = cfg["tick_pts"] * multiplier
        spread_side_pct = tick_value / notional
        spread_rt_pct = spread_side_pct * 2
    commission_rt_pct = (cfg["commission_side_yen"] * 2) / notional if multiplier else 0.0
    daily_pct = cfg["daily_carry_pct"]
    carry_rt_pct = daily_pct * hold_days
    total_rt_pct = spread_rt_pct + commission_rt_pct + carry_rt_pct
    return {
        "instrument": name,
        "hold_days": hold_days,
        "round_trip_pct": total_rt_pct,
        "spread_rt_pct": spread_rt_pct,
        "commission_rt_pct": commission_rt_pct,
        "carry_rt_pct": carry_rt_pct,
    }

# 代表保有日数で比較
rep_holds = [1, 3, 5, 10, 20]
cost_rows = []
for name, cfg in instruments.items():
    for h in rep_holds:
        cost_rows.append(cost_for_hold(name, cfg, h))

df_cost_rep = pd.DataFrame(cost_rows)

# 実際の平均保有日数で各ストラテジの平均コストを見積もる
avg_cost_rows = []
for _, row in df_dist.iterrows():
    hold = row["mean"]
    for name, cfg in instruments.items():
        c = cost_for_hold(name, cfg, hold)
        avg_cost_rows.append({
            "strategy": row["file"],
            "instrument": name,
            "avg_hold_days": round(hold, 2),
            "round_trip_pct": c["round_trip_pct"],
        })

df_avg_cost = pd.DataFrame(avg_cost_rows)

# ------------------------------------------------------------------
# 3. Markdown 出力
# ------------------------------------------------------------------
md_path = OUT_DIR / "holding_days_cost_analysis.md"
json_path = OUT_DIR / "holding_days_cost_analysis.json"

lines = []
lines.append("# strategy_no8 前提：保有日数分布とコスト比較\n")
lines.append("## 1. 保有日数分布（outputs/*_all_trades.csv）\n")
lines.append(
    "| file | n | mean | median | std | min | max | p25 | p75 | p90 | p95 | =1d | 2-3d | 4-5d | 6-10d | 11-20d | >20d |\n"
)
lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n")
for _, r in df_dist.iterrows():
    lines.append(
        f"| {r['file']} | {r['n']} | {r['mean']} | {r['median']} | {r['std']} | {r['min']} | {r['max']} | "
        f"{r['p25']} | {r['p75']} | {r['p90']} | {r['p95']} | {r['=1d']} | {r['2-3d']} | {r['4-5d']} | "
        f"{r['6-10d']} | {r['11-20d']} | {r['>20d']} |\n"
    )

lines.append("\n## 2. 商品別コスト前提\n")
lines.append("| 商品 | 前提 |\n|---|---|\n")
for name, cfg in instruments.items():
    lines.append(f"| {name} | {cfg['note']} |\n")

lines.append("\n## 3. 代表保有日数別 往復コスト（指数40,000時）\n")
lines.append("| 商品 | 1日 | 3日 | 5日 | 10日 | 20日 |\n")
lines.append("|---|---|---|---|---|---|\n")
for name in instruments.keys():
    vals = df_cost_rep[df_cost_rep["instrument"] == name].sort_values("hold_days")["round_trip_pct"].tolist()
    lines.append(f"| {name} | {fmt_pct(vals[0])} | {fmt_pct(vals[1])} | {fmt_pct(vals[2])} | {fmt_pct(vals[3])} | {fmt_pct(vals[4])} |\n")

lines.append("\n## 4. 各ストラテジの平均保有日数に対する推定往復コスト\n")
# pivot
pivot = df_avg_cost.pivot(index="strategy", columns="instrument", values="round_trip_pct")
cols = list(instruments.keys())
lines.append("| strategy | avg hold | " + " | ".join(cols) + " |\n")
lines.append("|---|---|" + "|".join(["---:" for _ in cols]) + "|\n")
for idx, row in pivot.iterrows():
    avg_hold = df_dist[df_dist["file"] == idx]["mean"].values[0]
    vals = [fmt_pct(row[c]) for c in cols]
    lines.append(f"| {idx} | {avg_hold} | " + " | ".join(vals) + " |\n")

lines.append("\n## 5. 考察\n")
lines.append("- 先物（mini/micro）の往復コストは約0.03%と極めて小さく、ETFの0.3%台と比べ1桁安い。\n")
lines.append("- CFDは日次ファイナンス（0.01%/日）がかかるため、保有日数が伸びると先物より割高になる。\n")
lines.append("- 過去ショート戦略の平均保有日数は数営業日〜10営業日が中心。\n")
lines.append("- microはminiより%コストが僅かに高いが、必要証拠金・取引単位が小さく、小口ヘッジに最適。\n")
lines.append("- これらは指数40,000・仮定スプレッド/経費率に基づく概算。実際の約定環境で再確認すること。\n")

md_path.write_text("".join(lines), encoding="utf-8")
print(f"wrote {md_path}")

# JSON 出力
json_path.write_text(
    json.dumps(
        {
            "holding_distribution": df_dist.to_dict(orient="records"),
            "cost_by_representative_hold_days": df_cost_rep.to_dict(orient="records"),
            "avg_cost_by_strategy": df_avg_cost.to_dict(orient="records"),
            "instrument_assumptions": instruments,
        },
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)
print(f"wrote {json_path}")
