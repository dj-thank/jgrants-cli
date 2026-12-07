# テストの実行方法

Rust CLIとPython補助機能の通常のテストには、MCPサーバーも公式APIへの通信も必要ありません。
Python 3.11以上を使い、リポジトリのルートで実行します。

## Python補助機能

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
Rustへの委譲をモックし、待受ポートは使いません。FastMCP 2.12.4と3系をCIの別ジョブで確認します。

## テストの分担

| ファイル | 主な確認対象 |
| --- | --- |
| `test_bridge.py` | Rustの選択、旧Python版の誤選択、出力・時間上限、中断、JSONプロトコル |
| `test_converter.py` | Python文書変換の診断・復旧、専用プロトコル、旧read入口 |
| `test_files.py` | ローカル文書のサイズ・読取・検査済み内容の変換 |
| `test_office_conversion.py` | 実際のDOCX・XLSX・PPTX変換、日本語本文・入力ハッシュ・読取範囲の警告 |
| `test_cli.py` | Python移行入口、ローカル合成API、JSON・終了コード。API統合は`JGRANTS_BIN`指定時 |
| `test_mcp.py` | 5ツール・2プロンプト・リソース、v1互換、添付保存、ファイル読取とエラー |
| `test_core.py` | 明示的に指定した既存HTTP MCPサーバーへの疎通 |
| `test_package_artifact.py` / `test_release_bundle.py` | 配布ファイル・チェックサム・対象版とソースコミット |
| `test_evaluation_protocol.py` | 不正JSON、失敗と0件の区別、部分読取、評価取得の重複防止 |
| `test_evidence_scoring.py` | 保存回答の全分類、欠落、未知引用、見落とした候補、早すぎる除外、必要な根拠の組合せ |
| `test_evidence_scoring_io.py` | 重複JSONキー・非有限値・過剰な入れ子・構造不正の拒否、入力の保護、レポート書込失敗 |

API仕様はRustが担当します。Pythonの独立したAPI実装と旧性能比較のテストはGit履歴に残しています。

## 実PDFとエージェント回答

`'.[dev,documents]'`を入れたCIでは、pdfplumberで実際の2ページPDFを変換し、
画像ページの未抽出が`partial`として返ることを検証します。通常の依存だけの環境ではこの実変換テストをskipします。
同じdocumentsジョブでは、生成した小さなDOCX・XLSX・PPTXを実ライブラリで変換します。
日本語と数値を含む本文、元資料のSHA-256、Officeの抽出範囲が`unknown`であることを確認します。
画像・複雑な表・全Office形式を完全に読めるという試験ではありません。
Skillを使うエージェントの実際の回答はpytestから生成しません。
保存済み回答の機械採点と、原文を読む独立レビューを分け、手順を[eval/README](../eval/README.md)に記載しています。

## Rust本体とPython移行入口

```bash
cargo test --locked
cargo build --release --locked
JGRANTS_RUST_BIN=target/release/jgrants python -m pytest tests_rust -q
JGRANTS_BIN="$PWD/target/release/jgrants" python -m pytest -q
python scripts/check_versions.py
```

`tests_rust`は同じRustに対する直接実行とPython経由の振る舞いを確認する試験です。
独立した二つのAPI実装の比較ではありません。診断コマンドの公開JSONと、
`files --include-detail`の1回取得・資料保存・Base64除去も確認します。
Windowsではバイナリ名を`jgrants.exe`へ変更し、環境変数をPowerShellの構文で設定してください。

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
