# gemini-fast-editing-rules
## Efficient Code Reading & Editing (Hybrid: CLI Batching + Native Tools)
- **Reading**:
  - For targeted lookups across known symbols or multiple files, do not chain serial `read_file` or `sed` turns—locate line numbers with `git grep -n` first, then extract all relevant ranges in a **single `run_command` (`sed -n`)**.
  - For images/PDFs, or cross-file bug investigation and initial exploration (up to ~6 files), avoid keyhole `sed` loops—grab full context at once via **parallel `read_file` in a single turn** (or a single batched shell dump).
- **Editing**:
  - For repetitive or mechanical edits (**3+ hunks in one file** or **3+ files** for renames, import updates, API migrations), do not queue `edit_file` calls—use a single `python3 - <<'PY'` batch script with uniqueness assertions (`assert count == 1`).
  - Keep native `edit_file` (parallelized across files when appropriate) or `write_file` for small localized edits (1–2 files), **non-repetitive feature code with distinct logic per file**, and **escape-heavy files (regex, shell scripts, templates)** where wrapping code inside Python string literals adds overhead or escaping bugs.
- **Context Isolation**: When an implementation spans **20+ files**, do not accumulate all edits in the parent session; delegate logical units (e.g., per commit or package) to subagents to prevent context bloat and late-turn slowdown.

### Few-shot: Reading Multiple Locations
Bad: Chaining `read_file` or `sed -n` serially across multiple turns.
Good: Extracting exact line ranges in one command (or using parallel `read_file` in a single turn when full-file context is needed).
```sh
sed -n '45,65p; 210,230p' apps/server/src/a.ts; echo '---'; sed -n '10,35p' apps/server/src/b.ts
```

### Few-shot: Mechanical / Repetitive Multi-hunk or Multi-file Editing
Bad: Firing many `edit_file` calls for mechanical replacements or repo-wide renames.
Good: Single-quoted heredoc (`<<'PY'` to prevent shell `$` / backtick expansion) with `assert count == 1`.
```sh
python3 - <<'PY'
from pathlib import Path

def edit(path: str, reps: list[tuple[str, str]]) -> None:
    p = Path(path)
    s = p.read_text()
    for old, new in reps:
        assert s.count(old) == 1, f"{path}: count={s.count(old)} for {old[:80]!r}"
        s = s.replace(old, new, 1)
    p.write_text(s)

edit("apps/server/src/a.ts", [
    ('import { Foo } from "./Foo.ts";\n', ""),
    ("  readonly foo: Foo;\n", ""),
])
edit("apps/server/src/b.ts", [
    ("run(scope, foo)", "run(scope)"),
])
PY
```

# コード改修時のドキュメント作成に関する規約
1. 改修概要をNotionの該当ページに記すこと（URL等でページが明示されている場合。なおNotionのページが明示されていない場合は記入する必要があるか確認を取ること。）。
2. `AGENTS.md`の記載内容が改修によって矛盾が発生する場合は内容を変更すること。また、今後の改修で必要になりうる設計における事項は記入すること。

# `operations/backtest.py`_フロー別の役割分担マトリクス
| フェーズ | 担当主体 | 具体的な作業内容 | トークン節約・一定化のポイント |
| :--- | :--- | :--- | :--- |
| **1. ストラテジの構想、決定** | **人間 ＋ AI** | ルールの言語化、パラメータ定義、仕様書の作成 | コードを書かせず、Markdownの仕様書（入力・条件・出力）の合意のみを行う。 |
| **2. 既存ソースコードの改修** | **AI（agy）** | 仕様書に基づくロジック部分のコード修正 | ファイル全体を読み込ませず、対象モジュールや差分（Diff）にスコープを限定する。 |
| **3. バックテスト実行** | **Python（人間）** | 検証の実行、指標の算出、ログ・CSVの出力 | **AIは一切使わない。** シェルモード（`!`）や通常のVS CodeターミナルからPythonを直接叩く。 |
| **4. 結果をもとに分析、改善** | **Python → AI** | Pythonで統計量を圧縮・集計し、AIが改善案を提示 | 生の取引履歴（数千行）をAIに渡さず、サマリーJSONや集計表のみを読み込ませる。 |

# `operations/strategies.py`
* 新しいストラテジを実装する際にトレイリングストップを使う場合は `shortSL` / `shortRisk1R`（買いは `longSL` / `longRisk1R`）のカラム名で定義すること

# `operations/app.py`（銘柄選定評価ダッシュボード / Streamlit）

## 1. 役割と境界線（単一責任）
- **責務**: Notion DB（全シグナル履歴）と Googleスプレッドシート（実運用ログ）を突き合わせ、銘柄選定の有効性（アルファ）を可視化・比較評価する。
- **制約**: `core/` 配下のテクニカル計算や売買判定ロジックは**一切使用しない**（独立した評価・可視化モジュール）[cite: 1, 4]。
- **実行環境**: Streamlit Community Cloud（メインファイルパス: `operations/app.py`）[cite: 1]。

## 2. データソースと結合・集計仕様（重要・変更厳禁）
1. **ベンチマーク（全シグナル: `df_bm`）**
   - **ソース**: Notion DB（ページネーション対応で全件取得）。
   - **構造**: 1日1行のイベントログ（`Long`/`Short` と `Exit L`/`Exit S`）を「銘柄コード + エントリー日付」基準でペアリングし、1トレード＝1行に集約する。
   - **価格・損益基準**: シグナル点灯日（前日）の終値基準。計算式は `((手仕舞い価格 - エントリー価格) / エントリー価格) * 100`（ショートは符号反転）。
2. **実運用データ（リスク管理シート: `df_user`）**
   - **ソース**: Googleスプレッドシート「シート1(GAS連携中)」（全19列レイアウト / A〜S列）。
   - **構造**: 1トレード（点灯〜消灯・実約定）が1行に集約済み[cite: 2]。
   - **参照カラム**: `エントリー点灯日付`(B列), `エントリー日`(C列), `消灯日付`(D列), `手仕舞い日`(E列), `銘柄コード`(F列), `売買方向`(H列), `想定エントリー価格`(L列), `エントリー価格`(M列), `損切り価格`(N列), `手仕舞い価格`(P列), `確定損益率[%]`(Q列)[cite: 2]。
   - **エントリー価格の参照基準**: 未決済ポジションの含み損益計算時は **M列（エントリー価格：実約定価格）のみ** を使用する。M列が空欄の場合はL列（想定エントリー価格）での代替を行わず、含み損益の計算対象外とする。
   - **禁止事項**: スプレッドシート読み込み失敗時の例外処理において、ベンチマークデータ（`df_bm`）を丸ごとコピーして `df_user` にフォールバックさせる処理は**厳禁**（集計値が同一化するバグの原因）。
3. **未決済ポジションの扱い**
   - 手仕舞い未確定（空欄）のレコードも「トレード回数」の母数には含める。
   - 損益率については、`yfinance` から `{銘柄コード}.T` の直近営業日終値を取得し、エントリー価格と比較して含み損益率を算出する。確定損益と含み損益を合算した上で、KPIカード・深掘り指標比較テーブル・累積損益グラフの右端に反映する。
   - 累積損益推移グラフの途中の日付には含み損益を加算せず、計測終了日（またはデータ上の最新日）の時点でのみ未決済ポジションの含み損益を一括加算する。
   - 個別トレードログでは、未決済レコードの「損益率」カラムに直近終値ベースの損益率を出力する。計算対象外（エントリー価格空欄等）の未決済レコードは `-` 等で表示する。

## 3. UI・デザイン規約（Invariants）
- **スタイル**: 高密度エンタープライズUI（角丸 `border-radius: 0px !important`、フォント `BIZ UDGothic`、最小フォントサイズ `16px` 基準、数値は等幅フォント）。
- **カラーコード**:
  - ヘッダー背景: `#1e293b` / タイトル文字: `#ffffff`
  - メインアクセント・プラス表記・ソリッドボタン: `#059669`
  - マイナス表記: `#dc2626`
- **期間選択UI**: ソリッド長方形ボタン（直近1ヶ月 / 直近3ヶ月 / 今年 / 全期間）。データ保有期間がボタンの対象日数に満たない場合は `disabled=True` かつ `opacity: 0.4` で無効化し、`StreamlitValueBelowMinError` を防止する。
- **セクション見出し**: チャートタイトル（「■ 累積損益率推移 (%)」等）も含め、すべて `.section-header`（18px / 太字 / 左ボーダー `#059669`）で統一する。
- **個別トレードログ**: Notion DB のステータスに基づき、各シグナルの「判定（採用 / 見送り）」カラムを必ず表示する。