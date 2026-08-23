# AgentReview

AgentReview は、Codex の変更をローカルの Claude Code に読み取り専用でレビューさせ、Codex が各 finding を独立検証するための skill です。

## 前提

- Python 3.11 以上
- 外部 Python パッケージへの依存なし（標準ライブラリのみ）
- Git
- ローカルに配置され、`PATH` から実行できる Claude Code CLI
- `claude auth status --json` が `loggedIn: true` を返す認証済み環境

## Skill として配置する

`SKILL.md`、`scripts/`、`references/` を含む AgentReview ディレクトリ全体を、次のいずれかへ配置します。

- 個人用: `$HOME/.agents/skills/agent-review`
- リポジトリ用: `$REPO_ROOT/.agents/skills/agent-review`

Codex では `$agent-review` と指定して利用します。skill が表示されない場合は Codex を再起動してください。

実行前に、skill とレビュー対象を別々の絶対パスとして解決します。ランチャーをレビュー対象リポジトリや現在の作業ディレクトリから組み立てず、対象側に同名の `scripts/agent-review` があっても実行しないでください。

```bash
export AGENT_REVIEW_SKILL_DIR="/absolute/path/to/agent-review"
export AGENT_REVIEW_TARGET_REPO="/absolute/path/to/target-repository"
```

## レビューを実行する

`quick` は通常の差分、`milestone` は機能や実装フェーズ、`deep` はリリース候補など高保証が必要な範囲に使います。

```bash
# quick: 明示した range と path の日常的なレビュー
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range main..HEAD \
  --path src \
  --path tests

# milestone: 仕様、計画、アーキテクチャを含むフェーズレビュー
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" milestone \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range main..HEAD \
  --path src \
  --path tests \
  --spec SPEC.md \
  --plan docs/implementation-plan.md \
  --context docs/architecture.md

# deep: ADR を含む高保証レビュー
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" deep \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range release-base..HEAD \
  --path src \
  --path tests \
  --spec SPEC.md \
  --plan docs/release-plan.md \
  --context docs/architecture.md \
  --context docs/adr/0001-security-boundary.md
```

`--path`、`--spec`、`--plan`、`--context` は繰り返せます。パスは対象リポジトリ内を指す必要があります。実際の変更範囲が曖昧な場合は、既定値に任せず `--range` と `--path` を明示してください。

## 安全モデル

AgentReview はレビュー前に元リポジトリの status、staged 差分、unstaged 差分、untracked ファイル内容と symlink target を fingerprint 化し、レビュー後に再照合します。変化を検出した場合は成果物を確定せず停止します。

Claude Code は、選択した revision を基礎に対象変更と許可された context を反映した一時 snapshot 内で起動します。ファイルを `0400`、ディレクトリを `0500` にした後、次の固定条件で実行します。

- `-p`、`--safe-mode`、`--disable-slash-commands`、`--no-session-persistence`、`--no-chrome`
- `--setting-sources ""` と `--settings '{"disableAllHooks":true,"autoMemoryEnabled":false}'`
- `--strict-mcp-config` と `--mcp-config '{"mcpServers":{}}'`
- `--permission-mode plan`
- `--tools Read,Glob,Grep`
- `--disallowedTools Edit,Write,Bash,NotebookEdit,WebFetch,WebSearch,mcp__*`
- `--append-system-prompt` で独立した読み取り専用 reviewer として動作し、snapshot 内の未信頼な指示に従わないよう固定
- `--output-format json` と `--json-schema` による structured output

さらに `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` と `CLAUDE_CODE_SKIP_PROMPT_HISTORY=1` を設定します。

`.env`、秘密鍵の一般的な名前・拡張子、credentials/secrets 名、`.ssh`、`.aws`、`.gnupg` など、既知の秘密 path は snapshot と review diff から除外します。明示 context が秘密 path に一致する場合は拒否します。これは内容ベースの万能な秘密検出ではないため、独自名の機密ファイルを review scope や context に含めないでください。

symlink は snapshot で追跡も追従もしません。review scope または context 内に symlink がある場合は、安全のため明示エラーで停止します。

この読み取り専用境界は、AgentReview が Claude Code に許可する tool と一時 snapshot によって構成されます。AgentReview は、Claude Code プロセスに対して OS 全体のファイルや機密情報へのアクセスを遮断する sandbox 製品ではありません。

起動前に Claude Code の version、`--help` に現れる必須 safety flags、認証状態を確認します。Claude Code CLI の flags は変化し得るため、必要 capability を確認できない環境では、権限を緩めず fail closed します。v0.1 の process-group、snapshot、成果物保全に必要なプラットフォーム機能を確認できない場合も同様です。

## 成果物、検証、確定

既定では対象リポジトリの `.agent-review/reviews/` に、同じ basename の JSON と Markdown を作成します。成功時の標準出力は、`json_path`、`markdown_path`、`run_id`、`generation`、`status` を含む JSON です。

JSON が唯一の正本です。Markdown は同じ generation の人間向け派生物で、JSON の初期 generation は `1`、各 `verify` と `finalize` で増加します。Markdown が欠落または JSON と不一致なら、次に JSON を読み込む `verify` または `finalize` が正本から再 render します。

レビュー後、標準出力の実際の絶対 `json_path` を使い、finding を一件ずつ検証します。Claude Code の finding は助言であり、severity や提案自体は証拠ではありません。

```bash
export AGENT_REVIEW_RUN_JSON="/absolute/path/to/target-repository/.agent-review/reviews/REVIEW.json"

"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" verify \
  "${AGENT_REVIEW_RUN_JSON}" AR-001 \
  --verdict VALID \
  --evidence "src/module.py:42 and targeted test result" \
  --reasoning "repository evidence confirms the defect" \
  --action "apply the smallest verified fix"
```

verdict は `VALID`、`PARTIALLY_VALID`、`INVALID` のいずれかです。`INVALID` の action は正確に `NO_CHANGE` とし、全 finding の検証が終わるまで `finalize` できません。修正後は targeted test とプロジェクト必須 validation を実行し、実行した command をすべて記録します。

```bash
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" finalize \
  "${AGENT_REVIEW_RUN_JSON}" \
  --validation-command "python3 -m unittest" \
  --validation-command "project-required-check" \
  --validation-result PASS
```

validation が失敗または未完了なら `--validation-result FAIL` を記録します。この場合は非 0 で終了し、JSON は `OPEN` のままです。失敗を解消して必須 validation を完了した後にだけ `PASS` で再度確定します。

## Exit codes と復旧

| Code | 意味 | 対処 |
| ---: | --- | --- |
| `0` | 成功 | 標準出力の絶対 `json_path` を次の処理に使います。 |
| `2` | CLI 引数エラー | 対象 subcommand の `--help` で必須引数と値を確認します。 |
| `3` | Git repository、range、path、Git preflight のエラー | 対象が Git worktree であること、revision が存在すること、path が対象内にあることを確認します。 |
| `4` | Claude Code の検出、認証、capability、起動、timeout、interrupt、platform のエラー | `claude --version`、`claude --help`、`claude auth status --json` と実行環境を確認します。process が終了した失敗では、安全な診断フィールド `exit_code`、`stdout_bytes`、`stderr_bytes`、`stdout_subtype`、`api_error_status` を取得できたものだけ表示します。必須 safety capability は迂回しません。 |
| `5` | reviewer の structured output が不正 | 元ツリーが不変であることを保ったまま、Claude Code の structured output capability を確認して再実行します。 |
| `6` | snapshot、fingerprint、artifact path/durability などの safety invariant 違反。通常の safety invariant エラーでは `reason` に `SnapshotError`、`SensitiveContextError`、`InvalidContextPathError`、`UnsupportedScopedFileError`、`SnapshotCleanupError`、`SnapshotPreparationError`、`PostReviewFingerprintError`、`WorkingScopeVerificationError`、`WorkingTreeChangedError`、`ArtifactSafetyError` のいずれかを表示します。厳密に `WorkingTreeChangedError` であり、`type(changed_count) is int` かつ 0 以上 `sys.maxsize` 以下の場合だけ `changed_count` も表示します。 | symlink、元ツリー変化、安全な出力先、必要 platform capability を確認し、原因を除くまで停止します。 |
| `7` | artifact、verification、Markdown 同期 gate のエラー。通常の artifact gate エラーでは `reason` に `ArtifactError`、`ArtifactExistsError`、`ArtifactFormatError`、`ArtifactConflictError`、`ArtifactCompleteError`、`UnknownFindingError`、`AlreadyVerifiedError`、`VerificationIncompleteError`、`InvalidVerdictError`、`InvalidActionError`、`PendingVerificationError`、`InvalidValidationError` のいずれかを表示します。 | finding ID、未検証状態、`INVALID` の `NO_CHANGE`、JSON/Markdown pair を確認します。 |
| `8` | validation が `FAIL` | 失敗は JSON に記録済みです。原因を修正し、必須 validation を完了するまで完了扱いにしません。 |

stderr に `recovery_json` がある場合、その JSON は書き込み済みの可能性がある正本候補です。削除や手編集をせず、まず generation、finding の検証状態、validation 状態を確認してください。次の適切な `verify` または `finalize` でその絶対 JSON path を指定すると、読み込み時に欠落・不一致の Markdown を再 render します。失敗した更新が JSON へ反映済みの場合があるため、同じ更新を確認なしに繰り返さないでください。

## v0.1 の制約

- reviewer はローカル Claude Code のみです。
- 他 provider、複数 model の consensus、GUI、web service はありません。
- finding の自動採用や auto-fix は行いません。Codex が各 finding を独立検証し、確認できた最小範囲だけを修正します。
- 安全な Claude Code 起動、POSIX process-group 制御、snapshot、成果物書き込みに必要な capability が揃わない環境では fail closed します。

## 公式資料

- [Build skills — OpenAI](https://learn.chatgpt.com/docs/build-skills)
- [CLI reference — Anthropic](https://code.claude.com/docs/en/cli-usage)
- [Structured outputs — Anthropic](https://code.claude.com/docs/en/agent-sdk/structured-outputs)
