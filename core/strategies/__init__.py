# 今後 strategy_no2.py を増やした際は、①`from core.strategies import`以降に追加分を、②STRATEGIES 辞書に1行足す

import inspect

import pandas as pd
from core.strategies import strategy_no1, strategy_no2, strategy_no3, strategy_no4, strategy_no5, strategy_no6
from core.strategies.generate_signals import generate_signals

STRATEGIES = {
    "strategy_no1": strategy_no1.evaluate_conditions,
    "strategy_no2": strategy_no2.evaluate_conditions,
    "strategy_no3": strategy_no3.evaluate_conditions,
    "strategy_no4": strategy_no4.evaluate_conditions,
    "strategy_no5": strategy_no5.evaluate_conditions,
    "strategy_no6": strategy_no6.evaluate_conditions,
}


def run_strategy(
    df: pd.DataFrame,
    strategy_name: str = "strategy_no1",
    mode: str = "both",
    **kwargs,
) -> pd.DataFrame:
    if strategy_name not in STRATEGIES:
        raise ValueError(f"Unknown strategy: {strategy_name}. Available: {list(STRATEGIES.keys())}")

    evaluate_fn = STRATEGIES[strategy_name]
    sig = inspect.signature(evaluate_fn)
    accepted_params = set(sig.parameters.keys())

    # 評価関数が受け入れないパラメータを除外（後方互換のため）
    filtered_kwargs = {k: v for k, v in kwargs.items() if k in accepted_params}

    return generate_signals(df, evaluate_fn, mode=mode, **filtered_kwargs)
