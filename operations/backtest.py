# backtest.py_v5

import argparse
import concurrent.futures
import datetime
import inspect
import itertools
import json
import os
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from backtesting import Backtest, Strategy
from dotenv import load_dotenv

load_dotenv()
SAVE_PATH = os.environ.get("SAVE_PATH")

# リポジトリのルート階層をパスに追加（operations/ 配下から core/ を import するため）
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.strategies import STRATEGIES, run_strategy
from core.loader import load_watchlist_with_names
from core.nikkei225 import fetch_nikkei225

warnings.filterwarnings('ignore', category=UserWarning)


# =========================================================
# 1. Backtesting.py 用 Strategy クラス
# =========================================================
class CustomSignalStrategy(Strategy):
    strategy_name = "strategy_no1"
    mode = "short_only" # 空売り単独検証用 ("short_only", "long_only", "both")
    plan_flags: dict[str, bool] = {}

    def init(self):
        # 共通ストラテジーモジュールで指標計算＆シグナル判定を実行
        df_with_signals = run_strategy(
            self.data.df,
            strategy_name=self.strategy_name,
            mode=self.mode,
            plan_flags=self.plan_flags,
        )

        # Backtesting.py の self.I() 用に数値コードへ変換
        #  1: Long (買いエントリー)
        # -1: Exit L (買い手仕舞い)
        #  2: Short (空売りエントリー)
        # -2: Exit S (空売り手仕舞い)
        sig_code = np.zeros(len(df_with_signals), dtype=int)
        sig_code[df_with_signals['longExitSignal']] = -1
        sig_code[df_with_signals['shortExitSignal']] = -2
        sig_code[df_with_signals['longEntrySignal']] = 1
        sig_code[df_with_signals['shortEntrySignal']] = 2

        # ドテン発生日（同日に手仕舞いと逆方向エントリーが両方 True になる日）の識別
        is_doten_short = df_with_signals['longExitSignal'] & df_with_signals['shortEntrySignal']
        is_doten_long = df_with_signals['shortExitSignal'] & df_with_signals['longEntrySignal']
        sig_code[is_doten_short] = -3  # 買い決済 -> ドテン空売り
        sig_code[is_doten_long] = 3    # 空売り決済 -> ドテン買い

        self.signal = self.I(lambda: sig_code, name='Signal')

        # トレイリングストップ用データの登録（ストラテジ側に定義がある場合のみ有効化）
        n = len(df_with_signals)
        long_sl = df_with_signals['longSL'].to_numpy(dtype=float) if 'longSL' in df_with_signals.columns else np.full(n, np.nan)
        long_r = df_with_signals['longRisk1R'].to_numpy(dtype=float) if 'longRisk1R' in df_with_signals.columns else np.full(n, np.nan)
        short_sl = df_with_signals['shortSL'].to_numpy(dtype=float) if 'shortSL' in df_with_signals.columns else np.full(n, np.nan)
        short_r = df_with_signals['shortRisk1R'].to_numpy(dtype=float) if 'shortRisk1R' in df_with_signals.columns else np.full(n, np.nan)

        self.long_sl_arr = self.I(lambda: long_sl, name='longSL')
        self.long_r_arr = self.I(lambda: long_r, name='longRisk1R')
        self.short_sl_arr = self.I(lambda: short_sl, name='shortSL')
        self.short_r_arr = self.I(lambda: short_r, name='shortRisk1R')

        # トレイリング状態管理変数
        self._active_1r = np.nan
        self._trail_phase = 0  # 0:初期SL, 1:1R到達(建値), 2:2R到達(+1Rロック)

    def _reset_trailing_state(self, risk_1r: float):
        if pd.notnull(risk_1r) and risk_1r > 0:
            self._active_1r = float(risk_1r)
        else:
            self._active_1r = np.nan
        self._trail_phase = 0

    def _update_trailing_stop_for_next_bar(self):
        """
        当日の引け後判定：保有ポジションが1R・2Rに到達していれば、翌営業日から有効になるSLを更新する。
        """
        if not self.position or not self.trades or np.isnan(self._active_1r):
            return

        trade = self.trades[-1]
        entry_price = trade.entry_price
        r_unit = self._active_1r

        if self.position.is_long:
            max_gain = self.data.High[-1] - entry_price
            if max_gain >= 2.0 * r_unit and self._trail_phase < 2:
                self._trail_phase = 2
                trade.sl = entry_price + r_unit
            elif max_gain >= 1.0 * r_unit and self._trail_phase < 1:
                self._trail_phase = 1
                trade.sl = entry_price

        elif self.position.is_short:
            max_gain = entry_price - self.data.Low[-1]
            if max_gain >= 2.0 * r_unit and self._trail_phase < 2:
                self._trail_phase = 2
                trade.sl = entry_price - r_unit
            elif max_gain >= 1.0 * r_unit and self._trail_phase < 1:
                self._trail_phase = 1
                trade.sl = entry_price

    def next(self):
        # 1. 既存ポジションの引け後トレイリングSL更新（翌バーから有効）
        self._update_trailing_stop_for_next_bar()

        sig = self.signal[-1]

        if sig == 1 and not self.position:
            sl_val = self.long_sl_arr[-1]
            self.buy(sl=float(sl_val) if pd.notnull(sl_val) else None)
            self._reset_trailing_state(self.long_r_arr[-1])

        elif sig == -1 and self.position.is_long:
            self.position.close()
            self._reset_trailing_state(np.nan)

        elif sig == 2 and not self.position:
            sl_val = self.short_sl_arr[-1]
            self.sell(sl=float(sl_val) if pd.notnull(sl_val) else None)
            self._reset_trailing_state(self.short_r_arr[-1])

        elif sig == -2 and self.position.is_short:
            self.position.close()
            self._reset_trailing_state(np.nan)

        elif sig == -3:
            if self.position:
                self.position.close()
            sl_val = self.short_sl_arr[-1]
            self.sell(sl=float(sl_val) if pd.notnull(sl_val) else None)
            self._reset_trailing_state(self.short_r_arr[-1])

        elif sig == 3:
            if self.position:
                self.position.close()
            sl_val = self.long_sl_arr[-1]
            self.buy(sl=float(sl_val) if pd.notnull(sl_val) else None)
            self._reset_trailing_state(self.long_r_arr[-1])


# =========================================================
# 2. 1銘柄ごとのデータ取得 ＆ バックテストワーカー関数
# =========================================================
def process_single_ticker(item):
    """
    yfinance経由で株価データを取得し、バックテストを実行
    item: tuple (code, company_name, period, start_date, end_date, strategy_name, mode, n225_df, plan_flags)
    """
    if len(item) >= 9:
        code, company_name, period, start_date, end_date, strategy_name, mode, n225_df, plan_flags = item
    elif len(item) == 8:
        code, company_name, period, start_date, end_date, strategy_name, mode, n225_df = item
        plan_flags = {}
    else:
        code, company_name, period, start_date, end_date, strategy_name, mode = item
        n225_df = None
        plan_flags = {}

    plan_flags = plan_flags if plan_flags is not None else {}

    # 日本株対応用ティッカーシンボル (例: 1662 -> 1662.T)
    ticker_symbol = f"{code}.T" if not str(code).endswith('.T') else str(code)

    try:
        # yfinance で株価取得
        ticker = yf.Ticker(ticker_symbol)
        if start_date and end_date:
            df = ticker.history(start=start_date, end=end_date, auto_adjust=True)
        else:
            df = ticker.history(period=period, auto_adjust=True)

        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)

        # データ取得失敗または件数不足のチェック
        if df.empty or len(df) < 60:
            return None

        # --- バックテストに必要なカラムの存在チェック・成形 ---
        required_cols = ['Open', 'High', 'Low', 'Close']
        if not all(col in df.columns for col in required_cols):
            return None

        # Volume列がない場合は0で埋める
        if 'Volume' not in df.columns:
            df['Volume'] = 0

        df = df[['Open', 'High', 'Low', 'Close', 'Volume']].dropna()

        # タイムゾーンを除去して日経平均データ等と結合可能にする
        if hasattr(df.index, 'tz') and df.index.tz is not None:
            df.index = df.index.tz_localize(None)

        # 日経平均データが存在する場合は終値を結合
        if n225_df is not None and not n225_df.empty and 'Close' in n225_df.columns:
            df['N225_Close'] = n225_df['Close'].reindex(df.index).ffill()

        # データが削られた結果、件数が減った場合の再チェック
        if len(df) < 60:
            return None

        # バックテスト実行（元本は"cash"。デフォルトは100万円）
        CustomSignalStrategy.strategy_name = strategy_name
        CustomSignalStrategy.mode = mode
        CustomSignalStrategy.plan_flags = plan_flags
        bt = Backtest(df, CustomSignalStrategy, cash=1_000_000, commission=0, finalize_trades=True)
        stats = bt.run()
        trades = stats['_trades'].copy()

        start_str = stats['Start'].strftime('%Y-%m-%d') if pd.notnull(stats['Start']) else None
        end_str = stats['End'].strftime('%Y-%m-%d') if pd.notnull(stats['End']) else None
        num_trades = int(stats['# Trades'])

        # トレード未発生時
        if num_trades == 0:
            summary_res = {
                'コード': code,
                '会社名': company_name,
                'テスト対象開始日': start_str,
                'テスト対象終了日': end_str,
                'トレード回数': 0,
                '勝率': 0.0,
                '平均利益': 0.0,
                '平均損失': 0.0,
                'リスクリワード': np.nan,
                'プロフィットファクター': np.nan,
                '最大ドローダウン': 0.0,
                '最大連敗数': 0,
                '平均含み益保有日数': 0.0,
                '平均含み損保有日数': 0.0,
                '1R到達率': 0.0,
                '2R到達率': 0.0
            }
            return summary_res, pd.DataFrame()

        # -------------------------------------------------------------
        # 機能①・②：含み益日数・含み損日数 ＆ 最大到達Rの計算
        # -------------------------------------------------------------
        df_sig = run_strategy(df, strategy_name=strategy_name, mode=mode, plan_flags=plan_flags)
        has_long_r = 'longRisk1R' in df_sig.columns
        has_short_r = 'shortRisk1R' in df_sig.columns

        unrealized_profit_days = []
        unrealized_loss_days = []
        max_reached_r_list = []

        for _, trade in trades.iterrows():
            entry_time = trade['EntryTime']
            exit_time = trade['ExitTime']
            entry_price = trade['EntryPrice']
            is_long = trade['Size'] > 0
            entry_bar = int(trade['EntryBar'])

            # エントリーから手仕舞いまでの日次株価データを抽出
            trade_df = df.loc[entry_time:exit_time]

            if is_long:
                profit_mask = trade_df['Close'] > entry_price
                loss_mask = trade_df['Close'] < entry_price
            else:
                profit_mask = trade_df['Close'] < entry_price
                loss_mask = trade_df['Close'] > entry_price

            unrealized_profit_days.append(int(profit_mask.sum()))
            unrealized_loss_days.append(int(loss_mask.sum()))

            # 最大到達R（パターンB: 0, 1, 2, 3...）の算出
            # Backtesting.py はシグナル発生バーの翌バー始値で約定するため、シグナル発生バー(entry_bar - 1)の1R幅を参照
            sig_idx = max(0, entry_bar - 1)
            r_unit = np.nan
            if is_long and has_long_r:
                r_unit = df_sig['longRisk1R'].iloc[sig_idx]
            elif (not is_long) and has_short_r:
                r_unit = df_sig['shortRisk1R'].iloc[sig_idx]

            if pd.notnull(r_unit) and r_unit > 0 and not trade_df.empty:
                if is_long:
                    max_favorable_move = float(trade_df['High'].max()) - entry_price
                else:
                    max_favorable_move = entry_price - float(trade_df['Low'].min())
                reached_r = max(0, int(np.floor(max_favorable_move / float(r_unit))))
            else:
                reached_r = 0

            max_reached_r_list.append(reached_r)

        # -------------------------------------------------------------
        # 全トレード詳細データの整形と追加カラムの作成
        # -------------------------------------------------------------
        # 1. バーの本数の計算 (ExitBar - EntryBar)
        trades['バーの本数'] = trades['ExitBar'] - trades['EntryBar']

        # 2. 日時フォーマットの変更 (パターンA: 2020-01-15 09:00 形式 / 秒数なし・時差なし)
        for col in ['EntryTime', 'ExitTime']:
            if col in trades.columns:
                trades[col] = pd.to_datetime(trades[col]).dt.strftime('%Y-%m-%d %H:%M')

        # 3. 損益率を小数点以下4桁で丸める
        if 'ReturnPct' in trades.columns:
            trades['ReturnPct'] = (trades['ReturnPct'] ).round(4)

        # 4. 追加項目の格納と既存列の日本語化
        trades['コード'] = code
        trades['会社名'] = company_name
        trades['含み益保有日数'] = unrealized_profit_days
        trades['含み損保有日数'] = unrealized_loss_days
        trades['最大到達R'] = max_reached_r_list

        rename_dict = {
            'Size': '取引株数',
            'EntryPrice': '新規建価格',
            'ExitPrice': '決済価格',
            'PnL': '損益金額',
            'ReturnPct': '損益率',
            'Commission': '手数料',
            'EntryTime': '新規建日時',
            'ExitTime': '決済日時',
            'Duration': '保有期間'
        }
        trades = trades.rename(columns=rename_dict)

        # 5. 指定された順番でのカラムの並べ替え（損切り価格・利確価格は削除して左に詰める）
        desired_columns = [
            'コード',
            '会社名',
            '取引株数',
            '新規建価格',
            '決済価格',
            '損益金額',
            '損益率',
            '手数料',
            '新規建日時',
            '決済日時',
            'バーの本数',
            '保有期間',
            '含み益保有日数',
            '含み損保有日数',
            '最大到達R'
        ]

        existing_cols = [c for c in desired_columns if c in trades.columns]
        trades = trades[existing_cols]

        # -------------------------------------------------------------
        # サマリー指標の集計
        # ----------------------------------------------------------
        raw_win_rate = float(stats['Win Rate [%]']) / 100.0 if pd.notnull(stats['Win Rate [%]']) else 0.0

        # 平均利益・平均損失の計算（元のReturnPct小数ベース）
        raw_returns = stats['_trades']['ReturnPct']
        winning_returns = raw_returns[raw_returns > 0]
        losing_returns = raw_returns[raw_returns < 0]

        avg_gain = float(winning_returns.mean()) if len(winning_returns) > 0 else 0.0
        avg_loss = float(abs(losing_returns.mean())) if len(losing_returns) > 0 else 0.0

        if avg_loss > 0:
            risk_reward = avg_gain / avg_loss
        else:
            risk_reward = np.nan if avg_gain == 0 else np.inf

        pf = float(stats['Profit Factor']) if pd.notnull(stats['Profit Factor']) else np.nan

        # ドローダウン(小数) & 最大連敗数
        raw_max_dd = float(stats['Max. Drawdown [%]']) / 100.0 if pd.notnull(stats['Max. Drawdown [%]']) else 0.0

        is_loss = stats['_trades']['PnL'] < 0
        max_losing_streak = 0
        current_streak = 0
        for loss in is_loss:
            if loss:
                current_streak += 1
                if current_streak > max_losing_streak:
                    max_losing_streak = current_streak
            else:
                current_streak = 0

        # 1R到達率・2R到達率の集計（小数表記、未定義時は0.0）
        reached_r_arr = np.array(max_reached_r_list, dtype=int)
        rate_1r = float(np.mean(reached_r_arr >= 1)) if len(reached_r_arr) > 0 else 0.0
        rate_2r = float(np.mean(reached_r_arr >= 2)) if len(reached_r_arr) > 0 else 0.0

        summary_res = {
            'コード': code,
            '会社名': company_name,
            'テスト対象開始日': start_str,
            'テスト対象終了日': end_str,
            'トレード回数': num_trades,
            '勝率': round(raw_win_rate, 4),
            '平均利益': round(avg_gain, 4),
            '平均損失': round(avg_loss, 4),
            'リスクリワード': round(risk_reward, 2) if np.isfinite(risk_reward) else risk_reward,
            'プロフィットファクター': round(pf, 2) if pd.notnull(pf) else pf,
            '最大ドローダウン': round(abs(raw_max_dd), 4),
            '最大連敗数': max_losing_streak,
            '平均含み益保有日数': round(float(np.mean(unrealized_profit_days)), 2),
            '平均含み損保有日数': round(float(np.mean(unrealized_loss_days)), 2),
            '1R到達率': round(rate_1r, 4),
            '2R到達率': round(rate_2r, 4)
        }

        # (サマリー結果, 個別トレード詳細) のタプルで返す
        return summary_res, trades

    except Exception as e:
        # pfなどの未定義変数は出力せず、発生した具体的なエラー内容のみを表示
        print(f"Error executing {code} ({company_name}): {type(e).__name__} - {e}")
        return None


# =========================================================
# 3. タスク構築・集計・出力ヘルパー
# =========================================================
def build_tasks(watchlist_items, period, start_date, end_date, strategy_name, mode, n225_df, plan_flags):
    """銘柄リストと plan_flags から process_single_ticker 用タプルのリストを生成する。"""
    return [
        (code, company_name, period, start_date, end_date, strategy_name, mode, n225_df, plan_flags)
        for code, company_name in watchlist_items
    ]


def run_backtest_tasks(tasks, max_workers=4):
    """
    process_single_ticker を並列実行し、結果タプルのリストを返す。
    各要素は (summary_res, trades_df, task_index) のタプル。None 結果は除外される。
    """
    results = []

    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
        for task_idx, res in enumerate(executor.map(process_single_ticker, tasks, chunksize=5)):
            if res is not None:
                summary_res, trades_df = res
                results.append((summary_res, trades_df, task_idx))

    return results


def compute_pattern_metrics(all_trades_list):
    """トレード詳細リストからパターン単位の評価指標を計算する。トレードが無い場合は None。"""
    if not all_trades_list:
        return None

    df = pd.concat(all_trades_list, ignore_index=True)
    if df.empty:
        return None

    pnl = df['損益金額']
    returns = df['損益率']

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
        'pf': pf,
        'win_rate': win_rate,
        'rr': rr,
        'trades': total_trades,
        'avg_gain': avg_gain,
        'avg_loss': avg_loss,
    }


def write_csv_output(df_summary, df_all_trades, output_dir, strategy_name, mode):
    """サマリー・全トレードの2 CSV を出力する。"""
    now_str = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    summary_filename = output_dir / f'{now_str}_jpx400_{strategy_name}_{mode}_summary.csv'
    all_trades_filename = output_dir / f'{now_str}_jpx400_{strategy_name}_{mode}_all_trades.csv'

    df_summary.to_csv(summary_filename, index=False, encoding='utf-8-sig')
    print(f"\n[出力完了] サマリー結果を '{summary_filename}' に保存しました。")

    df_all_trades.to_csv(all_trades_filename, index=False, encoding='utf-8-sig')
    print(f"[出力完了] 全トレード詳細を '{all_trades_filename}' に保存しました。")

    return summary_filename, all_trades_filename


def run_single_mode(strategy_name, mode, plan_flags, watchlist_items, n225_df,
                    start_date, end_date, period, output_dir=None, max_workers=4):
    """
    単一ストラテジ・単一 plan_flags でのバックテストを実行。
    output_dir が指定されていれば CSV を出力する。
    戻り値: (df_summary, df_all_trades)
    """
    tasks = build_tasks(
        watchlist_items, period, start_date, end_date,
        strategy_name, mode, n225_df, plan_flags,
    )

    print(f"銘柄マスタから {len(tasks)} 件の銘柄を読み込みました。")
    period_info = f"{start_date} 〜 {end_date}" if start_date and end_date else f"period={period}"
    print(f"バックテスト期間: {period_info}")
    print("yfinance経由で株価データの取得とバックテストを並列で実行します...")

    results = run_backtest_tasks(tasks, max_workers=max_workers)

    summary_results = [r[0] for r in results]
    all_trades_list = [r[1] for r in results if not r[1].empty]

    df_summary = pd.DataFrame(summary_results)
    df_all_trades = pd.concat(all_trades_list, ignore_index=True) if all_trades_list else pd.DataFrame()

    print("\n--- バックテスト結果サマリー（上位10件） ---")
    if not df_summary.empty:
        print(df_summary.head(10))

    if output_dir is not None:
        write_csv_output(df_summary, df_all_trades, output_dir, strategy_name, mode)

    return df_summary, df_all_trades


def generate_plan_patterns():
    """plan1/plan2/plan3 の 7 通りパターン（全 OFF を除く）を生成する。"""
    patterns = []
    for p1, p2, p3 in itertools.product([False, True], repeat=3):
        if not p1 and not p2 and not p3:
            continue
        patterns.append({"plan1": p1, "plan2": p2, "plan3": p3})
    return patterns


def load_loop_count(logs_dir):
    """logs/loop_metrics.json から loop_count を読み取る。ファイルが無ければ 0。"""
    metrics_path = logs_dir / "loop_metrics.json"
    if not metrics_path.exists():
        return 0
    try:
        with open(metrics_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return int(data.get("loop_count", 0))
    except Exception:
        return 0


def save_loop_metrics(logs_dir, metrics):
    """logs/loop_metrics.json にメトリクスを書き出す。"""
    logs_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = logs_dir / "loop_metrics.json"
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    print(f"[出力完了] ループメトリクスを '{metrics_path}' に保存しました。")


def print_ai_placeholder(strategy_name, mode, best_pattern):
    """--dry-run 時の AI CLI 呼び出し placeholder を標準出力する。"""
    flags_str = json.dumps(best_pattern, ensure_ascii=False, sort_keys=True) if best_pattern else "{}"
    print("\n--- AI CLI 呼び出しプレースホルダー ---")
    print(f"kilo ai-cli --strategy {strategy_name} --mode {mode} --plan-flags '{flags_str}'")
    print("\n--- プロンプト ---")
    print(
        f"strategy_no5 {mode} の全7パターン並列検証で、"
        "PF>=1.2 かつ 勝率>=45% かつ RR>=2.0 を満たす合格パターンがありませんでした。"
        "現状の {plan_flags} に対する改善案（新規 plan 追加、パラメータ調整、条件緩和など）を提示してください。"
    )


# =========================================================
# 4. メイン処理
# =========================================================
if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy", default="strategy_no1", choices=list(STRATEGIES.keys()))
    parser.add_argument("--mode", default="short_only", choices=["both", "long_only", "short_only"])
    parser.add_argument("--start", default=None, help="開始日 (YYYY-MM-DD)")
    parser.add_argument("--end", default=None, help="終了日 (YYYY-MM-DD)")
    parser.add_argument("--period", default=None, help="期間 (例: 5y)")
    parser.add_argument("--no-csv", action="store_true", help="CSV を出力せず、7通り plan_flags パターンを並列検証する")
    parser.add_argument("--max-loops", type=int, default=5, help="合格パターンが出ない場合の最大ループ回数")
    parser.add_argument("--dry-run", action="store_true", help="AI 呼び出しを行わず、コマンドとプロンプトのみ表示する")
    args = parser.parse_args()

    WATCHLIST_PATH = ROOT_DIR / "data" / "watchlist_jpx400.csv"
    OUTPUT_DIR = Path(SAVE_PATH)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR = ROOT_DIR / "logs"
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    # 取得期間の設定（コマンドライン引数があれば優先、なければデフォルト値を使用）
    FETCH_PERIOD = args.period if args.period else None
    START_DATE = args.start if args.start else "2021-09-01"
    END_DATE = args.end if args.end else "2026-08-31"

    # 日付設定のバリデーション
    if START_DATE and END_DATE and START_DATE >= END_DATE:
        raise ValueError(
            f"エラー: START_DATE ({START_DATE}) が END_DATE ({END_DATE}) 以上になっています。"
            "開始日は終了日より前の日付を指定してください。"
        )

    watchlist_items = load_watchlist_with_names(WATCHLIST_PATH)

    print("日経平均株価データ（^N225）を取得中...")
    n225_df = fetch_nikkei225(start_date=START_DATE, end_date=END_DATE, period=FETCH_PERIOD)
    if n225_df.empty:
        print("[警告] 日経平均データの取得に失敗しました。地合いフィルターはスキップ（常に有効扱い）されます。")
    else:
        print(f"日経平均データを正常に取得しました（{len(n225_df)} 件）。")

    if not args.no_csv:
        # --- 通常モード: 単一実行フロー ---
        run_single_mode(
            args.strategy, args.mode, {}, watchlist_items, n225_df,
            START_DATE, END_DATE, FETCH_PERIOD, output_dir=OUTPUT_DIR,
        )
    else:
        # --- 7通り plan_flags 並列検証モード ---
        evaluate_fn = STRATEGIES[args.strategy]
        sig = inspect.signature(evaluate_fn)
        if "plan_flags" not in sig.parameters:
            raise ValueError(
                f"--no-csv を指定した場合、ストラテジ {args.strategy} は plan_flags を受け入れられません。"
                "strategy_no5 などの対応ストラテジを指定してください。"
            )

        patterns = generate_plan_patterns()
        print(f"\n{len(patterns)} 通りの plan_flags パターンを並列検証します...")
        for idx, pat in enumerate(patterns, start=1):
            print(f"  Pattern {idx}: {pat}")

        # 全 (pattern, ticker) をフラット化して並列実行
        all_tasks = []
        pattern_index_for_task = []
        for pat_idx, pat in enumerate(patterns):
            tasks = build_tasks(
                watchlist_items, FETCH_PERIOD, START_DATE, END_DATE,
                args.strategy, args.mode, n225_df, pat,
            )
            all_tasks.extend(tasks)
            pattern_index_for_task.extend([pat_idx] * len(tasks))

        print(f"\nyfinance経由で全 {len(all_tasks)} 件の銘柄×パターンを並列で実行します...")
        results = run_backtest_tasks(all_tasks, max_workers=4)

        # パターンごとに結果を振り分けて集計
        pattern_trades = {i: [] for i in range(len(patterns))}
        for summary_res, trades_df, task_idx in results:
            pat_idx = pattern_index_for_task[task_idx]
            if not trades_df.empty:
                pattern_trades[pat_idx].append(trades_df)

        pattern_metrics = []
        for pat_idx, pat in enumerate(patterns):
            metrics = compute_pattern_metrics(pattern_trades[pat_idx])
            if metrics is None:
                metrics = {"pf": 0.0, "win_rate": 0.0, "rr": 0.0, "trades": 0, "avg_gain": 0.0, "avg_loss": 0.0}
            passed = (
                metrics["pf"] >= 1.2
                and metrics["win_rate"] >= 0.45
                and metrics["rr"] >= 2.0
            )
            pattern_metrics.append({
                "plan_flags": pat,
                **metrics,
                "passed": passed,
            })
            status = "PASS" if passed else "FAIL"
            print(
                f"  Pattern {pat_idx + 1} {pat}: "
                f"PF={metrics['pf']:.2f}, WinRate={metrics['win_rate']:.2%}, RR={metrics['rr']:.2f}, "
                f"Trades={metrics['trades']} [{status}]"
            )

        # 最良パターン選定（PF降順、取引回数降順、勝率降順、安定のため元順序）
        passing_patterns = [pm for pm in pattern_metrics if pm["passed"]]
        best_pattern = None
        if passing_patterns:
            best = max(
                passing_patterns,
                key=lambda pm: (pm["pf"], pm["trades"], pm["win_rate"]),
            )
            best_pattern = best["plan_flags"]

        passed_any = best_pattern is not None

        if passed_any:
            # 合格パターンあり → 最良パターンで通常モードを再実行し CSV 出力
            print(f"\n最良パターン {best_pattern} で通常モードを再実行し、CSV を出力します。")
            run_single_mode(
                args.strategy, args.mode, best_pattern, watchlist_items, n225_df,
                START_DATE, END_DATE, FETCH_PERIOD, output_dir=OUTPUT_DIR,
            )
            loop_count = 0
            next_action = "rerun_best_pattern_csv"
        else:
            # 合格パターンなし → loop_count 管理
            loop_count = load_loop_count(LOGS_DIR)

            if args.dry_run:
                next_action = "print_ai_command"
                print("\n--dry-run が指定されたため、AI 呼び出しは行いません。")
                print_ai_placeholder(args.strategy, args.mode, best_pattern)
            elif loop_count + 1 >= args.max_loops:
                loop_count = loop_count + 1
                next_action = "max_loops_reached"
                print(f"\n最大ループ回数 {args.max_loops} に到達しました。AI 呼び出しを行いません。")
            else:
                loop_count = loop_count + 1
                next_action = "ai_call_not_implemented"
                print(f"\n合格パターンが見つかりませんでした。loop_count={loop_count}/{args.max_loops}")
                print("（本番 AI 呼び出し口は未実装のため、ここで終了します。）")

        metrics_payload = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "loop_count": loop_count,
            "max_loops": args.max_loops,
            "dry_run": args.dry_run,
            "strategy": args.strategy,
            "mode": args.mode,
            "patterns": pattern_metrics,
            "best_pattern": best_pattern,
            "passed_any": passed_any,
            "next_action": next_action,
        }
        save_loop_metrics(LOGS_DIR, metrics_payload)
