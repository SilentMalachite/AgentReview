# コントリビューション

[English](CONTRIBUTING.md) | **日本語**

この文書は [CONTRIBUTING.md](CONTRIBUTING.md) の翻訳です。英語版が正本であり、相違がある場合は
英語版が優先します。

貢献をご検討いただきありがとうございます。この文書は、変更が驚きなくレビューされマージされる
ために、プロジェクトが変更へ求める事柄を説明します。

参加にあたっては[行動規範](CODE_OF_CONDUCT.ja.md)に同意したものとみなされます。

## 環境

- POSIX 環境（macOS または Linux）。snapshot の実装は `O_NOFOLLOW`、`O_DIRECTORY`、
  `os.supports_dir_fd` を必要とします。Windows は非対応です。
- Python 3.11 以上。
- Git。
- ローカルにインストールされ認証済みの Claude Code CLI は、実際のレビューを動かす場合にのみ
  必要です。自動テストには不要です。

テストの実行に仮想環境やインストール手順は必要ありません。

```bash
git clone https://github.com/SilentMalachite/AgentReview.git
cd AgentReview
python3 --version   # 3.11 以上であること
```

## 標準ライブラリのみという制約

**AgentReview は外部 Python パッケージに一切依存しません。** `pyproject.toml` は
`dependencies = []` を宣言しており、これは偶然ではなく設計上の制約です。この skill は
ディレクトリを配置するだけでインストールされ、`pip install` の手順を持たないため、サードパーティ
の import はすべての利用者のインストールを壊します。

ランタイム依存を追加しないでください。テスト依存も同様です。テストスイートは標準ライブラリの
`unittest` です。どうしても依存が避けられないと考える場合は、コードを書く前に issue で問題を
説明してください。

## テストの実行

変更を送る前に、全体を実行してください。

```bash
python3 -m unittest discover -s tests -q
```

作業中は、関係するモジュールやテストだけを実行します。

```bash
python3 -m unittest tests.test_snapshot -q
python3 -m unittest tests.test_snapshot.SnapshotTests.test_specific_case -q
```

いずれかのテストが失敗している間、その変更は完成していません。あなたの変更と無関係な理由で
テストが失敗している場合は、黙って無視せず pull request に明記してください。

## 変更を作る

- **変更は小さく、焦点を絞る。** 1 つの pull request につき 1 つの問題。無関係な整理は別の
  コミット、あるいは別の pull request にしてください。
- **修正する不具合ごとに回帰テストを追加する。** そのテストは修正前に失敗し、修正後に通る必要が
  あります。どのテストがその不具合を捉えているか pull request に書いてください。
- **安全に関する不変条件を弱めない。** 特に次のとおりです。
  - レビューは読み取り専用である。元リポジトリは決して変更されず、reviewer は一時 snapshot に
    対して動く。
  - 既知の秘密パスは snapshot、review diff、成果物から除外されたままとする。
  - symlink は追従も展開もしない。
  - reviewer の環境は文書化された allowlist に限定されたままとする。
  - 必要な capability を確認できない場合は、権限を緩めるのではなく fail closed する。

  これらを緩める変更には pull request での明示的な根拠が必要であり、同じ変更の中で README の
  「安全モデル」節を更新しなければなりません。
- **ドキュメントを同期させる。** 利用者から見える挙動の変更は `README.md` と `README.ja.md` を
  更新し、`CHANGELOG.md` と `CHANGELOG.ja.md` に項目を追加してください。英語版が正本で、日本語版
  はその翻訳です。両者は同じ挙動を記述しなければなりません。片方だけを更新して他方を取り残さない
  でください。

## レビュー finding の独立検証

このプロジェクト自身が AgentReview でレビューされるため、自動レビューや外部レビューの finding が
issue や pull request に日常的に現れます。

**finding は助言であって証拠ではありません。** finding に応じてコードを変更する前に、実際の
リポジトリ、すなわちコード、テスト、`SPEC.md`、アーキテクチャ文書に照らして検証してください。
severity のラベルも、自信のある説明も、変更の根拠にはなりません。finding が誤りだと分かった場合
は、そう述べてクローズしてください。それは正当な結論です。部分的に正しい場合は、確認できた部分
だけを直してください。

## 先に issue を作るか

範囲や方針を確認したい場合、pull request の前に issue を作ることを推奨します。ただし必須では
ありません。小さく明らかに正しい修正は、そのまま pull request にしてかまいません。

## コミットメッセージ

履歴にある既存の慣習に従ってください。

```
<type>: <命令形の短い説明>

<なぜそうしたかの本文（任意）>
```

`type` は `feat`、`fix`、`refactor`、`docs`、`test`、`chore`、`perf`、`ci` のいずれかです。

## Pull request

英語の pull request テンプレートは自動的に適用されます。日本語テンプレートを使う場合は、
pull request 作成時に `template` クエリパラメータを付けてください。

```
https://github.com/SilentMalachite/AgentReview/compare/main...YOUR_BRANCH?expand=1&template=ja.md
```

pull request には、実行したテストとその結果、安全性と互換性への影響、更新したドキュメントを
記載してください。無関係な変更と秘密情報を含んでいないことを確認してください。

## ライセンス

貢献することにより、あなたの貢献がプロジェクトと同じ [Apache License 2.0](LICENSE)
（[日本語の補足](LICENSE.ja.md)）の下で提供されることに同意したものとみなされます。
