# テストの実行方法

基本CLIのテストには、MCPサーバーも公式APIへの通信も必要ありません。
Python 3.11以上を使い、リポジトリのルートで実行します。

## 基本CLI

```bash
python -m pip install -e '.[dev]'
python -m pytest -q
ruff check .
```

FastMCP未導入時は任意のMCPテストをスキップします。外部HTTPサーバーの統合試験も、環境変数を指定しない限りスキップします。

## 任意のMCPアダプター

```bash
python -m pip install -e '.[dev,mcp]'
python -m pytest -q
```

`test_mcp.py`はFastMCPのインプロセスクライアントで、ツール・プロンプト・リソースと互換動作を確認します。
APIへの要求はモックし、待受ポートは使いません。FastMCP 2.12.4と3系をCIの別ジョブで確認します。

## テストの分担

| ファイル | 主な確認対象 |
| --- | --- |
| `test_client.py` | 必須引数、v1/v2パス、応答形式、サイズ上限、タイムアウト・再試行、プロキシ・証明書設定エラー |
| `test_service.py` | 検索条件・出典、出力件数、募集回・null保持、日時と受付状態、詳細IDの整合性 |
| `test_files.py` | 添付の配列・object・null、Base64、サイズ上限、保存先、上書き、重複名、シンボリックリンク、読取失敗 |
| `test_cli.py` | 実際のサブプロセス、ローカル合成API、JSON・終了コード、CLIからの任意依存の分離 |
| `test_mcp.py` | 5ツール・2プロンプト・リソース、v1互換、添付保存、ファイル読取とエラー |
| `test_core.py` | 明示的に指定した既存HTTP MCPサーバーへの疎通 |

## 外部HTTP MCPの統合試験（明示指定のみ）

手元でHTTP MCPサーバーを起動して確認する場合に限り、別端末で次を実行します。

```bash
python -m jgrants_mcp_server.core --transport http --host 127.0.0.1 --port 8000
```

```bash
MCP_SERVER_URL=http://127.0.0.1:8000/mcp python -m pytest tests/test_core.py -q
```

この試験はサーバー経由で公式APIへ検索要求を送ります。通常の自動テストやCIはこの環境変数を設定しません。
今回の実行結果、追加依存の実動作、公式APIへの少数の実通信については [検証記録](../docs/VALIDATION.md) を参照してください。
