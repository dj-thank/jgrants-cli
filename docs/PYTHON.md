# Python互換CLI 0.2.1

Python環境でCLIを使う場合と、既存のMCPクライアントを接続する場合の導入手順です。
Rust版と同じ`search / detail / files / read`、JSON schema 1.0を使います。
基本CLIの実行時依存はHTTPX（SOCKS対応を含む）で、FastMCPや文書変換機能は必要時だけ読み込みます。

検索方法、募集回の扱い、出力・ファイル上限、Skillの配置先は[共通README](../README.md)を参照してください。
Python CLIを使う場合もMCPサーバーは不要です。

## 導入

Python 3.11以上が必要です。PyPIへは公開していないため、このリポジトリから導入します。

```bash
git clone https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
uv tool install .
jgrants --version
jgrants --help
```

版表示は`jgrants 0.2.1`です。Rust版がPATH上で先に見つかる場合は`(Rust)`と表示されます。
意図した実行先をPOSIXでは`command -v jgrants`、PowerShellでは`Get-Command jgrants -All`で確認してください。

uvを使わず、作業用環境へpipで入れることもできます。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/jgrants --version
```

Windowsでは上の実行先を`.venv\Scripts\python.exe`と`.venv\Scripts\jgrants.exe`に置き換えます。

## PDF・Officeを読む場合

既存のuv tool環境へ追加する例です。`--force`は自分が導入した当該ツール環境を更新します。

```bash
uv tool install '.[pdf]' --force
# Word・Excel・PowerPointも必要なら '.[documents]' を指定
```

pip環境では、そのPythonで`python -m pip install '.[pdf]'`または`'.[documents]'`を実行します。
Python版は自身の環境にある変換機能を使います。`JGRANTS_PYTHON`はRust版から変換環境を選ぶ設定であり、
Python CLIの実行環境を切り替えるものではありません。
OCRやすべての旧式Office形式への対応はありません。変換失敗を原文確認済みとして扱わないでください。

## 通信とRust版との差

両実装は公開APIの同じ検索・詳細エンドポイントを使い、失敗時の終了コードとJSONを共通化しています。
次の実装上の違いは残ります。

| 項目 | Rust版 | Python互換版 |
| --- | --- | --- |
| 基本機能の実行環境 | OS・CPUに合う単一バイナリ | Python 3.11以上とHTTPX |
| `--timeout` | 1回の通信試行全体の期限 | 接続・各読み取り等の待ち時間上限 |
| PDF・Office | 分離したPythonプロセスで変換。60秒と出力サイズ上限あり | 自身のPythonプロセス内で追加ライブラリを呼ぶ |
| `JGRANTS_PYTHON` | 追加変換のPythonを指定 | 使用しない |
| MCP互換入口 | なし | 任意の追加依存で利用可能 |

Pythonの`--timeout`は通信全体の総期限ではありません。再試行・待機を含む総所要時間は両実装とも長くなり得ます。
Pythonは単独の`gzip`・`deflate`・`identity`を扱い、圧縮前後のサイズを制限します。
不完全・破損した圧縮応答、非有限数・不正Unicode・過剰に深いJSONは成功結果にしません。

## MCP互換入口

既存クライアント向けの5ツール・プロンプト・リソースを維持しています。

```bash
python -m pip install -e '.[mcp]'
python -m jgrants_mcp_server.core --transport stdio
```

HTTPを選ぶ場合は次のように明示します。

```bash
python -m jgrants_mcp_server.core --transport http --host 127.0.0.1 --port 8000
```

MCPでも資料変換を使う場合は`'.[mcp,pdf]'`または`'.[mcp,documents]'`を導入します。
MCPの`get_subsidy_detail`は旧クライアント向けの詳細v1・自動資料保存・同名資料の置換を維持しています。
CLIの保存は明示の`--overwrite`なしに置換しません。
統計は既定検索語「事業」・受付中の検索結果に対する集計であり、全補助金の統計ではありません。

## 開発・検証

```bash
uv venv
uv pip install -e '.[dev]'
uv run pytest -q
uv run ruff check .
uv run python -m build
```

通常のテストは合成データとローカルHTTPを使います。MCP追加依存がない場合はMCPテストをskipし、
外部MCPサーバーの統合試験は`MCP_SERVER_URL`を明示した場合だけ実行します。
Rustとの入出力比較は[tests_rust](../tests_rust/test_contract.py)、改善内容と実行済み結果は
[品質改善の記録](QUALITY.md)を参照してください。
