# Changelog

[English](CHANGELOG.md) | **日本語**

この文書は [CHANGELOG.md](CHANGELOG.md) の翻訳です。英語版が正本です。

AgentReview の主要な変更を記録します。

形式は [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/) に従い、バージョニングは
[Semantic Versioning](https://semver.org/lang/ja/) に従います。

## [0.4.0] - 2026-08-26

### Added

- `quick`、`milestone`、`deep`、`verify`、`finalize` に `--format {json,md}` を追加しました。
  Markdown はもともとすべての JSON レビューの隣に成果物として生成されていました。新しいのは、
  その同じ rendering を 1 行 JSON summary の代わりに標準出力へ選べるようになった点です。
  `--format md` を指定すると、標準出力は成果物 `.md` と一字一句同じ内容に、JSON と Markdown の
  path を持つ `## Artifact` 節を続けたものになります。ファイルを開かずに端末で finding を
  読めます。既定は `json` のままでバイト単位で不変です。skill のパイプラインがそこから
  `json_path` を読み取るためです（SKILL.md 手順 6）。`--format` が変えるのは成功時の標準出力
  だけで、成果物と既存の失敗（文言、`reason=` slug、exit code）には影響しません
- exit code `9` を追加しました。`--format md` を stdout の encoding が表現できない場合に
  報告します。JSON summary は構造上つねに ASCII ですが、Markdown rendering は reviewer の文章と
  リポジトリの path をそのまま含むため、ASCII stdout（`LC_ALL=C`、`PYTHONIOENCODING=ascii`）
  では書き出せません。標準出力は部分書き込みではなく空のままとし、stderr は既存の
  `recovery_json` channel で成果物を示します。この区別がとくに効くのは `verify` と `finalize`
  です。標準出力を書く時点で新しい generation は確定済みのため、これは失敗した実行ではなく
  完了した作業の表示失敗です。コマンドを繰り返すと already verified / already complete で
  失敗します

## [0.3.0] - 2026-08-26

### Added

- reviewer の失敗に content-free な `reason=` slug を付与しました。fail-closed の拒否が
  「どの段階で拒否したか」を示します。従来どちらも
  `reviewer safety capabilities are unavailable` としか表示されなかった 2 つのケース、すなわち
  必須 flag が `--help` に無い reviewer CLI（`reason=missing-capabilities`）と、隔離を通過した
  設定を snapshot が持っている場合（`reason=project-scope-config-hooks` など、漏れたフィールド
  ごとに 1 slug、`+` 連結）を区別できます。語彙は AgentReview 自身が持つ固定のもので、表示前に
  CLI が再検証するため、ファイル内容、パス、件数、reviewer の出力を運ぶことはありません
- 拒否された Grok envelope の観測 `stopReason` を、bare な小文字識別子である場合に限り
  `stdout_subtype=` として表示します。早期停止で拒否された応答を、出力の切り捨てや非 JSON 応答
  と区別でき、CLI が報告した stop reason をそのまま併記します。AgentReview は Grok Build の
  `stopReason` の語彙を把握していないため（測定できているのは `"end_turn"` のみ）、値は解釈せず
  そのまま通します。診断結果ではなく operator のための手がかりであり、turn 枯渇は複数ある原因の
  1 つにすぎません。新たに受理される `stopReason` 値はありません（SPEC.md Sec 15.3 item 5）
- 本番の `Snapshot.lock_read_only()` で読み取り専用にした snapshot に対して
  `GrokBuildReviewer.review()` を実行するテストを追加しました。これは `workflow.py` が実際に
  reviewer へ渡す状態と一致します。従来の Grok テストはすべて書き込み可能な一時ディレクトリを
  渡していたため、いずれかの subprocess が作業ディレクトリへの書き込みを必要とする変更が
  入っても、実際の Grok レビューが全滅する一方でテストは緑のままでした
- staging された `--prompt-file` を reviewer プロセス側から検査するテストを追加しました
  （mode、所有者、link 数、内容、子プロセス自身の argument vector）。親の argv から `0600`
  契約を推測するのではなく、子プロセスで直接確認します

### Changed

- preflight がトークン有効性を検証できない backend の失敗は、
  `reviewer authentication failed` ではなく `reviewer authentication probe failed` と報告します。
  Grok Build の `grok models` probe は認証済みかどうかによらず `0` で終了するため、ここでの
  失敗は probe の失敗（非ゼロ終了、空の listing、ネットワーク障害）であり、認証情報が不正である
  証拠にはなりません。機械可読な検査を持つ Claude Code は従来の表現のままです
- `ReviewerOutputError` の失敗でも content-free な診断フィールドを表示します。exit code `5`
  では従来これらを完全に破棄していました

### Fixed

- `_isolated_home_guarded` が、隔離 HOME の context manager による body 例外の抑制要求に
  従わないようにしました。`tempfile.TemporaryDirectory` がその要求を出すことはありませんが、
  従っていた場合、失敗した `review()` が例外を送出せず workflow へ `None` を返す唯一の経路と
  なっていました。fail-closed を旨とするモジュールにおける fail-open です

## [0.2.0] - 2026-08-25

### Added

- Apache License 2.0（`LICENSE`）。あわせて、公式英語原文への非公式な案内として
  `LICENSE.ja.md` を追加
- 公開向けドキュメント `CONTRIBUTING.md`、`CODE_OF_CONDUCT.md`、`SECURITY.md`、`SUPPORT.md` と、
  それぞれの日本語訳。行動規範は Contributor Covenant 3.0 を改変したものであり、セキュリティ
  ポリシーは脆弱性報告の非公開チャネルが未整備であることを明示する
- バグ報告と機能リクエストの GitHub issue フォーム（英語・日本語）、空 issue を無効化して
  サポートとセキュリティの文書へ誘導する `config.yml`、および英語・日本語の pull request
  テンプレート
- `tests/test_github_docs.py`。標準ライブラリのみでドキュメントの契約を検証する。必須ファイル
  の存在、言語切り替えリンクの対応、ローカル Markdown リンクの解決、執筆用プレースホルダの
  不在、`LICENSE` が公式 Apache 2.0 原文の SHA-256 と一致すること、各 issue フォームの項目が
  一意で明示的な id を持つことを確認する
- `quick` / `milestone` / `deep` に `--reviewer {claude,grok}` を追加。既定は `claude` なので、
  `--reviewer` を指定しない呼び出しはこれまでどおり Claude Code を使い続ける
- fail-closed な capability 確認と configuration-isolation preflight を備えた Grok Build
  reviewer backend（`GrokBuildReviewer`）を追加。隔離した `HOME`（認証を維持するため
  `GROK_HOME` は実 Grok home に固定）、`--help` で存在を証明する必須 flag、hooks・plugins・
  marketplaces・MCP server・LSP server・project instructions・permission sources が Grok
  自身の configuration report 上ですべて空であることを毎回のレビュー前に証明する

### Changed

- 公開ドキュメントの正本言語を英語へ変更した。`README.md` と `CHANGELOG.md` が英語となり、
  従来の日本語ファイルは `README.ja.md` と `CHANGELOG.ja.md` へ移動した。各文書は対応する
  もう一方へリンクし、日本語ファイルは英語版が優先する旨を明記する
- finding 検証を provider-neutral（`validate_findings`）にし、Claude Code と Grok Build の
  両 reviewer backend で共有するようにした
- reviewer snapshot が、既存の `.claude/`、`.codex/`、`.agents/` の除外に加えて、`.grok/` と
  `.cursor/` の実行設定も除外するようにした
- reviewer backend 間の自動フォールバックは行わない。利用不可、未認証、または安全でない
  `--reviewer` の選択は、他の provider へ黙って切り替えることなく、明示エラーで fail closed
  する

## [0.1.0] - 2026-08-24

### Added

- AgentReview v0.1 の初期実装。Codex → Claude Code → Codex verification のレビュー
  ワークフロー、`agent-review` CLI（`quick` / `milestone` / `deep` / `verify` /
  `finalize`）、および
  `snapshot` / `git_context` / `reviewer` / `artifact` / `workflow` の各モジュール。
  あわせて SPEC、README、SKILL を追加 (`e0a0e87`)
- レビュースコープの `CoverageReport`。除外判断を単一の源に集約し、review brief、
  fail-closed 判定、成果物 JSON の 3 箇所へ供給する (`ca3dd2d`)
- artifact schema v2。coverage を成果物へ恒久記録する (`ca3dd2d`)
- gitignore 済みファイルの変更を独立コンポーネントとして fingerprint し、レビューを
  中断させずに非致命的な診断として CLI へ通知する (`ca3dd2d`)
- `CHANGELOG.md` (`261aadc`)
- directory marker が fingerprint の digest に寄与することの回帰テスト。marker の出現・消失が
  `ignored_changed` を立てること、同名の空ファイルと marker が区別されることを検証する。
  `fingerprint_worktree` は `git status --untracked-files=all` も hash するため、untracked 経路
  では marker の有無が status 側で検知されてしまう。`git status` が報告しない ignored 経路を
  使うことで marker レコードだけを分離した (`6200e98`)

### Changed

- レビュー対象が除外規則で全損した実行は、reviewer を起動する前に停止する (`ca3dd2d`)
- `discover_claude_code()` を fingerprint / snapshot より前へ移動し、reviewer 不在時の
  無駄なスナップショット作成と誤検知を避ける (`ca3dd2d`)
- rename taint の blob 読み取りを呼び出し内でメモ化。object storage probe と index
  listing を working-tree scope 限定にし、不要な git 起動を削減 (`ca3dd2d`)
- `_raw_blob_oid` をモジュールスコープへ巻き上げ、デッドコード
  `_raw_rename_endpoints` を削除 (`ca3dd2d`)
- README に POSIX 専用要件と環境 allowlist の実態を反映 (`ca3dd2d`)
- `.serena/` を追跡対象から除外。Serena MCP のツールローカルなメタデータであり、
  リポジトリで共有する性質のものではない (`63456ae`)
- README に「これは何をするものか」「何が出てくるか」「何をしないか」を追加。冒頭の
  一文だけでは、解決する課題、処理の流れ、出力される成果物が読み取れなかった
  (`0fd7232`)
- README の「Skill として配置する」を「インストール」へ差し替え、入手（`git clone`）、
  symlink とコピーによる配置、動作確認、更新、削除の手順を追加 (`490bff5`)
- `WorktreeFingerprint` の `untracked_file_count` / `ignored_file_count` を
  `untracked_record_count` / `ignored_record_count` へ改名。これは files ではなく
  `git ls-files --others` の records の数であり、入れ子 Git リポジトリは含有ファイル数に
  よらず directory marker 1 件として数えられる。両フィールドは `__repr__` 以外に消費者が
  なく診断専用で、安全判定には使わない旨を docstring に明記した (`6200e98`)

### Fixed

- snapshot: ignored 対象が入れ子の Git リポジトリの場合、`git ls-files --others
  --ignored` が末尾 `/` 付きの directory marker を返すため、fingerprint が
  `SnapshotError`（unsafe path）で失敗していた問題。ignored fingerprint に限り
  directory marker を許可し、内部を走査せず専用種別として hash する。untracked 側は
  従来どおり directory marker を拒否し fail-closed を維持する (`a4e6e07`)
- git_context: untracked パスを `:(top,literal)` pathspec で intent-add するようにし、
  `:` で始まるファイル名が 1 つあるだけでレビューが abort する問題を修正 (`ca3dd2d`)
- artifact: coverage のパス検証を `_repository_path` に分離し、`a\b.txt` のような
  POSIX 正当ファイル名でレビュー完了後に成果物書き込みが失敗する問題を修正
  (`ca3dd2d`)
- artifact: schema v1 の成果物を読み込み時に移行し、検証途中の成果物が恒久的に
  `verify` / `finalize` 不能になる問題を修正 (`ca3dd2d`)
- snapshot: `cat-file --batch` の blob 読み取りに watchdog を追加し、応答しない Git に
  対する無限待機を防止 (`ca3dd2d`)
- snapshot: 実際に削除したパスのみを dropped として報告し、スナップショットと
  `review.diff` に残っているファイルを「除外済み」と偽らないようにした (`ca3dd2d`)
- reviewer: 環境 allowlist に小文字プロキシ変数、TLS CA、Bedrock / Vertex 関連を追加し、
  それらの構成で不透明な認証エラーになる問題を修正 (`ca3dd2d`)
- README: skill の配置に必要なファイルを `SKILL.md`、`scripts/`、`references/` と記載して
  いたが、実装本体の `agent_review/` が抜けていた。`scripts/agent-review` は
  `parents[1]` を `sys.path` へ入れて `agent_review.cli` を import するため、記載どおりに
  配置すると `ModuleNotFoundError` で起動しなかった (`490bff5`)
- snapshot: untracked（gitignore していない）入れ子 Git リポジトリが 1 つあるだけで
  `fingerprint_worktree` が `SnapshotError` で失敗し、そのリポジトリを一切レビューできな
  かった問題を修正。`a4e6e07` は ignored 側だけを直しており、同じ根本原因が untracked 経路
  に残っていた。vendored clone、作業用 clone、未登録 submodule が該当する。directory marker
  の扱いを両経路で一本化し、渡し忘れの余地があった内部フラグを削除したうえで、marker が
  ディレクトリの存在のみを記録し内容は記録しない意味論を docstring に明記した (`3d8530d`)

[0.4.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.4.0
[0.3.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.3.0
[0.2.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.2.0
[0.1.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.1.0
