# Python互換CLI 0.2の導入手順

この文書はRust版導入前のPython CLIの操作記録です。現在の推奨導入は[README](../README.md)を参照してください。

# Jグランツ — CLI for Agents + Agent Skills

**MCPサーバーを起動せず、Jグランツの公開APIを直接使うCLIです。**
Codex、Claude Code、シェルを使えるエージェントから、補助金の検索・詳細取得・公募要領の保存を行えます。

- **CLI for Agents:** エージェントがコマンドを実行しやすいJSON出力、明確な終了コード、`--help`を備えたCLI。必要な処理を1回実行して終了します。
- **Agent Skills:** いつ検索を広げるか、どの募集回を確認するか、資料をどう読むか、出典と未確認事項をどう示すかを教える再利用可能な手順です。

Skillが調査の進め方を伝え、CLIがAPI通信とファイル処理を実行します。エージェントのコンピューターに導入して使います。

[デジタル庁の jgrants-mcp-server](https://github.com/digital-go-jp/jgrants-mcp-server) を元にしたコミュニティ版です。デジタル庁の公式CLIではありません。
元のMITライセンスと著作権表示を保持しています。APIから取得する情報・添付資料には別途公式の利用条件が適用されます。

## できること

| コマンド | 処理 |
| --- | --- |
| `jgrants search` | キーワード・地域・業種・利用目的・従業員数・制度名で検索 |
| `jgrants detail ID` | 詳細v2と募集回ごとの条件を取得。v1も明示指定可能 |
| `jgrants files ID` | 公募要領・交付要綱・申請様式を保存し、サイズとSHA-256を返す |
| `jgrants read PATH` | 保存した資料を読む。PDF・Office変換は追加依存で利用 |

基本CLIの実行時依存はHTTPX（SOCKSプロキシ対応を含む）だけです。FastMCP・Webサーバー・文書変換ライブラリは読み込みません。
コマンドは1回処理して終了します。公開APIの利用にAPIキーは不要ですが、実行環境からのHTTPS通信は必要です。

## 導入

Python **3.11以上**が必要です。このフォークをcloneしたディレクトリで実行してください。
PyPIへの公開はしていません。出所を確認せず、同名のPyPIパッケージをインストールしないでください。

```bash
git clone https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
```

### uvでCLIをインストール

```bash
uv tool install .
jgrants --version
jgrants --help
```

PDFを読みたい場合は、代わりに追加依存を含めます。

```bash
uv tool install '.[pdf]' --force
```

Word・Excel・PowerPoint等も変換する場合は `'.[documents]'` を指定します。
DOCX・XLSX・PPTXなど、変換ライブラリが対応する形式が対象です。旧式のDOC・PPT等は変換できない場合があります。
OCRは実装していません。画像だけのPDFや変換に失敗した資料は未確認として扱います。

### pipで作業環境へ入れる

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
jgrants --help
```

Windowsの有効化コマンドは `.venv\Scripts\Activate.ps1` です。
このリポジトリでは `requirements.txt` も基本CLIのみを導入します。

## 基本の使い方

### 1. 検索する

```bash
jgrants search \
  --keyword "研究開発" \
  --area "東京都" \
  --acceptance 1 \
  --limit 20 \
  --json
```

- `--acceptance 1`（既定）は募集期間で絞り込み、`0`は期間で絞り込みません。
- `--keyword` は2〜255文字です。APIへは `keyword / sort / order / acceptance` の4必須項目を送ります。
- `--limit` は取得後の出力件数だけを制限します。APIのページングや通信量削減ではありません。
- 並び順はAPIの返却順を保持します。締切昇順を指定しても順番が一致しない実例を確認したため、先頭N件を「締切が近いN件」とは扱わず、必要な候補の日時を確認してください。
- `--institution` は制度名です。`--purpose`、`--industry`、`--employees` の正式な値は [検索条件リファレンス](../skills/jgrants/references/api-filters.md) を参照してください。
- 空結果は正常です。一度の検索結果は全補助金の一覧ではありません。

```bash
jgrants search --keyword "設備" --industry "製造業" --acceptance 0 --json
```

### 2. 詳細と募集回を確認する

検索結果の `subsidies[].id` を使います。

```bash
jgrants detail "<検索結果のID>" --json
jgrants detail "<検索結果のID>" --api-version 1 --json
```

既定は詳細API **v2** です。`subsidy.workflow[]` に募集回ごとの地域・開始・終了などを保持します。
一つの代表締切へ勝手に集約せず、nullも保持します。
`computed_acceptance_status` は日時から計算した `open / upcoming / closed / unknown` で、申請資格や予算残高を保証しません。
元のタイムゾーン付き日時を残し、欠落・解析失敗を受付中として扱いません。

詳細JSONから添付のBase64本文を除き、`attachments` に名前などのメタデータを返します。
APIからの受信自体に添付本文が含まれることはあります。エラー時のv1への自動切替はしません。

### 3. 資料を保存して読む

```bash
jgrants files "<検索結果のID>" --output ./jgrants-files --json
jgrants read "<files[].pathで返された保存先>" --text
```

`files` は `保存先/補助金ID/` の下に保存します。既存ファイルは上書きしません。
再取得で置換する場合は `--overwrite` を明示します。
同じ応答内の重複ファイル名は連番化し、元の名前も記録します。

保存上限は1ファイル25 MiB・1回100 MiB、APIのJSON応答上限は展開後64 MiBです。
添付データを実行したり、ZIPを自動展開したりしません。
`read` の既定出力はJSON、`--text` を付けた場合だけ本文をそのまま出します。

## Codex・Claude Code・その他のエージェント

このSkillによる検索手順を使う場合は、**CLI本体とSkillを導入します。** CLIは単体でも利用できます。
Skillは通信権限やPythonを用意するものではありません。

このリポジトリ内では `.agents/skills/jgrants` と `.claude/skills/jgrants` が共通の
[Skill](../skills/jgrants/SKILL.md) を参照します。リポジトリでエージェントを起動し、CLIをPATHに通してください。

ほかの作業でも使う場合は、次のいずれかを実行します。既存のSkillは上書きしません。

```bash
python scripts/install_skill.py --agent codex --scope user
python scripts/install_skill.py --agent claude --scope user
```

| 対象 | 個人用配置先 | 呼び出し例 |
| --- | --- | --- |
| Codex | `~/.agents/skills/jgrants/` | `$jgrants 東京都の設備導入向け補助金を調べて` |
| Claude Code | `~/.claude/skills/jgrants/` | `/jgrants 東京都の設備導入向け補助金を調べて` |
| クラウド環境 | その実行環境のリポジトリまたは正式なSkills配布経路 | CLIの導入とAPI宛て通信許可を別途確認 |
| Muse・Dots等 | 各エージェントのSkill読込先 | シェルとネットワークの権限がある環境でCLIを使用 |

Windows等でリポジトリのシンボリックリンクが利用できない場合も、上記スクリプトで個人用配置先へコピーできます。
別のプロジェクトに置く場合は `--scope project --project-dir /path/to/project` を指定します。
Muse・Dotsの個別環境への自動登録や、ローカルSkillのクラウドへの自動同期は行いません。

## JSON・終了コード・通信設定

成功結果は **stdoutにJSON**、失敗は **stderrにJSON** を出し、非ゼロで終了します。
`--help` と `--version` は人が読むテキストです。JSON結果には `schema_version: "1.0"` を付けます。
API取得コマンドには出典・取得日時を、検索結果には検索条件も付けます。`read --text` は本文だけを出力します。

| 終了コード | 意味 |
| --- | --- |
| 0 | 成功。検索0件も成功 |
| 2 | 引数・設定の誤り |
| 3 | 通信、HTTP、応答形式のエラー |
| 4 | 詳細が空、ファイルがない、保存・読み取りに失敗したなど。詳細はerror.codeを参照 |
| 5 | 必要な追加依存が未導入 |
| 130 | 中断 |

HTTP 404そのものはHTTPエラー（3）です。HTTP 200で詳細が空の場合はNOT_FOUND（4）です。

```bash
jgrants --timeout 20 --retries 1 search --keyword "研究開発" --json
```

一時的な通信障害とHTTP 429/502/503/504のみ再試行します。既定2回の追加試行、最初の通信を含め最大3回です。
Retry-Afterが5秒を超える場合は指定より早く再送せず、再試行可能なエラーを返します。
通常のHTTP(S)/SOCKSプロキシ環境設定とTLS証明書検証を尊重します。

`JGRANTS_API_BASE_URL` または `--base-url` でAPIルートを明示変更できます。既定値は
`https://api.jgrants-portal.go.jp/exp` です。テスト用以外では公式URLを使ってください。

公式の10回/秒という上限は、複数プロセスを合わせて守る必要があります。
本ツールにプロセス間の集中レート制限はありません。

## 任意のMCP互換入口

MCPを利用する既存クライアント向けに5ツール・プロンプト・リソースを残しています。
共通処理を使いますが、基本CLIにはMCP依存は不要です。

```bash
python -m pip install -e '.[mcp]'
python -m jgrants_mcp_server.core --transport stdio
```

HTTP方式は次のとおりです。

```bash
python -m jgrants_mcp_server.core --transport http --host 127.0.0.1 --port 8000
```

MCPの `get_subsidy_detail` は旧クライアント向けに詳細v1・自動資料保存の動作を維持します。
この互換入口は従来どおり同名資料を再取得時に置換します。CLIの保存は明示指定なしに置換しません。
MCPの受付状態には正確性のため「受付開始前」「不明」が加わります。
統計は既定検索語「事業」・受付中の検索結果の集計であり、全補助金の統計ではありません。
詳細は [元のREADMEの記録](UPSTREAM_README.md) と [検証記録](VALIDATION.md) を参照してください。

## 開発・検証

```bash
uv venv
uv pip install -e '.[dev]'
uv run pytest -q
uv run ruff check .
uv run python -m build
```

自動テストはMockTransportとローカルの合成APIを使い、公的APIへ大量アクセスしません。
MCPテストはmcp追加依存がある場合のみ実行し、外部HTTPサーバー統合試験は
`MCP_SERVER_URL` を明示した場合だけ実行します。

[検証記録](VALIDATION.md) では実行済みの結果と未検証の環境を分けています。
[API調査](API.md) には公式APIへの少数の実通信結果を記録しています。

## 調査と設計

- [設計と公式ドキュメントの調査](RESEARCH.md)
- [API v1/v2・利用条件・実通信の確認](API.md)
- [Agent Skill](../skills/jgrants/SKILL.md)
- [検証結果と限界](VALIDATION.md)
- [MIT License](../LICENSE)

元の実装を保持した基準コミットは `a3bd8d62076f83d897bd2d6ad8990d568637fc66` です。
出典を付けた調査結果と公募要領を照合し、実際の申請前に公式の最新情報を確認してください。
