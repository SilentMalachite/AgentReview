# AgentReview: reviewer 失敗時の診断情報伝播の修復

## 結論

`ClaudeInvocationError` が保持している診断メタデータが CLI 出力に到達していない。これを到達させる。**根本原因（claude -p が非zero終了する理由そのもの）の修正は本タスクのスコープ外**。本タスクの成果物は「次回の失敗時に原因が特定できる状態」であり、失敗を解消することではない。

---

## 前提（現状のコード事実）

以下はいずれも現行コードで確認済みの事実。推測ではない。

1. `agent_review/reviewer.py` の `ClaudeCodeReviewer.review()` は、`process.returncode != 0` のとき `_invocation_failure_metadata()` で `stdout_present` / `stdout_bytes` / `stderr_present` / `stderr_bytes` / `stdout_error` / `api_error_status` を組み立て、`ClaudeInvocationError` の message に連結している。

2. `agent_review/cli.py` の `_claude_invocation_message()` は、その message を一切参照しない。`messages.get(error.reported_subtype)` のみを見て、`None` の場合は定数文字列 `"reviewer invocation failed"` を返す。**ここで 1 の情報がすべて失われる。**

3. `reviewer.py` の `_reported_failure_metadata()` は `_REPORTED_ERROR_SUBTYPES`（4要素）に一致する subtype 以外を `None` に落とす。認証期限切れ・利用上限・request rejection はこの4種に含まれないため、該当ケースでは構造的に必ず `None` になる。

4. `reviewer.py` の `_run_probe()` は stderr を `subprocess.PIPE` で受け取りながら、戻り値 `CompletedProcess` に `stderr=""` を固定で入れる。非zero終了時の例外 message にも stderr 情報が含まれない。`_stderr_metadata()` は定義されているが `_run_probe()` からは呼ばれていない。

5. 実運用での観測: Claude Code 2.1.240 で version / help / auth の各 probe は成功し、`review()` の `claude -p` が約5.3秒で非zero終了。CLI 出力は exit 4 のみで、原因の特定に至らなかった。

---

## スコープ

### 対象
- `agent_review/cli.py` の `_claude_invocation_message()`
- `agent_review/reviewer.py` の `_reported_failure_metadata()`
- `agent_review/reviewer.py` の `_run_probe()`
- 上記に対応するテスト（`tests/test_cli.py`, `tests/test_reviewer.py`）

### 対象外（変更禁止）
- `build_claude_command()` のフラグ構成
- `cli.py` の exit code 体系（reviewer 系はすべて 4 のまま）
- `workflow.py`（`lock_read_only()` の呼び出し順序を含む）
- スナップショット、artifact、git_context の各モジュール
- stderr **本文** の出力（後述の制約を参照）

`lock_read_only()` と cwd 権限の関係は根本原因の有力候補だが、本タスクでは触れない。診断可視化が先。

---

## 仕様

### S-1. `_claude_invocation_message()` が診断メタデータを通す

`reported_subtype` が既知の4種に一致しない場合、定数文字列ではなく例外 message 本体を含めて返す。

```python
message = messages.get(error.reported_subtype)
if message is None:
    return f"reviewer invocation failed; {error}"
```

既知の4種に一致する場合の出力（`api_error_status` 付与を含む）は現行のまま変更しない。

**根拠**: `_invocation_failure_metadata()` が生成するのはバイト数・真偽値・列挙値のみで、リポジトリ内容や資格情報は含まない。CLI に出しても情報漏洩は発生しない。

### S-2. `_reported_failure_metadata()` の subtype 判定を開く

未知の subtype も保持する。ただし Claude Code 由来の文字列をそのまま出力に載せないため、以下のサニタイズを適用する。

- `envelope["type"] == "result"` かつ `envelope["is_error"] is True` の条件は現行のまま維持
- `subtype` が `str` であり、正規表現 `\A[a-z][a-z0-9_]{0,63}\Z` に完全一致する場合のみ採用
- 一致しない場合は `None`（現行と同じ挙動）
- `_REPORTED_ERROR_SUBTYPES` は削除せず、`_claude_invocation_message()` 側の既知メッセージ辞書のキー集合として残す

**根拠**: 未知 subtype を捨てる現行仕様は「知りたいケースだけが消える」設計になっている。文字種と長さを固定すれば、制御文字・改行・巨大文字列によるログ汚染は防げる。

### S-3. `_run_probe()` の非zero終了に stderr メタデータを付ける

`process.returncode != 0` で例外を送出する箇所を、以下の形に変更する。

```python
if process.returncode != 0:
    raise error_type(
        f"Claude Code {stage} failed with exit code {process.returncode}; "
        + _stderr_metadata(stderr)
    )
```

`_stderr_metadata()` は既存関数をそのまま使う。戻り値の `CompletedProcess.stderr` は `""` のまま変更しない。

### S-4. stdout メタデータの一貫性

S-3 と同じ箇所で、`stdout` のバイト数も併記する。`_invocation_failure_metadata()` と同じフィールド名（`stdout_present`, `stdout_bytes`）を使い、両経路のログ形式を揃える。共通化できるなら小さなヘルパに抽出してよいが、`_invocation_failure_metadata()` のシグネチャは変えない。

---

## TDD

テストを先に書き、失敗を確認してから実装する。既存テストの削除・緩和は禁止。

### T-1. `tests/test_cli.py`

- `reported_subtype=None` の `ClaudeInvocationError` を送出させ、stderr 出力に `stdout_bytes=` と `stderr_bytes=` の両方が含まれることを検証
- 同ケースで exit code が 4 のままであることを検証
- 既知4種（`error_during_execution` 等）では現行の固定文言が出ること、および `api_error_status` 付きで `(HTTP 429)` 形式になることを検証（回帰防止）
- 未知 subtype（例: `error_rate_limited`）で、その subtype 文字列が出力に含まれることを検証

### T-2. `tests/test_reviewer.py`

- `_reported_failure_metadata()`: 未知だが正規表現に適合する subtype を返すこと
- `_reported_failure_metadata()`: 大文字・改行・65文字以上・非文字列の subtype をすべて `None` に落とすこと
- `_reported_failure_metadata()`: `is_error` が `True` 以外、`type` が `result` 以外の envelope で `None` を返すこと（回帰防止）
- `_run_probe()`: 非zero終了時の例外 message に `stderr_bytes=` が含まれること
- `_run_probe()`: 成功時の `CompletedProcess.stderr` が `""` のままであること（回帰防止）

### T-3. 全体

`tests/` 全体が緑であること。特に `test_skill_contract.py` と `test_end_to_end.py` に影響がないこと。

---

## 制約

1. **stderr 本文を出力してはならない。** バイト数と真偽値のみ。Claude Code の stderr にはリポジトリパスや資格情報関連の文字列が載りうるため、この境界は維持する。
2. **stdout 本文を出力してはならない。** S-2 でサニタイズ済みの subtype 文字列のみが例外。
3. 例外クラス階層（`ReviewerError` 以下）は変更しない。
4. `ClaudeInvocationError.__init__` のシグネチャは変更しない。
5. exit code の割り当ては変更しない。
6. 新規の外部依存を追加しない。
7. 環境変数によるデバッグモードの追加は行わない。安全境界に条件分岐を持ち込まない。
8. 型注釈は現行スタイル（`from __future__ import annotations` 前提の PEP 604）を維持する。

---

## 受け入れ基準

- [ ] `reported_subtype` が `None` の `ClaudeInvocationError` で、CLI stderr に `stdout_present` / `stdout_bytes` / `stderr_present` / `stderr_bytes` の4フィールドが出力される
- [ ] 未知の subtype が `stdout_error=<subtype>` として CLI stderr に到達する
- [ ] 正規表現に適合しない subtype は `None` に落ち、出力に載らない
- [ ] `_run_probe()` の非zero終了で `stderr_bytes=` が例外 message に含まれる
- [ ] Claude Code の stdout / stderr の**本文**がいかなる経路でも CLI 出力に到達しない
- [ ] reviewer 系エラーの exit code がすべて 4 のまま
- [ ] `tests/` 全体が緑
- [ ] `build_claude_command()`, `workflow.py`, `snapshot.py` に差分がない

---

## 完了後に人間側で行う検証（Codex は実施不要）

修正後に実 smoke を再実行し、CLI stderr の `stdout_bytes` を読む。

- `stdout_bytes=0` → Claude Code が起動直後に失敗。フラグ拒否か cwd 権限。次は `lock_read_only()` を一時的に無効化して再現するかを確認する。
- `stdout_bytes>0` → JSON envelope は返っている。`stdout_error` と `api_error_status` で認証・利用上限・request rejection を判別する。
