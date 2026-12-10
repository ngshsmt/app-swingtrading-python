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

# コード改修時に確認すべきこと
Notionのチケットに下記項目が十分に記載されていない場合、コーディングを行う前に確認を取ること。
* **背景・目的**：なぜこの機能が必要か、解決したい課題は何か
* **要件**：実装してほしい機能・仕様
* **対象範囲**：どこからどこまでを変更・実装するのか
* **完了条件**：どの状態になれば完了なのか
* **制約・注意事項**：技術的な制約や、既存仕様との整合性など気をつけてほしい点
* **レビュー観点（期待すること）**：レビューで見てほしいポイントや、特に確認してほしい点

# コード改修時のドキュメント作成に関する規約
1. 改修概要をNotionの該当ページに記すこと（URL等でページが明示されている場合。なおNotionのページが明示されていない場合は記入する必要があるか確認を取ること。）。
    a. コメントではなく各ページの本文末尾に付け足す
    b. 形式：末尾に「区切り線」を表記する。改行して`見出し1`で見出しを記入する。改行して概要を記入する。
2. `AGENTS.md`の記載内容が改修によって矛盾が発生する場合は内容を変更すること。また、今後の改修で必要になりうる設計における事項は記入すること。

# 連携している他ツールの役割について
- Notion(MCP)
    - ドキュメントの参照または追加を主とする
- GitHub
    - 現在のソースコード及びドキュメントの構成並びに単体のソースコード及びドキュメントの参照、追加または削除を主とする
