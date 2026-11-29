# strategy_no5（strategy_no4 複製）夜間自律ループ 事前テスト（ドライラン）実装計画

## 目的
日本株空売りストラテジ `strategy_no4` の 7 通り一括並列検証スクリプト、CSV 出力制御フラグ `--no-csv`、および `--dry-run` / `--max-loops` による自律ループ制御を実装し、1 回分の単体動作確認（ドライラン）（`MAX_LOOPS = 1`）を完了する。

## 現状確認
- `operations/backtest.py` は単一ストラテジ・単一モードの並列バックテストを実行し、以下を出力する。
  - `{now_str}_jpx400_{args.strategy}_{args.mode}_summary.csv`
  - `{now_str}_jpx400_{args.strategy}_{args.mode}_all_trades.csv`
  - 例: `20261128_173126_jpx400_strategy_no4_short_only_summary.csv`
- **上記ファイル名は要件を満たしており、変更の必要はない。** 仕様書内に見られる `..._{now_str}_jpx400_{args.strategy}_{args.mode}_all_trades.csv` という重複表記は誤記と判断し、現行のファイル名を維持する。
- `core/strategies/generate_signals.py` に重複した `generate_signals` 関数定義がある。本改修で `**kwargs` 対応を入れる際に 1 つの定義に整える。
- `logs/` ディレクトリは未作成。本改修で初回生成する。
- `strategy_no4.py` は変更せず、複製した `strategy_no5.py` に改修を加える。
- 改善案フラグは `use_plan1/use_plan2/use_plan3` という個別クラス属性ではなく、拡張可能な `plan_flags: dict[str, bool]` で管理する。

## 不変条件
- `strategy_no4` は変更しない。改修対象は複製した `strategy_no5` とする。
- 通常モード（`--no-csv` 未指定時）の CSV 列名・フォーマット・計算ロジック・タイムスタンプ表記（`HH:MM`）・最大ドローダウン金額非表示は維持する。
- `backtest.py` の既存単一実行フローの外部挙動は維持する。

## 設計方針
- `operations/backtest.py` に `--no-csv`、`--max-loops`、`--dry-run` を追加する。
- `--no-csv` 指定時のみ 7 通り並列ルートに分岐し、未指定時は既存の単一実行フローをそのまま維持する。
- 7 通りは `itertools.product([False, True], repeat=3)` から `(False, False, False)` を除いたもの。
- 並列実行は `ProcessPoolExecutor(max_workers=4)` を使用する。
- 改善案フラグは `plan_flags: dict[str, bool]`（例: `{"plan1": True, "plan2": False, "plan3": True}`）で表現し、今後 plan4/plan5 が増えてもキーを追加するだけで対応できる。
- 合格判定: `PF >= 1.2` かつ `勝率 >= 45%` かつ `RR >= 2.0`。
- 合格パターン存在時: 最良スコア（PF 優先、同値時は取引回数）のパターンを通常モードで自動再実行し CSV を 1 セット出力する。
- 合格パターン不存在時:
  - `logs/loop_metrics.json` から `loop_count` を読み取り `--max-loops` と比較する。
  - `--dry-run` 時は AI CLI 呼び出しコマンドとプロンプト文字列を標準出力に表示して安全に停止する。
  - 本番時は AI 呼び出し口を用意するが、今回は実装しない。

## 実装ステップ

### 1. `core/strategies/strategy_no5.py` 新規作成
`strategy_no4.py` をコピーし、`evaluate_conditions(df, plan_flags: dict[str, bool] | None = None)` に変更する。`plan_flags` が None の場合は空 dict として扱う。
- **Plan1（エントリートリガー厳格化）**: `plan_flags.get("plan1", False)` が True の場合
  - 既存 `bearish_turn = (close < Open) & (close < SMA5)` を廃止。
  - 新条件: `(close <= 過去3営業日の安値の最小値)` OR `(High >= SMA10 かつ 上ヒゲ率 >= 60% かつ 陰線)`。
- **Plan2（初期SL変更）**: `plan_flags.get("plan2", False)` が True の場合
  - `shortSL = close + 1.5 * ATR` を廃止。
  - `recent_high = High.rolling(window=5, min_periods=1).max().shift(1)`
  - `shortSL = recent_high + 0.2 * ATR`
  - `shortRisk1R = shortSL - close`
- **Plan3（市場モメンタムフィルター）**: `plan_flags.get("plan3", False)` が True の場合
  - `N225_SMA5 = N225_Close.rolling(window=5).mean()`
  - `is_market_bearish` に `N225_Close < N225_SMA5` を追加（25日線下との AND）。
  - `N225_Close` が未結合の場合はスキップ（常に True）。

### 2. `core/strategies/generate_signals.py`
- 重複した関数定義を解消し、1 つの `generate_signals(df, evaluate_fn, mode="both", **kwargs)` に整える。
- `df = evaluate_fn(df, **kwargs)` とする。

### 3. `core/strategies/__init__.py`
- `STRATEGIES` 辞書に `"strategy_no5": strategy_no5.evaluate_conditions` を追加する。
- `run_strategy(df, strategy_name, mode="both", **kwargs)` に変更する。
- `inspect.signature` で評価関数の受け入れ可能パラメータを調べ、`strategy_no4` 以外に不要な kwargs が渡らないようフィルタリングしてから `generate_signals` を呼ぶ。

### 4. `operations/backtest.py`
- `CustomSignalStrategy` に `plan_flags: dict[str, bool] = {}` クラス属性を 1 つ追加する。
- `init` 内で `run_strategy(..., plan_flags=self.plan_flags)` を呼ぶ。
- `process_single_ticker(item)` のタプルを拡張する。
  - 新構成: `(code, company_name, period, start_date, end_date, strategy_name, mode, n225_df, plan_flags)`
  - `plan_flags` の既定値は `{}` で後方互換を維持する。
- 引数を追加する: `--no-csv`, `--max-loops`（default=5）, `--dry-run`。
- `__main__` 内に分岐を追加する。
  - `--no-csv` 未指定: 既存の単一実行フローをそのまま実行（`plan_flags` は空 dict）。
  - `--no-csv` 指定:
    1. 指定されたストラテジが `plan_flags` を受け入れない場合はエラー終了する（`strategy_no5` 等の対象ストラテジのみループ可能）。
    2. 7 パターンを dict 形式（`{"plan1": bool, "plan2": bool, "plan3": bool}`）で生成。
    3. 全 `(pattern, ticker)` を `ProcessPoolExecutor(max_workers=4)` で並列実行。
    4. 各パターンのサマリーを集計し `logs/loop_metrics.json` に保存。
    5. 合格判定を実施。
    6. 合格パターンあり → 最良パターンを通常モード関数で再実行し CSV を 1 セット出力する（この際 `--no-csv` は適用しない）。
    7. 合格パターンなし → `loop_count` と `--max-loops` を比較。`--dry-run` なら AI 呼び出しコマンドとプロンプト文字列を標準出力して終了。

### 5. 最良パターンの選定基準
- 第1キー: PF（降順）
- 第2キー: 取引回数（降順）
- 第3キー: 勝率（降順）
- 同値の場合は辞書順で安定ソートする。

### 6. ループカウント制御
- `logs/loop_metrics.json` の既存 `loop_count` を読み取り、今回の実行で +1 する。
- `--dry-run` 時はカウントアップせず、現在値のまま JSON を出力する。
- 合格パターンが存在した場合は `loop_count` を 0 にリセットする。
- `--max-loops` に達した場合は AI 呼び出しを行わず、上限到達メッセージを出力して終了する。

### 7. `logs/loop_metrics.json` 出力形式
- `logs/` ディレクトリを作成する。
- 以下のような JSON を出力する。
  ```json
  {
    "timestamp": "2026-11-29T12:50:00",
    "loop_count": 0,
    "max_loops": 5,
    "dry_run": true,
    "strategy": "strategy_no5",
    "mode": "short_only",
    "patterns": [
      {
        "plan_flags": {"plan1": true, "plan2": false, "plan3": false},
        "pf": 1.15,
        "win_rate": 0.42,
        "rr": 1.8,
        "trades": 120,
        "passed": false
      }
    ],
    "best_pattern": null,
    "passed_any": false,
    "next_action": "print_ai_command"
  }
  ```

## 検証手順
1. 以下を実行する。
   ```bash
   python operations/backtest.py --strategy strategy_no5 --mode short_only --no-csv --max-loops 1 --dry-run
   ```
2. 7 通りの並列検証がエラーなく完了する。
3. `logs/loop_metrics.json` が生成・更新されている。
4. `*_jpx400_strategy_no5_short_only_summary.csv` / `all_trades.csv` が新規作成・更新されていない。
5. 合格パターン存在時のみ、最良パターンの CSV が 1 セット出力されている。

## リスク・注意事項
- `generate_signals.py` の重複定義を解消する際、既存動作を壊さないよう注意する。
- `strategy_no1/2/3/4` は `plan_flags` を受け取らないため、`run_strategy` でのフィルタリングが必須。
- `ProcessPoolExecutor` で `plan_flags` dict を含む tuple が pickle できることを確認する。
- 日経平均データ取得失敗時は Plan3 の `N225_SMA5` 計算をスキップし、現行コード同様フィルターを常に True とする。
- `--strategy` の `choices` に `strategy_no5` を追加する。
- `--dry-run` で出力する AI CLI コマンドはプレースホルダー形式とし、実際の AI 呼び出しは行わない。
