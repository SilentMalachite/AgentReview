# サポート

[English](SUPPORT.md) | **日本語**

この文書は [SUPPORT.md](SUPPORT.md) の翻訳です。英語版が正本です。

AgentReview はベストエフォートで保守されています。専用のサポート窓口はなく、応答時間の保証も
ありません。

## issue を作成する前に

1. **ドキュメントを読む。**
   - [README](README.ja.md) — インストール、レビューの実行、安全モデル、成果物、exit codes、
     v0.1 の制約。
   - [SPEC.md](SPEC.md) — 意図した挙動を詳細に確認したい場合の v0.1 仕様（英語）。
   - [変更履歴](CHANGELOG.ja.md) — 見えている挙動がすでに変更済みでないか。
2. **exit code を確認する。** README の「Exit codes と復旧」表が、各 exit code と `reason` の値に
   対して確認すべき事柄を示します。インストールとレビュー範囲に関する問題の多くはここで解決します。
3. **既存の issue を検索する**（クローズ済みも含む）:
   <https://github.com/SilentMalachite/AgentReview/issues?q=is%3Aissue>

## issue を作成する

目的に合うフォームを、使いたい言語で選んでください。

| 目的 | フォーム |
| --- | --- |
| 壊れている | バグ報告（日本語）/ Bug report (English) |
| 追加してほしい | 機能リクエスト（日本語）/ Feature request (English) |

こちらから選択します: <https://github.com/SilentMalachite/AgentReview/issues/new/choose>

空の issue は無効化しているため、いずれかのフォームを使ってください。バグ報告は、OS、Python の
バージョン、AgentReview のリビジョン、Claude Code CLI のバージョン、実行した正確なコマンド、
および秘匿処理済みの出力が含まれていると最も有用です。

**投稿前に秘匿処理をしてください。** このリポジトリの issue は公開されます。貼り付ける出力から、
個人を特定できる絶対パス、リポジトリの内容、トークン、その他の機密情報を取り除いてください。

## セキュリティの問題

セキュリティ上の脆弱性を issue フォームで報告しないでください。まず [SECURITY.ja.md](SECURITY.ja.md)
を読んでください。現在の報告手段の制約と、公開してはならない事柄を説明しています。

## 行動規範

このリポジトリでのやり取りには[行動規範](CODE_OF_CONDUCT.ja.md)が適用されます。

## 修正を投稿する

報告ではなく変更を送る場合は [CONTRIBUTING.ja.md](CONTRIBUTING.ja.md) を参照してください。
