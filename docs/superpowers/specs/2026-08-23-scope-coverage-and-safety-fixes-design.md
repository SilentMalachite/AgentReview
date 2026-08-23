# レビュースコープのカバレッジと安全性修正 設計

Date: 2026-08-23

## Summary

AgentReview v0.1 のコードレビューで確定した 12 件の不具合を修正する。

不具合は 2 系統に分かれる。

1. **黙って範囲が空になる** — レビュー対象が除外規則によって全損しても、exit 0 で「指摘 0 件」の成果物が確定する。運用者にはレビュー成功と区別がつかない。
2. **正常なリポジトリで必ず失敗する** — `src/aux.py` を含むだけ、マージ競合中、といった通常の状態でレビューが恒久的に不能になる。

1 は保証を目的とするツールにとって最も危険な失敗モードであり、本サイクルの中心課題とする。

修正の中核は、除外判断を単一の `CoverageReport` に集約し、それを review brief・fail-closed 判定・成果物 JSON の 3 箇所へ供給することである。現在この情報は 2 系統に分裂しており、合流点がないことが「静かな失敗」を構造的に許している。

## Goals

- レビュー対象が全損した実行を、reviewer 起動前に理由付きで停止する。
- レビューが実際に何をカバーしたかを成果物 JSON に恒久記録する。
- 通常の POSIX リポジトリ状態で発生する誤失敗を除去する。
- 秘密判定の実在する抜けを塞ぎ、reviewer プロセスの環境隔離を実装済みの方針に揃える。
- 実リポジトリ規模で実用的な実行時間にする。
- 上記すべてを標準ライブラリのみ・追加依存なしで行う。

## Non-goals

本サイクルでは扱わない。次サイクル以降に回す。

- LOW 判定 4 件: `cli.py` の catch-all 例外処理、`artifact.py:1054` の到達不能分岐、重複実装の統合（パス検証 2 系統・timeout 3 系統・strict JSON 2 系統・isolated git 2 系統）。
- `snapshot.py`（1,195 行、秘密判定・fingerprint・rooted I/O・materialize の 4 役を兼任）の責務分割。挙動修正と大きな移動を同一差分に混ぜると、テスト失敗の原因切り分けが不可能になるため。
- 挙動修正と無関係なリファクタリング。
- 新しいレビュープロバイダー、CI、依存追加。

## Assumptions

- **v0.1.0 は未リリース**。リポジトリはコミット 1 本であり、既存 spec `2026-08-23-github-community-docs-design.md` は「0.1.0 の公開・タグ付け」を非目標と明記している。したがって成果物スキーマ v1 の後方互換は考慮しない。
- 本ツールは POSIX 専用である。`reviewer.py` の `discover_claude_code` は `os.name != "posix"` を無条件に拒否する。
- レビュー対象リポジトリの内容は未信頼である。これは prompt 注入だけでなく、リポジトリが起動側シェルの環境変数へ影響できる経路（direnv と `.envrc` 等）も含む。

## 修正対象一覧

すべて実測で再現を確認済み。再現手順は「検証」節に記す。

| # | 重大度 | 対象 | 症状 |
|---|---|---|---|
| 1 | CRITICAL | `workflow.py`, `git_context.py:751` | 空スコープが exit 0 で「指摘 0 件」になる |
| 2 | HIGH | `snapshot.py:36-46, 519-566` | `src/aux.py` 等の通常 POSIX 名で全レビューが恒久失敗 |
| 3 | HIGH | `snapshot.py:856` | tracked かつ gitignore 対象のファイルが snapshot から消える |
| 4 | HIGH | `git_context.py:754-` | untracked ファイルが diff に一切現れない |
| 5 | HIGH | `snapshot.py:157-165` | `production.env` 等が秘密判定を素通り |
| 6 | HIGH | `reviewer.py:194` | reviewer 子プロセスに親環境がそのまま渡る |
| 7 | MEDIUM | `git_context.py:315` | マージ競合中はレビュー不能、原因不明のエラー |
| 8 | MEDIUM | `snapshot.py:224-237` | sensitive rename taint が変更セット全体を巻き込む |
| 9 | MEDIUM | `snapshot.py:448` | fingerprint が gitignore 対象を含み、レビューが破棄される |
| 10 | MEDIUM | `workflow.py:261` | 除外カウンタ 6 種のうち 5 種がどこにも届かない |
| 11 | MEDIUM | `git_context.py:517` | 過去 range なのに `--path` が現作業ツリーに存在必須 |
| 12 | MEDIUM | `snapshot.py:841, 856` | 1 ファイルあたり 2 プロセス、800 ファイルで 25.5 秒 |

---

## 設計 1: `CoverageReport` とデータフロー

### 現状の構造的欠陥

除外判断は 2 つの独立系統に分裂している。

| 系統 | 場所 | 保持する情報 | 供給先 |
|---|---|---|---|
| diff 側 | `filter_sensitive_review_paths` → `FilteredReviewPaths` | sensitive / execution / instruction の 3 カウント | `build_brief` に sensitive の 1 個のみ |
| snapshot 側 | `materialize_snapshot` → `Snapshot.skipped_*` | 6 種のセット | どこにも供給されない |

両者は互いを知らない。これが #10 の実体であり、#1 が静かに失敗できる原因である。

### 導入する型

```python
@dataclass(frozen=True)
class DroppedPath:
    path: str
    reason: str   # sensitive | rename-taint | gitignored | execution-config
                  # | project-instruction | unsupported | excluded

@dataclass(frozen=True)
class CoverageReport:
    requested_paths: tuple[str, ...]   # scope が主張する対象
    reviewed_paths: tuple[str, ...]    # 実際に diff と snapshot に載った対象
    dropped: tuple[DroppedPath, ...]   # 落ちた全件と理由
```

`CoverageReport` と `DroppedPath` は `models.py` に置く。`ReviewRun` がこれを保持し、`models.py` はパッケージ内の他モジュールを import していないため循環参照を生じない。

分類述語は 1 つに統合する。`_classify_excluded_path` が既にほぼその形をしているためこれを正本とし、`filter_sensitive_review_paths` 側も同じ関数を呼ぶ。両系統は同一の `CoverageReport` ビルダーへ寄与する。

既存の内部カテゴリ名と `DroppedPath.reason` の対応は次のとおり固定する。両者の名前が現在ずれているため、実装時にこの表を正本とする。

| 内部カテゴリ (`skipped` dict のキー) | `DroppedPath.reason` |
|---|---|
| `sensitive` | `sensitive` |
| (taint 由来の `sensitive`) | `rename-taint` |
| `ignored` | `gitignored` |
| `execution` | `execution-config` |
| `instruction` | `project-instruction` |
| `unsupported` | `unsupported` |
| `excluded` | `excluded` |

### スコープ内の欠落のみを数える

本設計で最も重要な線引きである。

現在 `skipped["ignored"]` は `ls-files --others --ignored` 由来であり、リポジトリ全体の無視ファイル（`node_modules` 等で数万件）を含む。`skipped["unsupported"]` も全ツリー走査由来で、リポジトリ中の全 symlink を含む。これらをそのまま `dropped` に入れるとカバレッジ報告がノイズで埋まり無意味になる。

したがって:

- `dropped` に入るのは `scope.changed_paths` または要求された context に含まれていたパスのみ。すなわち「レビューされるはずだったのに落ちたもの」。
- 全ツリー走査時の除外（無関係な symlink、リポジトリ全体の無視ファイル）は snapshot の衛生処理であってカバレッジ欠落ではない。従来どおり黙って除外する。

### データフロー

```
resolve_scope ─┐
               ├→ CoverageReport ─┬→ build_brief(coverage=...)
materialize ───┘                  ├→ fail-closed 判定 (#1)
                                  └→ ReviewRun.coverage → 成果物 JSON v2 + Markdown
```

`build_brief` の `skipped_sensitive_count: int` 引数は `coverage: CoverageReport` に置き換える。brief には理由別の全件数を出す。brief 書式が変わるため `tests/test_prompt.py` の期待値は更新対象。

### fail-closed の位置

```python
if not coverage.reviewed_paths:
    raise EmptyReviewScopeError(coverage)
```

reviewer 起動**前**に落とす。理由は 2 つ。無意味なレビューに 120 秒と API 費用を使わないため。snapshot 生成後であり「なぜ空か」が完全に判明しているため。

終了コードは新設せず **3**（範囲・スコープ系、`ReviewRangeUnavailable` と同族）を使う。メッセージは 2 種に分ける。

- `review scope is empty: the range contains no reviewable changes`
- `review scope is empty: all N changed paths were withheld (sensitive=3, gitignored=1)`

---

## 設計 2: 除外規則

### #2 `_validate_tree_path` — Windows 規則の撤去

POSIX 専用ツールにおいて Windows ファイル名制約は誤検知しか生まない。

| 残す | 落とす |
|---|---|
| 空コンポーネント、`.`、`..`、絶対パス、先頭 `/`、NUL、C0 制御文字 | `<>:"\|?*` 禁止文字、DOS デバイス名、末尾のドット・空白 |

副作用として `_is_windows_unsafe_component`、`WINDOWS_FORBIDDEN_CHARS`、`WINDOWS_DOS_DEVICE_NAMES`、および `allow_c0_controls` の特例分岐が不要になり削除される。

### #5 `is_sensitive_path` — `.env` の接尾辞・中置

```
part == ".env" or part.startswith(".env")   # .env, .env.local, .envrc   (既存)
part.endswith(".env")                       # production.env, app.env    (追加)
".env." in part                             # staging.env.local          (追加)
```

`env.py` や `environment.py` は巻き込まない。名前ベースのヒューリスティックであり、README の「内容ベースの万能な秘密検出ではない」という但し書きの範囲内である。

### #3 `_is_ignored` — `--no-index` 除去と tracked 保護

2 重に守る。

1. `--no-index` を外す。git 本来の挙動では tracked ファイルは ignored と報告されない。
2. 掃き出し対象から、snapshot revision のツリーに存在するパス（`base_paths`）と、**レビュー対象リポジトリの実 index** に登録されているパス（`git ls-files --cached`）を除外する。

1 だけでも直るが、2 は「スコープ内の対象が snapshot から消える」失敗を構造的に不可能にする。

### #8 `_sensitive_rename_taint` — blob OID による精密化

現在は「sensitive な source が 1 つあれば全 destination を汚染」という総当たりである。

taint の目的は「rename で秘密の内容が別名へ移ったのを見逃さない」ことである。`--no-renames` 下では rename が delete+add に分解されるため、内容の同一性は blob OID の比較で厳密に判定できる。OID は `git diff --raw` の出力に既に含まれており、現在 `_raw_rename_endpoints` はこれを捨てている。

新しい規則:

- destination が汚染されるのは、その blob OID が sensitive な source の blob OID と一致する場合のみ。
- 名前自体が sensitive な destination は従来どおり汚染。
- working tree の untracked destination は raw diff に OID がないため、読み取り済み内容から blob SHA をローカル計算して照合する（サブプロセス不要）。
- OID を確定できないパスは、そのパスのみ fail-closed で汚染する。全体を巻き込まない。

### #9 `_untracked_fingerprint` — `--exclude-standard`

`snapshot.py:448` に `--exclude-standard` を追加し、snapshot 側（`:1129, :1165`）と規則を揃える。gitignore 対象は snapshot に入らないため、fingerprint だけが見張っているのは不整合である。副次的に `node_modules` / `.venv` の二重 SHA-256 も解消する。

あわせて `WorkingTreeChangedError` に変化した構成要素名（status / staged / unstaged / untracked）を載せ、`cli.py` の `changed_count=N` を `changed=unstaged,untracked` の形に具体化する。

---

## 設計 3: スコープ・diff・隔離

### #4 untracked の diff — 一時 index 方式

`build_diff` の working_tree 経路に 3 つ目のセクションを追加する。

```
=== AgentReview staged changes (HEAD -> index) ===            (既存)
=== AgentReview unstaged changes (index -> working tree) ===  (既存)
=== AgentReview new untracked files ===                       (新規)
```

新規分は一時 index で生成する。

```
GIT_INDEX_FILE=<temp> git read-tree HEAD
GIT_INDEX_FILE=<temp> git add -N -- <スコープ内 untracked パス>
GIT_INDEX_FILE=<temp> git diff --binary --no-renames -- <同パス>
```

実 index・`git status` 出力・`.git/objects` の内容がいずれも不変であることを実測確認済み。バイナリは `GIT binary patch` 形式で正しく出力される。ファイル数によらず 3 プロセス固定。

`run_git` は現在すべての `GIT_*` を strip している（`git_context.py:93`）。この strip 規則は緩めない。代わりに `run_git(..., index_file: Path | None = None)` を追加し、渡されたときのみ `GIT_INDEX_FILE` を注入する。

### #7 マージ競合 — 明示的な停止

2 段階。

1. `_raw_rename_endpoints`（`git_context.py:315`）が raw status `U` を受理する。現在はパーサが例外を投げ、CLI は `Git inspection failed` としか言わない。
2. 未解決競合を専用エラーで検出し `repository has unresolved merge conflicts (N paths); resolve them before review` として exit 3 とする。

競合中のファイルは `<<<<<<<` マーカーを含むため、レビューさせると雑音の指摘を生む。「レビューできない」と明確に伝える方が有用である。`_parse_status` は既に porcelain v2 の `u` レコードを扱えるため検出材料は揃っている。

### #11 `--path` の存在チェック

- `working_tree` スコープ: 従来どおり作業ツリーでの存在を要求。
- revision スコープ: snapshot revision のツリーに対して検証する。全 `--path` をまとめて 1 回の `git ls-tree -r --name-only <rev> -- <pathspecs>` に投げ、1 件もマッチしない `--path` があればエラーとする。

タイプミスは引き続き検出しつつ、削除済みパスのレビューが可能になる。追加プロセスは 1 つ。

### #6 reviewer の環境変数 — allowlist

`reviewer.py:194` の `os.environ.copy()` を allowlist へ置き換える。同一コードベースの `run_git`（`git_context.py:93`）が既に `GIT_*` strip という同方針を実装しており、それに揃える。

**通す:** `PATH` `HOME` `USER` `LOGNAME` `SHELL` `TMPDIR` `TERM` `TZ` `LANG` `LC_*`、プロキシ変数（`HTTP_PROXY` `HTTPS_PROXY` `NO_PROXY`）、認証変数（`ANTHROPIC_API_KEY` `ANTHROPIC_AUTH_TOKEN`）

**落とす:** それ以外すべて。特に `CLAUDE_CONFIG_DIR`、`CLAUDE_CODE_*`（本ツールが設定する 2 つを除く）、`ANTHROPIC_*` の残り。

脅威は「ユーザーが自分の環境を汚す」ことではなく、**レビュー対象リポジトリが `.envrc` 経由で起動側シェルに `ANTHROPIC_BASE_URL` を注入できる**経路である。「リポジトリは未信頼」を前提とするツールにおいて、これは実在の攻撃面である。

ただし `ANTHROPIC_BASE_URL` を黙って落とすと、社内ゲートウェイ経由の正当な利用者が動作しなくなる。したがって黙って落とさず、検出して明示的に停止する。

```
agent-review: refusing to run with ANTHROPIC_BASE_URL set;
              unset it, or set AGENT_REVIEW_ALLOW_CUSTOM_ENDPOINT=1 to acknowledge
```

`discover_claude_code` の認証プローブも同一環境で実行し、プローブと本番の環境差を無くす。

これは本サイクルで唯一追加する設定つまみである。エスケープハッチ無しの方が実装は小さいが、正当な利用者を締め出す回帰の害が上回ると判断した。

---

## 設計 4: 性能

### (a) blob 取得 — `git cat-file --batch`

1 プロセスを常駐させ OID を stdin に流す。プロトコルは `<oid> SP <type> SP <size> LF <content> LF`。

デッドロック回避のため 1 件書いて 1 件読む交互方式とする。パイプ往復はマイクロ秒単位であり、16ms のプロセス起動とは桁が異なるため十分である。存在しない OID への `<oid> SP missing LF` 応答と、プロセスの異常終了は `SnapshotError` で fail closed とする。

### (b) 無視判定 — `git check-ignore -z --stdin`

全パスを 1 回の `communicate()` で渡し、無視されたパスの集合を受け取る。入力より出力が小さいためデッドロックしない。終了コード 0（何か無視された）と 1（何も無視されず）を成功、それ以外をエラーとする。**判定は返却された集合で行い、終了コードには依存しない。**

### (c) hooks 用一時ディレクトリの巻き上げ

`_git_result`（`snapshot.py:239`）と `_isolated_git`（`git_context.py:209`）は git 呼び出しごとに `TemporaryDirectory` を生成している。`run_review` 開始時に 1 つ生成し、下位へ渡す。

### 目標

800 ファイルのリポジトリで 25.5 秒 → 1 秒未満。実装計画に実測と数値記録のステップを明示的に含める。目標未達の場合は追加調査を行う。

---

## 成果物スキーマ v2

```json
"coverage": {
  "requested_paths": ["src/a.py", "src/b.py"],
  "reviewed_paths":  ["src/a.py"],
  "dropped": [{"path": "src/b.py", "reason": "sensitive"}]
}
```

- `ARTIFACT_SCHEMA_VERSION` を 1 → 2 とする。
- `_parse_run` / `_state_from_payload` の厳格キー検証に `coverage` を追加する。既存の未知キー拒否・重複キー拒否の方針をそのまま適用する。
- Markdown に `## Coverage` セクションを追加する。全値は既存の `_safe_inline` を通し injection 耐性を維持する。
- v1 成果物の後方互換は考慮しない（Assumptions 参照）。

## 新しいエラーと終了コード

| エラー | 終了コード | 契機 |
|---|---|---|
| `EmptyReviewScopeError` | 3 | reviewer 起動前、`coverage.reviewed_paths` が空 |
| `UnresolvedMergeConflictError` | 3 | preflight で未解決競合を検出 |

配置は既存の責務境界に従う。`EmptyReviewScopeError` は判定を行う `workflow.py`、`UnresolvedMergeConflictError` は Git 状態を扱う `git_context.py`（`GitContextError` の派生）に定義する。いずれも `cli.py` の既存 except 連鎖に、対応する `GitContextError` / 汎用ハンドラより**前**に追加する。

`WorkingTreeChangedError` は既存の 6 のまま、メッセージに変化した構成要素名を追加する。README に終了コード表を新設する（現状 3/4/5/6/7/8 を使い分けているが未文書化）。

---

## 検証

### 再現フィクスチャ

12 件すべてについて再現手順が確定しており、いずれも `claude` CLI を必要としない（レビュー時に実測済み）。

| # | フィクスチャ | 修正前の観測結果 |
|---|---|---|
| 1 | `.env` 削除 + 3 モジュール変更 | exit 0、指摘 0 件、snapshot が完全に空 |
| 2 | `src/aux.py` を含むリポジトリ | exit 6 `safety invariant failed; reason=SnapshotError` |
| 3 | `git add -f` した gitignore 対象ファイル | snapshot から消失、diff には残存 |
| 4 | 未 add の新規ファイルのみのブランチ | diff 112 バイト（セクション見出しのみ） |
| 5 | `production.env` | `is_sensitive_path` が False |
| 7 | 競合中の作業ツリー | exit 3 `Git inspection failed` |
| 8 | #1 と同一 | `diff_paths` が空、`skipped_sensitive_count=4` |
| 9 | レビュー中に無視対象ファイルを生成 | `compare_fingerprints().changed == True` |
| 12 | 800 ファイルのリポジトリ | `materialize_snapshot` 25.5 秒（cat-file 12.7s + check-ignore 12.2s） |

#6 #10 #11 はユニットテストで直接検証する。

### テスト方針

- superpowers の TDD に従い、12 件それぞれについて**先に落ちる回帰テストを書く**。各テストは対応する finding 番号を名前に含め、再発を検出可能にする。
- 現行のバグった挙動を固定している既存テストは**削除せず意図的に書き換える**。例: `aux.py` の拒否を assert するテストは、受理を assert するテストへ変更する。差分レビュー時に「何を意図的に変えたか」が読めるようにするため。
- 影響範囲はテストファイル 10 個中 8 個（`test_reviewer.py` と `test_skill_contract.py` 以外すべて）。参照点が多いのは `build_diff`/`untracked` 系 103、`fingerprint` 系 86、`changed_paths` 系 59、`_reviewer_environment`/`environ` 系 27、`skipped_sensitive_count` 系 23。
- 完了条件は既存 329 件と新規回帰テストの全緑、および #12 の実測値記録。

## 文書更新

- `SPEC.md`: 空スコープの fail-closed、カバレッジ記録、競合時の挙動を追記。
- `README.md`: 終了コード表を新設。秘密判定の対象命名、環境変数 allowlist、`AGENT_REVIEW_ALLOW_CUSTOM_ENDPOINT` を追記。
- `SKILL.md`: 空スコープで停止しうる旨と、その際の対処を追記。
