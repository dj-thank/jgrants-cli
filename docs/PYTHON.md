# Python補助パッケージ 0.4.0

**公開APIとCLI本体はRustに集約しました。** PythonはPDF/Office変換、既存MCPクライアント向けの変換層、旧コマンド呼出しの移行入口を担当します。Python側に独立したHTTPクライアントやAPIレスポンス整形処理はありません。

RustとPython補助パッケージは0.4.0として同時にリリースします。JSON schemaは1.0、文書変換プロトコルも1.0です。パッケージの版と、互換性を表すプロトコルの版は別です。

## 保守する境界

| 処理 | 実装・保守場所 |
| --- | --- |
| APIのURL・検索条件・入力検証・再試行・通信上限 | Rust `client.rs` |
| 検索・詳細・募集回の状態判定・出典・JSON出力 | Rust `service.rs` |
| 添付の解釈・名前・保存・ハッシュ・上書き制御 | Rust `files.rs` |
| 通常の`jgrants`コマンド・Skill向けの操作 | Rust CLI |
| PDF/Office変換、変換環境の診断 | Python `files.py` / `converter.py` |
| 旧MCPのツール名・引数・結果表示・統計 | Python `core.py`。API取得はRustへ委譲 |
| PythonからRustを呼ぶ実行・入出力制限 | Python `bridge.py` |

API変更時はまずRustを変更します。MCP独自の表示形式が変更を必要とする場合だけ、Pythonの薄い変換層も調整します。旧Python実装とそのテスト・性能測定はGitの履歴に残ります。0.4.0のPython移行入口を「別実装」として性能比較しません。

## 導入

基本の検索・詳細・保存にはPythonを導入する必要がありません。[共通README](../README.md)の手順でRust CLIを導入してください。Python補助が必要な場合はPython 3.11以上を使います。PyPIへは公開していないため、このリポジトリから導入します。

```bash
git clone https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
python3 -m venv .venv
.venv/bin/python -m pip install '.[pdf]'
.venv/bin/jgrants-support --version
.venv/bin/jgrants-support doctor
```

Office文書も必要な場合は`'.[documents]'`を指定します。Windowsでは実行先を`.venv\Scripts\python.exe`と`.venv\Scripts\jgrants-support.exe`に置き換えます。基本パッケージの実行時依存はPython標準ライブラリのみです。

### 0.2.xからの移行

Pythonパッケージ名は既存導入との互換性のため`jgrants-cli`のままですが、Pythonが配置する実行コマンドは**`jgrants-support`**へ変更しました。Rustの`jgrants`と同名のコマンドを新たに配置しません。同じPython環境で更新してください。

```bash
python -m pip install --upgrade '.[documents]'
```

別のPython環境に古い`jgrants`が残っている場合は、POSIXでは`command -v jgrants`、PowerShellでは`Get-Command jgrants -All`で確認し、その環境で古いパッケージを更新するか、Rust CLIの実行先を明示してください。Python補助からRustを呼ぶときは、版表示が`jgrants 0.4.0 (Rust)`以上であることも確認します。古いPython版へ黙って委譲することはありません。

```bash
export JGRANTS_BIN="$HOME/.local/bin/jgrants"
export JGRANTS_PYTHON="$PWD/.venv/bin/python"
```

`JGRANTS_BIN`は**Python→Rust**の実行先、`JGRANTS_PYTHON`は**Rust→Python変換**の実行先です。どちらもコマンド文字列ではなく、実行ファイルを1つ指定します。

## 文書変換プロトコル

Rustは次の専用入口を分離Pythonプロセスで実行します。`-I`は作業ディレクトリや`PYTHONPATH`から別パッケージを読み込まないための指定です。この入口はRustを呼び返しません。

```bash
python -I -X utf8 -m jgrants_mcp_server.converter doctor
python -I -X utf8 -m jgrants_mcp_server.converter read '/absolute/path/公募要領.pdf'
```

`doctor`はPython・補助パッケージの版、変換プロトコル、PDF/Officeの利用可否と不足モジュール名をJSONで返します。外部通信や自動インストールは行いません。PDFのみの環境ではOfficeが利用不可と表示されますが、PDFの利用を妨げません。

`read`はschema 1.0の文書JSON、`--text`指定時は本文を返します。旧入口の`python -m jgrants_mcp_server.cli read ...`も変換入口への別名として利用できます。OCRやすべての旧式Office形式への対応はありません。空の抽出結果や変換失敗を原文確認済みとして扱わないでください。

## 旧Pythonコマンドの移行入口

既存の呼出しを段階的に更新するため、`python -m jgrants_mcp_server.cli search ...`等はRustへ引数を渡します。API用の引数定義をPython側に複製しないため、検証と実行結果はRustが担当します。通常は直接`jgrants`を実行してください。

- `jgrants-support --help / --version / doctor / read`はRust未導入でも利用できます。
- その他のコマンドはRust 0.4.0以上が必要です。
- Rustの選択順は`JGRANTS_BIN`、次にPATH上の`jgrants`です。自動取得は行いません。
- Python→Rustの標準出力は64 MiB、標準エラーは1 MiBまでです。
- 子プロセスの実行上限は既定300秒。必要な場合だけ`JGRANTS_BRIDGE_TIMEOUT`を1〜3600秒で設定します。
- `--timeout`はRustの通信1試行全体の期限です。再試行を含む所要時間と、上記のプロセス全体の上限は別です。
- シェルを介さず引数配列を渡し、出力上限・実行期限に達した子プロセスは終了・回収します。

## MCP互換入口

既存クライアント向けの5ツール・プロンプト・リソースを維持しています。API処理にRustが必要です。`ping`とツール一覧の確認は外部APIを呼びません。

```bash
python -m pip install '.[mcp,documents]'
python -m jgrants_mcp_server.core --transport stdio
```

HTTPを選ぶ場合は次のように明示します。

```bash
python -m jgrants_mcp_server.core --transport http --host 127.0.0.1 --port 8000
```

`get_subsidy_detail`は旧クライアント向けの詳細v1・自動資料保存・同名資料の置換を維持します。内部ではRustの`files --api-version 1 --include-detail --overwrite`を1回実行し、**1回のAPI応答に含まれる詳細と添付**を使います。通常のCLI保存は明示の`--overwrite`なしに置換しません。

統計は検索語「事業」・受付期間フィルター1の検索結果に対するMCP独自の集計です。全補助金の統計ではありません。API失敗は従来の`error`文字列と、構造化した`error_details`を返します。

## 開発・検証

```bash
python -m pip install -e '.[dev]'
python -m pytest -q
python -m ruff check .
python -m build
```

通常のPython単体テストは合成データ、偽の子プロセス、ローカル文書を使い、Rustや外部APIを必要としません。Rustを実際に呼ぶ移行入口の統合試験は`JGRANTS_BIN`を設定すると実行します。MCP追加依存がない場合はMCPテストをskipし、外部MCPサーバーの試験は`MCP_SERVER_URL`を明示した場合だけ実行します。

RustとPython移行入口の契約試験は[tests_rust](../tests_rust/test_contract.py)にあります。新しいAPI仕様・エラー条件はRust側で検証し、Python側では委譲、変換、MCP互換の境界を検証します。
