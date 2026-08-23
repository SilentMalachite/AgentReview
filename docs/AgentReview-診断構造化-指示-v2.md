# AgentReview: reviewer 診断の構造化（前回修正からの差分）

## 結論

前回の修正で `api_error_status` の伝播は解決した。残る欠落は「Claude Code が JSON envelope を出す前に死んだ場合、CLI 出力が `reviewer invocation failed` の一語のみになる」ことである。実観測された失敗（5.3秒で非zero終了）はまさにこのケースであり、依然として原因を特定できない。

解決方針は **診断値を例外の構造化属性として運び、CLI がその属性からレンダリングする**こと。例外の message 文字列を CLI に流してはならない。この点は既存テストが不変条件として固定している。

---

## 前提

### 前回修正の評価（いずれも維持する。差し戻し禁止）

1. `_reported_failure_metadata()` の早期 return 廃止 — 未知 subtype でも `api_error_status` を抽出する。**正しい。**
2. `_claude_invocation_message()` の分岐順序変更 — subtype 未知でも HTTP status を出す。**正しい。** HTTP 401 / 429 / 400 で認証期限切れ・利用上限・request rejection がほぼ判別できる。
3. `_strict_json_loads()` への `ValueError` / `RecursionError` 追加 — **正しい。** 検証済み: 4300桁超の整数リテラルは `ValueError`（`json.JSONDecodeError` ではない）、深いネストは `RecursionError` を送出する。どちらも既存の except タプルでは捕捉できず、fail-closed 境界を貫通していた。
4. `review()` 内の局所変数クリア（`prompt` / `prompt_bytes` / `stdout` / `stderr` / `process`）— **維持する。** traceback frame locals の露出を防ぐ意味がある。ただし後述の制約を参照。

### 未解決の欠落

5. `_invocation_failure_metadata()` が生成する `stdout_present` / `stdout_bytes` / `stderr_present` / `stderr_bytes` は、依然として CLI 出力に到達しない。`_claude_invocation_message()` はこれらを参照しない。
6. `api_error_status` が存在しない失敗（Claude Code が JSON を出す前に終了）では、出力が `reviewer invocation failed` のみになる。**実観測ケースがこれに該当する。**
7. `_reported_failure_metadata()` は未知 subtype の文字列自体を捨てる（`subtype = None`）。
8. `_run_probe()` の非zero終了は message にも構造にも stdout/stderr 情報を持たない。version / help / auth の各 probe が不透明に失敗する。

### 守るべき既存不変条件

`tests/test_cli.py` は `ClaudeInvocationError("PRIVATE result /secret/path TOKEN-123", ...)` を構築し、stderr に `PRIVATE` / `/secret` / `TOKEN-123` が現れないことを検証している。さらに `assertEqual(stderr.getvalue(), ...)` で完全一致を要求している。

**したがって `str(error)` や `error.args` を CLI 出力に連結する実装は禁止**である。message 文字列には将来任意の内容が入りうるため、CLI が信頼してよいのは型付きの属性のみ。

---

## スコープ

### 対象
- `agent_review/reviewer.py` — 例外クラスの診断属性、`review()`、`_run_probe()`、`_reported_failure_metadata()`
- `agent_review/cli.py` — 診断レンダラ
- `tests/test_reviewer.py`, `tests/test_cli.py`
- `README.md` の exit code 表（`4` の行）

### 対象外（変更禁止）
- `build_claude_command()` のフラグ構成
- `agent_review/workflow.py`（`lock_read_only()` の呼び出し順序を含む）
- `agent_review/snapshot.py`, `artifact.py`, `git_context.py`, `prompt.py`
- exit code の割り当て（reviewer 系はすべて 4 のまま）
- 前提 1〜4 に挙げた前回修正

---

## 仕様

### S-1. 診断値オブジェクトの導入

`reviewer.py` に frozen dataclass を追加する。

```python
@dataclass(frozen=True)
class ProcessDiagnostic:
    """Content-free diagnostic fields safe to surface to an operator."""
    exit_code: int | None = None
    stdout_bytes: int | None = None
    stderr_bytes: int | None = None
    observed_subtype: str | None = None
    api_error_status: int | None = None
```

全フィールドが整数か、S-4 でサニタイズ済みの短い識別子に限られる。リポジトリ内容・パス・資格情報は構造上入りえない。

### S-2. `ReviewerError` 基底に診断を持たせる

```python
class ReviewerError(RuntimeError):
    def __init__(self, *args: object, diagnostic: ProcessDiagnostic | None = None) -> None:
        super().__init__(*args)
        self.diagnostic = diagnostic
```

`ClaudeInvocationError.__init__` は `diagnostic` を受け取って基底に渡す。`reported_subtype` と `api_error_status` の既存属性・既存シグネチャは互換のまま残す（既存テストが位置引数1個で構築している）。

### S-3. `review()` が診断を積む

非zero終了の分岐で `ProcessDiagnostic` を構築し、`ClaudeInvocationError(..., diagnostic=...)` に渡す。message 文字列の組み立ては現行のまま残してよい（ローカルデバッグ用途）。局所変数クリアは `raise` の直前という現在の位置を保つ。

### S-4. 未知 subtype のサニタイズ保持

`_reported_failure_metadata()` の戻り値を3要素にする、または新関数を足す。方針は問わないが、以下を満たすこと。

- `reported_subtype`（既存）の意味は変えない。`_REPORTED_ERROR_SUBTYPES` の4種に一致した場合のみ非 `None`。`_claude_invocation_message()` の辞書引きが壊れないため。
- `observed_subtype`（新規）は、正規表現 `\A[a-z][a-z0-9_]{0,63}\Z` に完全一致する場合のみ採用する。一致しなければ `None`。
- `envelope["type"] == "result"` かつ `envelope["is_error"] is True` の前提条件は現行のまま。

文字種と長さを固定することで、制御文字・改行・巨大文字列による出力汚染を防ぐ。

### S-5. `_run_probe()` にも診断を積む

`process.returncode != 0` の分岐で `ProcessDiagnostic(exit_code=..., stdout_bytes=len(stdout), stderr_bytes=len(stderr))` を構築し、`error_type(..., diagnostic=...)` として送出する。

戻り値 `CompletedProcess.stderr` は `""` のまま変更しない。

timeout / UTF-8 不正 / OSError の各分岐は本タスクの対象外。触らない。

### S-6. CLI 側レンダラ

`cli.py` に単一のレンダラを置く。

```python
def _render_diagnostic(error: BaseException) -> str:
    diagnostic = getattr(error, "diagnostic", None)
    if diagnostic is None:
        return ""
    fields = [...]  # None でないフィールドのみ、固定順で
    return ("; " + ", ".join(fields)) if fields else ""
```

- フィールド順は固定: `exit_code`, `stdout_bytes`, `stderr_bytes`, `stdout_subtype`, `api_error_status`
- `observed_subtype` は出力キー名 `stdout_subtype` としてレンダリングする（`_invocation_failure_metadata()` の既存キー名に合わせる）
- `None` のフィールドは出力しない
- **`str(error)` / `error.args` を参照してはならない**

reviewer 系のすべての except 節（`ClaudeExecutableNotFound`, `ClaudeAuthenticationError`, `ClaudeCapabilityError`, `UnsupportedReviewerPlatform`, `ClaudeInvocationError`, `ReviewerInterruptedError`, 汎用 `ReviewerError`）で、固定文言に `_render_diagnostic(error)` を連結する。

出力例:

```
agent-review: reviewer invocation failed; exit_code=1, stdout_bytes=0, stderr_bytes=142
agent-review: Claude Code request failed (HTTP 429); exit_code=1, stdout_bytes=318, stderr_bytes=0
agent-review: Claude Code authentication failed; exit_code=1, stdout_bytes=0, stderr_bytes=88
```

### S-7. README 更新

exit code 表の `4` の行を、実際に出力されるフィールド名（`exit_code`, `stdout_bytes`, `stderr_bytes`, `stdout_subtype`, `api_error_status`）を列挙する記述に改める。前回追記した「既知の error subtype と HTTP status だけ」という記述は現状と合わなくなるため置き換える。

---

## TDD

テストを先に書き、失敗を確認してから実装する。

### T-1. 既存テストの更新（削除・緩和は禁止）

以下は `assertEqual` で stderr の完全一致を要求しているため、期待文字列の更新が必要になる。**`assertEqual` を `assertIn` に緩めてはならない。** 完全一致のまま期待値を書き換えること。

- `test_reported_runtime_failure_uses_only_safe_structured_diagnostic`
- `test_reported_api_status_is_visible_without_known_subtype`
- `test_reviewer_failures_have_type_specific_content_free_diagnostics`

`diagnostic` を渡していない構築では出力が現行のまま（末尾の追加なし）であることも、あわせて検証すること。

### T-2. `tests/test_cli.py` 追加

- `diagnostic=ProcessDiagnostic(exit_code=1, stdout_bytes=0, stderr_bytes=142)` かつ `reported_subtype=None`, `api_error_status=None` の `ClaudeInvocationError` で、stderr が `agent-review: reviewer invocation failed; exit_code=1, stdout_bytes=0, stderr_bytes=142\n` と完全一致すること
- 同ケースで exit code が 4、stdout が空文字であること
- message 本体に `PRIVATE` / `/secret/path` / `TOKEN-123` を入れても stderr に現れないこと
- `ClaudeAuthenticationError` に `diagnostic` を付けた場合も同様に連結されること
- `diagnostic` が `None` の場合、末尾に `;` が付かないこと

### T-3. `tests/test_reviewer.py` 追加

- `review()` の非zero終了で `error.diagnostic.exit_code` / `.stdout_bytes` / `.stderr_bytes` が実バイト数と一致すること
- `observed_subtype`: 未知だが正規表現に適合する値（例 `error_rate_limited`）が保持されること
- `observed_subtype`: 大文字・改行・先頭数字・65文字以上・非文字列がすべて `None` に落ちること
- `reported_subtype`: 既知4種以外では `None` のままであること（回帰防止）
- `_run_probe()` の非zero終了で、送出される例外の `diagnostic.stderr_bytes` が実バイト数と一致すること
- `_run_probe()` 成功時の `CompletedProcess.stderr` が `""` のままであること（回帰防止）

### T-4. 全体

`python3 -m unittest discover -s tests -t .` が全件成功すること。現状は 300 件成功している。

---

## 制約

1. **`str(error)` / `error.args` / `repr(error)` を CLI 出力に到達させてはならない。** CLI が読んでよいのは `ProcessDiagnostic` の型付きフィールドのみ。
2. Claude Code の stdout / stderr の**本文**をいかなる経路でも出力しない。バイト数と S-4 でサニタイズ済みの識別子のみ。
3. exit code の割り当てを変更しない。reviewer 系はすべて 4。
4. 既存の例外クラス階層を変更しない。属性の追加のみ。
5. `ClaudeInvocationError` を位置引数1個で構築する既存呼び出しを壊さない。新規パラメータはすべて keyword-only かつ既定値付き。
6. 新規の外部依存を追加しない。
7. 環境変数によるデバッグモードを追加しない。安全境界に条件分岐を持ち込まない。
8. `review()` の局所変数クリアは `workflow.run_review()` のフレーム（`brief`, `diff`, `snapshot` を保持）までは保護しない。この非対称性を解消する変更は本タスクに含めないが、`review()` 内に1行のコメントとして限界を明記すること。実際より広い保護があると誤読させないため。
9. `_strict_json_loads()` の except タプルは機能的に維持する。`json.JSONDecodeError` / `UnicodeError` / `_DuplicateJSONKey` / `_InvalidJSONConstant` はいずれも `ValueError` の派生であり列挙が冗長になっているため、意図が読める形に整理し、`ValueError` と `RecursionError` を捕捉する理由（巨大整数リテラル、深いネスト）をコメントで残すこと。**捕捉範囲を狭めてはならない。**

---

## 受け入れ基準

- [ ] `api_error_status` を持たない reviewer 失敗で、CLI stderr に `exit_code` / `stdout_bytes` / `stderr_bytes` が出力される
- [ ] 未知 subtype が `stdout_subtype=<値>` として CLI stderr に到達する
- [ ] 正規表現に適合しない subtype は出力に載らない
- [ ] `_run_probe()` の非zero終了でも同じ3フィールドが出力される
- [ ] 例外 message 本体（`PRIVATE` を含む文字列）がいかなるケースでも stderr に現れない
- [ ] `diagnostic` が `None` の場合の出力が現行と完全一致する
- [ ] reviewer 系エラーの exit code がすべて 4 のまま
- [ ] `_strict_json_loads()` が巨大整数リテラルと深いネストで例外を漏らさない（回帰防止テストが緑）
- [ ] `python3 -m unittest discover -s tests -t .` が全件成功
- [ ] `build_claude_command()`, `workflow.py`, `snapshot.py`, `artifact.py`, `git_context.py`, `prompt.py` に差分がない
- [ ] README の exit code 表 `4` 行が実際の出力フィールドと一致する

---

## 完了後に人間側で行う検証（Codex は実施不要）

実 smoke を再実行し、CLI stderr の `stdout_bytes` を読む。

| 観測 | 解釈 | 次の一手 |
|---|---|---|
| `stdout_bytes=0` | Claude Code が JSON を出す前に終了。フラグ拒否か cwd 権限 | `lock_read_only()` を一時的に無効化して再現するか確認 |
| `stdout_bytes>0` かつ `api_error_status` あり | API 側の失敗 | 401=認証、429=利用上限、400=request rejection |
| `stdout_bytes>0` かつ `stdout_subtype` のみ | モデル側の失敗 | subtype 名で判別 |
