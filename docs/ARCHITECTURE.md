# 0.4.0の保守の境界と移行

**JグランツAPIの実装はRust CLIに一本化する。Pythonは文書変換とMCP互換を担当する。**
この境界は説明だけでなくコードにも適用した。Pythonの独立したHTTPクライアント、API結果整形、
Base64添付の保存実装を削除し、互換入口から同じRust実行ファイルを呼ぶ。
過去の実装と測定結果はGit履歴に残す。

## 各層の責務

| 層 | 担当 | 担当しない処理 |
| --- | --- | --- |
| Rust `jgrants` | APIパス・検索条件、通信・再試行、JSON検証、募集回の状態、添付保存、UTF-8読取、変換環境診断 | MCPの待受、Python依存の自動導入 |
| Python `converter` | PDF/Office抽出、依存の診断、ローカル文書の検査 | JグランツAPI通信、Rustへの呼戻し |
| Python `bridge` | Rust実行先の選択、引数配列による起動、時間・出力上限、JSONプロトコル検査 | API仕様・検索条件・受付判定の独立実装 |
| Python MCP | 既存のツール・プロンプト・リソース、旧クライアント向け形式への変換 | APIや添付保存処理の複製 |
| Agent Skill | 調査の進め方、原文確認、出典・未確認事項、導入・復旧の参照 | 実行環境や通信権限の自動準備 |

Rust CLIはMCPを起動せず、そのまま公開APIへアクセスする。MCPクライアントが必要な場合だけ
Pythonのアダプターを別途起動する。文書変換はRustからPythonへの一方向の呼出しで、
Pythonの変換モジュールはRustを呼ばないため循環しない。

## APIが変わったとき

APIパス、パラメーター、応答構造、受付状態、添付形式の変更は、原則として
`crates/jgrants-cli/src/client.rs`、`service.rs`、`files.rs`とRust・入出力のテストで対応する。
Python側の変更が必要なのは、公開CLIのJSON契約やMCPの公開形式を変更する場合、または文書変換の変更時。

`files --include-detail`は一度取得した応答から、添付を保存し、Base64を除いた詳細を同時に返す。
既定の`files`出力は従来どおりで、このオプションだけが`subsidy`を追加する。
MCPの`get_subsidy_detail`はこれを使い、詳細v1と自動保存という従来の動作を1回のAPI取得で保つ。
別々に詳細と資料を取得して、時点の違う内容を組み合わせることも避けられる。

## 版とプロトコル

- Rust本体、Python補助パッケージ、Cargo.lock、uv.lockは協調リリース **0.4.0** にそろえる。
- `scripts/check_versions.py`をCIとリリース時に実行し、版の不一致、Python側の同名コマンド、
  基本依存への通信ライブラリの復活、独立APIモジュールの復活を検査する。
- CLIのJSON schemaは **1.0**。Python変換プロトコルも独立に **1.0** を持つ。
  パッケージ版が同じことと、プロトコルが互換であることを混同しない。
- 過去のRust/Python性能比較は当時の独立実装の記録。現行Python入口を測って、
  独立したPython API実装との比較と呼ばない。

## 0.2系Python版からの移行

0.4.0は0.xの構成変更を含む。PythonだけでAPI操作・MCP検索を実行する構成からは、Rustバイナリの導入が必要。
文書変換だけを使うPython環境にはRustは不要。

1. GitHub Releases、Homebrew、cargo-binstall、またはソースビルドでRust CLIを配置する。
2. `jgrants --version`が`jgrants 0.4.0 (Rust)`になることを確認する。
   旧Python環境が先に見つかる場合は、実行パスを確認してPATHを設定する。
3. Python補助機能を使う環境だけパッケージを更新する。Pythonのコマンド名は`jgrants-support`で、
   新規導入時にRustの`jgrants`を上書きしない。
4. MCPや旧Pythonコマンドを使う場合は、PATHまたは`JGRANTS_BIN`でRustを指定する。
   `python -m jgrants_mcp_server.cli search ...`等の入口はRustへ委譲する。
5. PDF/Officeを読む場合は`JGRANTS_PYTHON`に変換環境を指定し、`jgrants doctor`で確認する。

Pythonの既存パッケージ名`jgrants-cli`はソース導入との互換のため維持する。
`jgrants_mcp_server.client` / `service`を直接importしていた独自プログラムは、公開CLIのJSON入口へ移行する。
旧Pythonのタイムアウトは待ち時間単位だったが、0.4.0のAPI操作はRustの1通信試行全体の期限へ統一される。

## 環境が足りないとき

`jgrants doctor --format pdf --json`はオフライン診断を行い、`ready`と不足、復旧情報を返す。
診断が完了していれば終了コード0なので、準備状態は`ready`を見る。`--format text`はPythonを起動しない。
API疎通や、任意のPDFを正しく抽出できることを確認するコマンドではない。

`read`の`MISSING_DEPENDENCY`にも、診断コマンド、対象版のソースURL、仮想環境の作成と導入の引数、
`JGRANTS_PYTHON`の指定例を返す。これらは案内データで、自動実行しない。
準備できない環境では検索・詳細・保存・UTF-8読取を続け、読めていない公募要領を未確認と記録する。
OCRや別のPDFエンジンへの暗黙の切替は行わず、抽出できていないものを成功と扱わない。

## 検証の分担

Rustの単体テストと合成APIに対する入出力テストで、API・保存の振る舞いを検査する。
Pythonテストは変換、プロセス境界、MCP互換形式を検査する。
`tests_rust`のPythonパラメーターは同じRustに委譲する入口の試験で、独立実装間の比較ではない。
通常のCIは政府APIへアクセスしない。

導入方法は [README](../README.md)、Pythonの詳細は [PYTHON.md](PYTHON.md)、
配布と公開手順は [DISTRIBUTION.md](DISTRIBUTION.md) を参照。
