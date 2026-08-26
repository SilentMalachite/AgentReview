# AgentReview

> **One agent writes. Another reviews. The first verifies.**
> 書くのは 1 つのエージェント。レビューするのはもう 1 つ。検証するのは書いた側。

[English](README.md) | **日本語**

この文書は [README.md](README.md) の翻訳です。英語版が正本であり、内容が食い違う場合は英語版が優先します。

AgentReview は、変更を独立した reviewer（Claude Code または Grok Build）に渡して読み取り専用の snapshot 上でレビューさせ、修正を適用する前に主エージェント自身がすべての finding を検証する skill です。AgentReview は単なる CLI であり、主エージェントを識別も制御もしません。したがってシェルコマンドを実行できるコーディングエージェントであれば、どれからでも駆動できます。文書化済みの統合は Codex です。

## これは何をするものか

コーディングエージェントは自分の変更を自己レビューできますが、実装中に置いた前提をそのまま
引き継いでしまいます。別モデルの視点を入れると、正しさの欠陥、仕様との齟齬、リグレッション、
抜けたエッジケース、アーキテクチャ違反、セキュリティ問題、テスト不足が見つかります。

一方で、外部 AI のレビューは誤検知と主観的な提案も生みます。そこで AgentReview は 2 段構えに
します。**レビューを出すのは reviewer、正しさを決めるのは主エージェント** です。

処理は 3 段階です。

1. **主エージェントがレビューを依頼する** — レビュー範囲（`--range` と `--path`）と深さ
   （`quick` / `milestone` / `deep`）を決めて `scripts/agent-review` を実行します
2. **Claude Code が読み取り専用でレビューする** — 元リポジトリではなく一時 snapshot に対し、
   `Read` / `Glob` / `Grep` だけを許可した固定条件で起動し、severity と根拠を持つ finding を
   structured output で返します
3. **主エージェントが各 finding を独立検証する** — `verify` で finding ごとに `VALID` /
   `PARTIALLY_VALID` / `INVALID` を記録し、確認できた最小範囲だけを修正します。全 finding の
   検証と必須 validation が終わって初めて `finalize` できます

reviewer の finding は助言であって証拠ではありません。severity や提案そのものを根拠に
変更してはいけません。AgentReview は reviewer を権威にするための道具ではなく、独立した
視点を導入しつつ、最終的な技術判断をプロジェクトの仕様とテストに基づいて主エージェントに
残すための道具です。

### 何が出てくるか

対象リポジトリの `.agent-review/reviews/` に、同じ basename の JSON と Markdown が作られます。
JSON が唯一の正本で、finding、その検証記録、レビュー範囲の coverage（実際にレビューした path、
除外した path とその理由）、validation の実行記録が残ります。Markdown は同じ内容の人間向け
派生物です。

### 何をしないか

元リポジトリは変更しません。finding の自動採用も auto-fix も行いません。他 provider や複数
model の consensus、GUI、web service もありません。詳細は「v0.1 の制約」を参照してください。

## 前提

- POSIX 環境（macOS / Linux）。snapshot は `O_NOFOLLOW`、`O_DIRECTORY`、`os.supports_dir_fd` を必須とするため、Windows では materialize 前に fail closed します
- Python 3.11 以上
- 外部 Python パッケージへの依存なし（標準ライブラリのみ）
- Git
- ローカルに配置され、`PATH` から実行できる Claude Code CLI
- `claude auth status --json` が `loggedIn: true` を返す認証済み環境
- 任意: ローカルに配置され、`PATH` から実行できる Grok Build CLI（`grok`）と、その認証済み
  環境。`--reviewer grok` を使う場合にのみ必要

## インストール

AgentReview は Python 標準ライブラリだけで動作します。`pip install` は不要で、リポジトリ一式を
skill ディレクトリへ置くだけです。事前に「前提」の各項目を満たしていることを確認してください。

### 1. 配置する

skill ディレクトリへ直接 clone するのが最も簡単です。

```bash
# 個人用: すべてのリポジトリから使う
mkdir -p "$HOME/.agents/skills"
git clone https://github.com/SilentMalachite/AgentReview.git \
  "$HOME/.agents/skills/agent-review"

# リポジトリ用: 特定のリポジトリでだけ使う
mkdir -p "$REPO_ROOT/.agents/skills"
git clone https://github.com/SilentMalachite/AgentReview.git \
  "$REPO_ROOT/.agents/skills/agent-review"
```

すでに手元へ clone してある場合は symlink でも動作します。ランチャーは
`Path(__file__).resolve()` で実体を解決します。

```bash
ln -s /absolute/path/to/AgentReview "$HOME/.agents/skills/agent-review"
```

clone や symlink ではなくファイルをコピーして配置する場合は、次の 4 つをすべて含めてください。
`agent_review/` は実装本体です。これが欠けるとランチャーは
`ModuleNotFoundError: No module named 'agent_review'` で起動しません。

| 必要なもの | 内容 |
| --- | --- |
| `agent_review/` | 実装本体（Python パッケージ） |
| `scripts/` | ランチャー `scripts/agent-review` |
| `SKILL.md` | エージェントが読む skill 定義 |
| `references/` | `SKILL.md` から参照する finding 検証手順 |

### 2. 動作を確認する

```bash
"$HOME/.agents/skills/agent-review/scripts/agent-review" --help
```

`usage: agent-review [-h] {quick,milestone,deep,verify,finalize} ...` が表示されれば配置は
成功です。あわせて reviewer 側の前提も確認します。

```bash
claude --version
claude auth status --json
```

### 3. コーディングエージェントから利用する

Codex では `$agent-review` と指定します。skill が表示されない場合は Codex を再起動して
ください。他のコーディングエージェントは各々の方法で skill を呼び出します。AgentReview 自体は
エージェント非依存で、すべて `scripts/agent-review` 経由で駆動します。

### 更新する

```bash
git -C "$HOME/.agents/skills/agent-review" pull
```

コピーで配置した場合は、上表の 4 つを再度コピーし直してください。

### 削除する

```bash
rm -rf "$HOME/.agents/skills/agent-review"
```

対象リポジトリに作られた成果物 `.agent-review/` は skill の削除では消えません。不要なら
個別に削除してください。

### 実行時のパス指定

実行前に、skill とレビュー対象を別々の絶対パスとして解決します。ランチャーをレビュー対象
リポジトリや現在の作業ディレクトリから組み立てず、対象側に同名の `scripts/agent-review` が
あっても実行しないでください。

```bash
export AGENT_REVIEW_SKILL_DIR="$HOME/.agents/skills/agent-review"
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

### reviewer backend を選ぶ

各レビューコマンドは `--reviewer {claude,grok}` を受け付けます。既定は `claude` なので、
`--reviewer` を指定しない既存の呼び出しはこれまでどおり Claude Code を使い続けます。

```bash
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range main..HEAD \
  --reviewer grok
```

**reviewer backend 間の自動フォールバックはありません。** 選択した reviewer が使えない、
未認証、または AgentReview が要求する安全 capability を証明できない場合、コマンドは
別 backend を黙って試すことなく明示エラーで停止します。別の backend を使いたい場合は、
`--reviewer` の値を変えて再実行してください。Grok の fail-closed preflight が何を証明し、
何を証明しないかは、下記「Grok Build の安全モデル」を参照してください。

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

さらに `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` と `CLAUDE_CODE_SKIP_PROMPT_HISTORY=1` を設定します。子プロセスへ渡す環境は allowlist に限定します。基本セットは `PATH`、`HOME`、`USER`、`LOGNAME`、`SHELL`、`TMPDIR`、`TERM`、`TZ`、`LANG`、`LC_*`、プロキシ設定（`HTTP_PROXY`／`HTTPS_PROXY`／`NO_PROXY` と小文字版）、TLS 信頼ストア（`NODE_EXTRA_CA_CERTS`、`SSL_CERT_FILE`、`SSL_CERT_DIR`）、`ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN` です。加えて Claude Code が Bedrock／Vertex 経由で認証できるよう `CLAUDE_CODE_USE_BEDROCK`、`AWS_*`（認証情報・リージョン・プロファイル系）、`CLAUDE_CODE_USE_VERTEX`、`ANTHROPIC_VERTEX_PROJECT_ID`、`CLOUD_ML_REGION`、`GOOGLE_APPLICATION_CREDENTIALS` を転送します。`CLAUDE_CONFIG_DIR` と `XDG_CONFIG_HOME` は意図的に転送せず、reviewer が利用者の設定ディレクトリから汚染された設定を読み込まないようにします。

`ANTHROPIC_BASE_URL` が設定されている場合は、意図しない endpoint 差し替えを防ぐため起動を拒否します。正当な社内 gateway などを使う場合に限り、`AGENT_REVIEW_ALLOW_CUSTOM_ENDPOINT=1` を設定して明示的に承認してください。

`.env`、`.env.local`、`production.env`、`staging.env.local`、秘密鍵の一般的な名前・拡張子、credentials/secrets 名、`.ssh`、`.aws`、`.gnupg` など、既知の秘密 path は snapshot と review diff から除外します。明示 context が秘密 path に一致する場合は拒否します。これは内容ベースの万能な秘密検出ではないため、独自名の機密ファイルを review scope や context に含めないでください。

symlink は snapshot で追跡も追従もしません。review scope または context 内に symlink がある場合は、安全のため明示エラーで停止します。

この読み取り専用境界は、AgentReview が Claude Code に許可する tool と一時 snapshot によって構成されます。AgentReview は、Claude Code プロセスに対して OS 全体のファイルや機密情報へのアクセスを遮断する sandbox 製品ではありません。

起動前に Claude Code の version、`--help` に現れる必須 safety flags、認証状態を確認します。Claude Code CLI の flags は変化し得るため、必要 capability を確認できない環境では、権限を緩めず fail closed します。v0.1 の process-group、snapshot、成果物保全に必要なプラットフォーム機能を確認できない場合も同様です。

## Grok Build の安全モデル

`--reviewer grok` を指定すると、Grok Build は Claude Code と同一の読み取り専用 snapshot を
レビューします。除外規則、レビュー前後の元 working tree の fingerprint 照合、provider-neutral
な finding 検証はすべて共通です。reviewer snapshot は、既存の `.claude/`、`.codex/`、
`.agents/` の除外に加えて、どちらの reviewer を使う場合でも `.grok/` と `.cursor/` の
実行設定を除外します。

Grok Build は、利用者のマシンのグローバル設定、skill、plugin、hook、MCP server を発見できない
よう、専用の隔離された home directory から起動します。AgentReview はレビューのたびに Grok
自身の configuration report を検査してこれを証明し、それらのソースがすべて空であると証明
できない限り起動を拒否します。レビュー自体は、tool 実行やファイル編集ができない状態で
実行されます。これは、snapshot 外のファイルを読ませようとする probe を Grok が拒否したことで
実測により確認済みです。この安全モデルが依拠する具体的な CLI flag は、導入されている Grok
Build のバージョンに属し、リリースごとに変わり得るため、AgentReview が公開する文書化された
interface としてではなく、内部実装の詳細として扱います。

次の 2 点の制約は、暗黙にせずここに明記します。

- Grok Build には、Claude Code の `claude auth status --json` に相当する機械可読な認証状態
  確認がありません。認証切れや取り消し済みの credential は preflight では検出できず、実際に
  レビューを試みた時点でのみエラーとして表面化します。
- Grok は自身の bundled skill と agent を同梱しています。これらは利用者のマシンやレビュー
  対象のコードではなく Grok Build のベンダー配布物に由来するため、AgentReview はこれらを
  無効化できず、isolation check でも空であることを要求しません（できません）。

起動前には、導入済み `grok` CLI の version、この安全モデルが依拠する capability を `--help`
が文書化していること、上記の configuration isolation check が通ることも確認します。Claude
Code と同様、必要 capability を確認できない場合は、それらのチェックを緩めるのではなく
fail closed します。

## 成果物、検証、確定

既定では対象リポジトリの `.agent-review/reviews/` に、同じ basename の JSON と Markdown を作成します。成功時の標準出力は、既定では `json_path`、`markdown_path`、`run_id`、`generation`、`status` を含む JSON です。成果物の `coverage` には requested paths、実際に reviewer へ渡した reviewed paths、除外した path と理由が記録されます。安全フィルタ後に reviewed paths が空なら reviewer 起動前に停止し、成功成果物は作りません。

`quick`、`milestone`、`deep`、`verify`、`finalize` は `--format {json,md}` を受け付けます。これは成功時の標準出力を選ぶものです。既定は `json` です。`--format md` は成果物 `.md` と一字一句同じ内容を出力し、そのあとに JSON と Markdown の path を持つ `## Artifact` 節を付けます。したがって上記 5 つの値はどちらの形式にも含まれます。人が端末で読む場合は `md` を使い、skill のパイプラインでは既定のままにしてください。skill は JSON から `json_path` を読み取ります（[SKILL.md](SKILL.md) 手順 6）。既存の失敗はいずれも影響を受けません。標準出力は空のままで、stderr の文言、`reason=` slug、exit code はどちらの形式でも同一です。`md` にだけある結果が 1 つあり、次に説明します。

JSON summary は構造上つねに ASCII ですが、Markdown rendering はそうではありません。reviewer の文章とリポジトリの path をそのまま含むためです。stdout の encoding がそれらを表現できない場合（`LC_ALL=C` や `PYTHONIOENCODING=ascii`）、`--format md` は標準出力に何も書かず、成果物を指す `recovery_json` を付けて exit `9` で終了します。失敗したのは表示だけです。成果物はディスク上にあり最新で、`verify` と `finalize` では標準出力を書く前に新しい generation が確定済みです。コマンドを繰り返さずその成果物を読み、表示可能な summary が必要なら既定の `--format json` か UTF-8 locale で再実行してください。

JSON が唯一の正本です。Markdown は同じ generation の人間向け派生物で、JSON の初期 generation は `1`、各 `verify` と `finalize` で増加します。Markdown が欠落または JSON と不一致なら、次に JSON を読み込む `verify` または `finalize` が正本から再 render します。

レビュー後、標準出力の実際の絶対 `json_path` を使い、finding を一件ずつ検証します。reviewer の finding は助言であり、severity や提案自体は証拠ではありません。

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
| `3` | Git repository、range、path、Git preflight、空 review scope のエラー | 対象が Git worktree であること、revision と path を確認します。未解決 merge conflict は解消してください。全 path が除外された場合は、表示された除外理由を確認して review range/path を選び直します。 |
| `4` | Claude Code の検出、認証、capability、起動、timeout、interrupt、platform のエラー | `claude --version`、`claude --help`、`claude auth status --json` と実行環境を確認します。process が終了した失敗では、安全な診断フィールド `exit_code`、`stdout_bytes`、`stderr_bytes`、`stdout_subtype`、`api_error_status` を取得できたものだけ表示します。必須 safety capability は迂回しません。 |
| `5` | reviewer の structured output が不正 | 元ツリーが不変であることを保ったまま、Claude Code の structured output capability を確認して再実行します。 |
| `6` | snapshot、fingerprint、artifact path/durability などの safety invariant 違反。通常の safety invariant エラーでは `reason` に `SnapshotError`、`SensitiveContextError`、`InvalidContextPathError`、`UnsupportedScopedFileError`、`SnapshotCleanupError`、`SnapshotPreparationError`、`PostReviewFingerprintError`、`WorkingScopeVerificationError`、`WorkingTreeChangedError`、`ArtifactSafetyError` のいずれかを表示します。`WorkingTreeChangedError` では、安全に確認できた場合だけ `changed=status,unstaged` のように変化した構成要素を表示します。 | symlink、元ツリー変化、安全な出力先、必要 platform capability を確認し、原因を除くまで停止します。 |
| `7` | artifact、verification、Markdown 同期 gate のエラー。通常の artifact gate エラーでは `reason` に `ArtifactError`、`ArtifactExistsError`、`ArtifactFormatError`、`ArtifactConflictError`、`ArtifactCompleteError`、`UnknownFindingError`、`AlreadyVerifiedError`、`VerificationIncompleteError`、`InvalidVerdictError`、`InvalidActionError`、`PendingVerificationError`、`InvalidValidationError` のいずれかを表示します。 | finding ID、未検証状態、`INVALID` の `NO_CHANGE`、JSON/Markdown pair を確認します。 |
| `8` | validation が `FAIL` | 失敗は JSON に記録済みです。原因を修正し、必須 validation を完了するまで完了扱いにしません。 |
| `9` | `--format md` の rendering を stdout の encoding が表現できない | 失敗したのは summary の表示だけです。コマンド自体は完了しており、`recovery_json` が指す成果物は最新です。標準出力は部分書き込みではなく空のままです。コマンドを繰り返さずその成果物を読み、表示可能な summary が必要なら既定の `--format json` か UTF-8 locale で再実行します。 |

stderr に `recovery_json` がある場合、その JSON は書き込み済みの可能性がある正本候補です。削除や手編集をせず、まず generation、finding の検証状態、validation 状態を確認してください。次の適切な `verify` または `finalize` でその絶対 JSON path を指定すると、読み込み時に欠落・不一致の Markdown を再 render します。失敗した更新が JSON へ反映済みの場合があるため、同じ更新を確認なしに繰り返さないでください。

exit `9` だけは、その JSON が「候補」ではありません。更新は完了しており、成果物が正本です。表示できなかったのは summary だけなので、それを読んで先に進んでください。コマンドを繰り返すと already verified / already complete で失敗します。

exit code `4` と `5` は、選択した `--reviewer` によらず同じ形で報告されます。Grok Build の
discovery、認証、capability、起動、timeout、interrupt、platform、structured output の失敗は、
Claude Code の同種の失敗と同じ code、同じ安全な診断フィールドで報告されます。

性質の異なる複数の拒否が 1 つの exit code と 1 つの固定文を共有するため、reviewer の失敗では
どの段階が拒否したかを示す content-free な `reason=` slug も表示します。
`reviewer safety capabilities are unavailable` の背後にある、対処がまったく異なる 2 つの
ケースは、これで区別します。

| `reason=` | 実際に起きたこと | 対処 |
| --- | --- | --- |
| `missing-capabilities` | インストール済み reviewer CLI の `--help` に、safety contract が要求する flag が記載されていません。 | reviewer CLI を更新または再インストールし、`grok --help` を確認します。 |
| `version-probe-failed`、`help-probe-failed`、`home-scope-probe-failed`、`project-scope-probe-failed` | preflight probe が正常に完了しませんでした（非ゼロ終了、timeout、利用不能な出力）。併記される `exit_code` を確認します。 | 同じ環境で CLI を手動実行して確認します。 |
| `home-scope-config-<field>` | このマシン側の設定が `HOME` 隔離を通過しました（例 `home-scope-config-hooks`）。 | マシン自身の reviewer 設定を調査し、原因を把握するまで再実行しません。 |
| `project-scope-config-<field>` | snapshot 自体が reviewer に読み込ませる設定を持っています（例: 仕込まれた `AGENTS.md` による `project-scope-config-projectinstructions`）。**レビュー対象コードが自らの reviewer を設定しようとしている、として扱ってください。** | 再実行前に対象ブランチを検査します。prompt がディスクに書かれる前、model が呼ばれる前に拒否されています。 |
| `home-scope-absent-<field>`、`project-scope-absent-<field>` | 隔離の証明に必要なフィールドが report に存在しません。CLI の report 形状が変わっています。 | reviewer CLI のバージョンをサポート対象と照合します。 |
| `auth-probe-failed`、`auth-probe-empty-model-listing` | `reviewer authentication probe failed` として報告されます。Grok Build ではこの probe がトークン有効性を検証できないため、認証情報が不正である証拠にはなりません。 | まずネットワークと CLI の健全性を、次に認証情報を確認します。 |
| `output-stop-reason-not-end-turn` | exit `5`。reviewer が turn の完了を報告せずに停止したため、応答を拒否しました。出力破損や非 JSON 応答（`output-not-unambiguous-json`）とは別の障害です。 | 併記される `stdout_subtype=` があれば、お使いの Grok Build のドキュメントで意味を確認してください。turn 枯渇（`--max-turns 8`）は原因の 1 つですが、拒否や tool エラーの可能性もあります。 |

複数フィールドが漏れた場合、slug は `+` で連結して同時に表示されます。slug の語彙は
AgentReview 自身が持つ固定のものであり、表示前に CLI が再検証するため、ファイル内容、パス、
件数、reviewer の出力を運ぶことはありません。

`stdout_subtype=` は性質が異なるため、その前提で読んでください。`reason=` と違い、これは
**reviewer CLI が選んだ値**であり、bare な小文字識別子である場合にのみそのまま通過させます。
AgentReview は Grok Build の `stopReason` の語彙を把握していません（実応答に対して測定できて
いるのは `"end_turn"` のみです）。したがって値の意味を検証も対応づけもしません。診断結果では
なく、調べるための手がかりとして扱ってください。Claude Code の失敗で表示される
`stdout_subtype=` も同様です。

## v0.1 の制約

- reviewer はローカル Claude Code のみです。
- 他 provider、複数 model の consensus、GUI、web service はありません。
- finding の自動採用や auto-fix は行いません。主エージェントが各 finding を独立検証し、確認できた最小範囲だけを修正します。
- 安全な Claude Code 起動、POSIX process-group 制御、snapshot、成果物書き込みに必要な capability が揃わない環境では fail closed します。
- v0.2 以降、`--reviewer grok` で第 2 の reviewer backend である Grok Build が使えます。上記の
  各項目は既定の `claude` reviewer について述べたものです。Grok Build には固有の追加制約が
  あり、正直に文書化しています — 上記「Grok Build の安全モデル」を参照してください。複数
  model の consensus は依然としてなく、2 つの backend 間の自動フォールバックもありません。

## プロジェクトドキュメント

- [コントリビューション](CONTRIBUTING.ja.md) — 開発環境、作業手順、テスト
- [行動規範](CODE_OF_CONDUCT.ja.md) — コミュニティの基準
- [セキュリティポリシー](SECURITY.ja.md) — サポート対象バージョンと報告手段の制約
- [サポート](SUPPORT.ja.md) — 助けを得る場所
- [変更履歴](CHANGELOG.ja.md) — 変更の記録
- [ライセンス](LICENSE) — Apache License 2.0（[日本語の補足](LICENSE.ja.md)）
- [仕様](SPEC.md) — 仕様（英語、v0.1 と v0.2 の Grok Build reviewer を含む）

## 公式資料

- [Build skills — OpenAI](https://learn.chatgpt.com/docs/build-skills)
- [CLI reference — Anthropic](https://code.claude.com/docs/en/cli-usage)
- [Structured outputs — Anthropic](https://code.claude.com/docs/en/agent-sdk/structured-outputs)
