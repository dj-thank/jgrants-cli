# Jグランツ CLI

**AIエージェントが、日本の補助金を検索し、公募要領まで調べるための Rust CLI + Agent Skills。**

[![GitHub Release](https://img.shields.io/github/v/release/dj-thank/jgrants-cli)](https://github.com/dj-thank/jgrants-cli/releases/latest) [![Rust CI](https://github.com/dj-thank/jgrants-cli/actions/workflows/rust.yml/badge.svg?branch=main)](https://github.com/dj-thank/jgrants-cli/actions/workflows/rust.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**MCPサーバーの起動も、APIキーも不要。** Codex、Claude Codeなど、シェルとネットワークを利用できるAIエージェントが、自分の実行環境からJグランツの公開APIを直接利用できます。人間も同じCLIを使えます。

> 最新版: [v0.4.2](https://github.com/dj-thank/jgrants-cli/releases/tag/v0.4.2)（2026-12-07） · [変更内容](docs/releases/v0.4.2.md) · [検証結果](docs/evaluation/2026-12-07-v0.4.2.md)

## 何ができる？

例えばエージェントに「東京都で小規模事業者が設備を導入するときに使える補助金を、公募要領の根拠付きで調べて」と依頼できます。

| 機能 | 内容 |
| --- | --- |
| `search` | キーワード・地域・業種・目的などで検索 |
| `detail` | 補助金の詳細・募集回・受付期間を取得 |
| `files` | 公募要領などの添付資料をローカルに保存 |
| `read` | UTF-8テキスト、任意の追加機能でPDF・Office文書を読む |
| `doctor` | 文書変換環境の不足と導入方法を診断 |

CLIはデータを取得し、[Agent Skill](skills/jgrants/SKILL.md)は検索から根拠確認までの調査手順をエージェントに伝えます。検索結果だけで申請資格を断定せず、確認済みの条件と未確認事項を分けます。

## 仕組み

![実行構成：AIエージェントがAgent Skillの調査手順を参照し、Rust CLIから公式APIへ直接通信。資料はローカルに保存し、PDF・Office変換時だけPythonを利用。](docs/diagrams/architecture.svg)

通常はCLIを呼び出すだけで、専用サーバーや待受ポートを用意する必要はありません。API通信・検索・結果整形・添付保存はRustに集約。PythonはPDF・Office変換、既存MCPクライアントと旧コマンド向けの互換機能に限定しています。

## 導入

### 方法1: Homebrew（macOS Apple Silicon / Linux x64）

Homebrewが入っている場合:

```bash
brew tap dj-thank/jgrants https://github.com/dj-thank/jgrants-cli
brew install dj-thank/jgrants/jgrants
jgrants --version
```

既に導入済みなら、`brew update` の後に `brew upgrade dj-thank/jgrants/jgrants`。版表示が `jgrants 0.4.2 (Rust)` になることを確認します。このプロジェクト独自のtapです。

### 方法2: ビルド済みバイナリ（Rust・Python不要）

[GitHub Releases](https://github.com/dj-thank/jgrants-cli/releases/latest)から環境に合うアーカイブを選択します。

| 環境 | v0.4.2 ダウンロード |
| --- | --- |
| macOS Apple Silicon | [tar.gz](https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.2/jgrants-v0.4.2-aarch64-apple-darwin.tar.gz) |
| Linux x64（glibc 2.35以降） | [tar.gz](https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.2/jgrants-v0.4.2-x86_64-unknown-linux-gnu.tar.gz) |
| Windows x64 | [zip](https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.2/jgrants-v0.4.2-x86_64-pc-windows-msvc.zip) |

展開前に[SHA256SUMS](https://github.com/dj-thank/jgrants-cli/releases/download/v0.4.2/SHA256SUMS)と照合し、展開後は同梱の`INSTALL.txt`に従って実行ファイルをPATHへ配置してください。同じ版のSkill一式も入っています。macOS Intel・Linux ARM64・musl向けのビルド済みバイナリはありません。

<details>
<summary>cargo-binstall / ソースから導入する場合</summary>

cargo-binstallを導入済みなら、公開バイナリをコンパイルせずに取得できます。

```bash
cargo binstall --git https://github.com/dj-thank/jgrants-cli --tag v0.4.2 --strategies crate-meta-data jgrants-cli
```

Rust開発環境がある場合は、タグを固定してビルドできます。

```bash
git clone --branch v0.4.2 --depth 1 https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
cargo install --locked --path crates/jgrants-cli
```

詳細: [配布・導入ガイド](docs/DISTRIBUTION.md)。crates.io・PyPIには公開していません。cargo-binstallはSkillを配置しないので、同じタグのソースかアーカイブから取得してください。

</details>

## Codex・Claude Code・その他のエージェント

**CLIを入れたら、同じバージョンのSkillを導入します。** SkillはCLIそのものではなく、エージェントに正しい調査手順を教えるファイル一式です。

Homebrewで導入した場合（配置スクリプトを実行できるPython環境がある場合）:

```bash
# Codex
python3 "$(brew --prefix jgrants)/share/jgrants/scripts/install_skill.py" --agent codex --scope user
# Claude Code
python3 "$(brew --prefix jgrants)/share/jgrants/scripts/install_skill.py" --agent claude --scope user
```

アーカイブを展開した場合・ソースをcloneした場合は、そのディレクトリで `python scripts/install_skill.py --agent codex --scope user`（Claude Codeは`--agent claude`）を実行できます。Pythonがなければ`skills/jgrants/`全体を手動でコピーします。

| エージェント | 個人用の配置先 | 依頼例 |
| --- | --- | --- |
| Codex | `~/.agents/skills/jgrants/` | `$jgrants 東京都の設備導入向け補助金を調べて` |
| Claude Code | `~/.claude/skills/jgrants/` | `/jgrants 東京都の設備導入向け補助金を調べて` |
| Muse・Dots・その他 | 各環境のSkill読込先 | Jグランツの補助金を根拠付きで調べて |

クラウド上で実行する場合も、対象の実行環境にCLI・Skillを配置し、`https://api.jgrants-portal.go.jp`へのHTTPS通信を許可する必要があります。ローカルからの自動同期・各エージェントへの自動登録はありません。

プロジェクト単位の配置は`--scope project --project-dir /path/to/project`。既存Skillは自動更新も上書きもしないため、更新時は独自変更を確認し、CLI・Skill・Python補助を同じ公開タグにそろえてください。[Skillの導入・復旧手順](skills/jgrants/references/setup.md)

## 基本の使い方

### 1. 補助金を検索

```bash
jgrants search --keyword "設備" --area "東京都" --acceptance 1 --json
```

`--acceptance 1`は募集期間で絞り込みます。`0`なら期間で絞り込みません。検索結果の`subsidies[].id`を次の操作に使います。

### 2. 詳細と募集回を確認

```bash
jgrants detail "補助金ID" --json
```

`補助金ID`は実際の検索結果に置き換えてください。既定の詳細API v2で募集回別の情報を取得します。

### 3. 公募要領を保存して読む

```bash
jgrants files "補助金ID" --include-detail --output ./jgrants-files --json
jgrants read --json -- "保存された資料のパス"
```

`--include-detail`なら詳細と添付を1回のAPI取得で返します。最初から資料も必要なら手順2を省略できます。`files[].path`を読取に使い、保存時・読取時のSHA-256を照合します。既存資料は既定で上書きしません。

PDF・Officeの読取だけは、任意のPython 3.11以上の変換環境が必要です。

```bash
jgrants doctor --format pdf --json
```

Officeの場合は`--format office`を指定。診断結果の`ready`と`recovery`を確認してください。[変換環境の導入手順](docs/CLI.md)に従えば追加できます。OCRは未対応です。

## エージェントが判断するときの注意

![調査の流れ：相談条件を整理、複数条件で候補を検索、同じ募集回の公式原文と照合、根拠付き候補・条件次第・除外・未確認に分類して回答。](docs/diagrams/research-flow.svg)

受付中というAPI上の日時判定は、新規応募の受付や申請資格の保証ではありません。Skillは対象者・地域・経費・募集回・期限・金額を原文で確認し、「根拠付き候補」「条件次第」「除外」「未確認」に分けます。検索0件とAPIエラーも区別します。Jグランツで候補や原文が見つからない場合は、利用可能な実施機関の公式サイトも確認します。

`--limit`は取得後の件数制限であり、APIのページングではありません。APIの返却順も締切順を保証しません。資料の読取ではページ単位の情報と警告を確認し、読めない箇所を確認済みとしないでください。申請送信・採択・支給の自動認定は行いません。

## v0.4.2の品質と検証

| 検証項目 | 結果 |
| --- | --- |
| 過去の不合格を含む24ケース | 25/25判断一致（以前は22/25） |
| 独立した新規20ケース | 20/20判断一致 |
| 公開時CI | 13/13ジョブ成功（3 OS、Python、MCP、文書変換、導入試験） |
| 実API | 添付3件の保存・SHA-256照合、実PDF11ページの読取 |
| ローカル合成検索1,000件 | 中央値38.843 ms（0.4.1: 39.313 ms） |

今回の判断評価はChatGPT内の独立したエージェント会話を使った合成ケースです。一般の正答率100%や、Codex・Claude Code・Muse・Dots各製品の比較を示すものではありません。速度は同じLinux環境で各20回測った値であり、本番APIの通信・推論速度ではありません。

0.4.2では不正な重複JSONキーを拒否し、検索失敗を正常0件と取り違えないようにしました。評価側も候補の見落とし、早すぎる除外、決定的な根拠の不足を検出します。過去の失敗回答を保持し、新しい結果と別に記録しています。

[詳細な検証記録](docs/evaluation/2026-12-07-v0.4.2.md) · [公開時CI](https://github.com/dj-thank/jgrants-cli/actions/runs/47733951719) · [従来版の性能比較](docs/PERFORMANCE.md)

## JSON・終了コード・通信設定

API取得結果は既定でJSONとしてstdoutへ、失敗はJSONとしてstderrへ出力します。`--json`を明示するとエージェントの処理が明確になります。成功結果にはschema 1.0と、API操作では出典・取得日時が含まれます。

| 終了コード | 意味 |
| --- | --- |
| 0 | 成功（検索0件を含む） |
| 2 | 引数・設定の誤り |
| 3 | 通信・HTTP・応答形式のエラー |
| 4 | 詳細・ファイル未検出、保存・読取・出力等のエラー |
| 5 | 追加依存の不足 |
| 130 | 中断 |

通信設定、入出力上限、リトライ、添付の安全な保存、`--help`の補足は[CLI詳細リファレンス](docs/CLI.md)にまとめています。公式APIの利用上限は全プロセス合計で守ってください。

## 任意のMCP互換入口

従来のMCPクライアント向けにPythonアダプターも残しています。通常のCLI + Skill利用では不要です。Rust CLIを導入したうえで、同じ版のソースから `python -m pip install '.[mcp]'` を実行し、`python -m jgrants_mcp_server.core --transport stdio` で起動します。HTTP接続や旧版からの移行は[Python補助パッケージ](docs/PYTHON.md)と[CLI詳細リファレンス](docs/CLI.md)を参照してください。

## 開発・検証

```bash
cargo fmt --all -- --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo build --release --locked
```

Python互換入口の契約テストや追加の検証方法は[CLI詳細リファレンス](docs/CLI.md)にあります。通常の自動テストは政府APIに接続しません。

## 調査と設計

| 資料 | 内容 |
| --- | --- |
| [CLI詳細リファレンス](docs/CLI.md) | コマンド仕様、入出力・安全性、変換、開発 |
| [配布・導入](docs/DISTRIBUTION.md) | Homebrew、cargo-binstall、チェックサム |
| [Agent Skill](skills/jgrants/SKILL.md) | AIへの調査手順 |
| [API調査](docs/API.md) / [公式API仕様](https://developers.digital.go.jp/documents/jgrants/api/) | v1/v2・検索条件・利用条件 |
| [アーキテクチャ](docs/ARCHITECTURE.md) / [Python補助](docs/PYTHON.md) | Rustと任意Python機能の境界 |
| [最新検証](docs/evaluation/2026-12-07-v0.4.2.md) / [性能](docs/PERFORMANCE.md) | 評価結果・実測・再現手順 |

## ライセンス・出典

[digital-go-jp/jgrants-mcp-server](https://github.com/digital-go-jp/jgrants-mcp-server)を元にしたコミュニティ版であり、デジタル庁の公式CLIではありません。[MIT License](LICENSE)と元の著作権表示を保持しています。APIから取得する情報・資料は公式の利用条件に従い、調査結果には「Jグランツ（jGrants）を出典として要約」と示してください。実際の申請前に最新の公式公募要領を確認してください。
