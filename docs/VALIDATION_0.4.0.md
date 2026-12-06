# 0.4.0の検証記録

実施日：2026年12月7日（日本時間）。Rust CLIとPython補助パッケージは0.4.0。
この版ではAPI実装をRustへ集約したため、過去の二言語実装のテスト件数とは単純比較しません。

## ローカルの確認

| 対象 | 結果 |
| --- | --- |
| Rust単体テスト | 52件成功 |
| Rust直接実行とPython移行入口の統合テスト | 134件成功 |
| Python補助機能・MCP・配布・Skill配置 | 114件成功、1件skip |
| rustfmt / Clippy（警告をエラーとして扱う） | 成功 |
| Ruff / git diff --check | 成功 |
| Cargo.lock・uv.lock・Python/Rust版と役割のチェック | 成功 |
| uv lock --check --offline | 成功 |
| Pythonのsdistとwheelのビルド | 成功。旧APIモジュール・同名jgrants入口・基本HTTP依存がないことを確認 |

ローカルはLinux x64、Rust1.100.1、Python3.12.16、FastMCP2.12.4。
skipは明示した外部MCPサーバーを必要とする試験。FastMCPの依存由来の非推奨警告が2件あり、失敗ではない。
通常の試験はローカルの合成API・偽の子プロセス・一時ファイルを使い、政府APIへ通信しない。

## 主要な回帰確認

- APIの検索条件・受付状態・添付処理はRustだけが担当し、Python移行入口を通っても同じ結果を返す。
- `files --include-detail`はv1/v2とも1回のGETで、保存した資料と同じ応答の詳細を返す。
  詳細中のBase64を除き、保存ファイルのサイズ・SHA-256が一致する。
  不正なworkflowは保存前に拒否する。
- 古いPython版やRust0.4.0未満をバックエンドに誤選択した場合は、移行を案内する。
  Python入口を誤って再帰呼出ししない。
- Python→Rustの出力上限、タイムアウト、中断、MCP呼出しのキャンセルで子プロセスを終了・回収する。
- `doctor`の部分導入、不在Python、不正プロトコル、古いPython、出力上限、期限、エラー情報の秘匿。
- `read`の不足エラーが復旧用の引数配列を返す。`--`以後のファイル名やUnicodeを正しく扱う。
- 配布アーカイブは3ターゲット分の名前、版、ソースコミット、内外のSHA-256を照合する。
  欠落・改変・別コミットの場合は配布メタデータの生成を拒否する。

## 実資料の変換

前回取得済みの実PDFと実DOCXを使い、新しい専用Python変換モジュール経由で再確認した。
この確認では政府APIへの追加通信は行っていない。

- PDF：8,085文字。DOCX：1,032文字。
- 元ファイルのパスを保持し、検査済みスナップショットを変換する。
- `JGRANTS_BIN`に存在しない実行先を指定した状態でも変換でき、PythonからRustへの呼戻しに依存しない。
- 旧0.2.1の文書環境では専用モジュールが不足と診断され、補助パッケージを0.4.0へ更新後、
  PDF/Officeの利用可否と変換を確認できた。

## 配布時の確認

**[Release CLI run 47716246729](https://github.com/dj-thank/jgrants-cli/actions/runs/47716246729)の全12ジョブが成功。**
[v0.4.0](https://github.com/dj-thank/jgrants-cli/releases/tag/v0.4.0)を公開した。
Releaseのソースコミットは`10de2fc6132042547fd7d3460ac6ced608b562ce`。
Gitタグ、Releaseのtarget、全アーカイブのBUILD.jsonがこのコミットを指す。

| 環境 | Rust単体 | Rust/Python移行入口の統合 |
| --- | --- | --- |
| Linux x64（Ubuntu22.04） | 52件成功 | 134件成功 |
| macOS ARM64 | 52件成功 | 126件成功、8件skip |
| Windows x64 | 46件成功 | 121件成功、13件skip |

skipはPOSIXシグナル、`/dev/full`、Unixのファイルディスクリプター等に依存する対象。
全OSで静的検査、ネイティブ実行、アーカイブ作成も成功した。
Python3.11・3.12・3.13、FastMCP2.12.4・3系の別5ジョブも成功。

公開後に次を確認した。

- **Homebrew（macOS ARM64）**：Releaseから取得したformulaを一時tapへ配置し、
  公開URLのアーカイブを`brew install`。`brew test`で版表示と日本語文書読取が成功。
  [ジョブ](https://github.com/dj-thank/jgrants-cli/actions/runs/47716246729/job/146294159370)
- **cargo-binstall1.29.0（Linux x64）**：公開Gitタグからworkspace内のCargo.tomlを解決。
  `--strategies crate-meta-data`でソースコンパイルを使わず導入し、0.4.0の版表示・日本語読取が成功。
  [ジョブ](https://github.com/dj-thank/jgrants-cli/actions/runs/47716246729/job/146294159480)
- 生成済みformulaを取得し、GitHubのRelease assetが報告するSHA-256と一致することを検査して
  `Formula/jgrants.rb`へ配置した。SHA-256は`a7917e0525aa91dfc448b8780d251acb44afb4bf8352d14a894dffb19df43f15`。
- 公開した[release manifestのコピー](releases/v0.4.0-manifest.json)も保存した。
  バイナリを再ビルド・置換せず、mainへ追加したものはformulaとこの検証記録である。

## 制約

OCR、すべてのPDF・Officeでの抽出品質、Muse・Dotsの個別環境への導入は検証していない。
Windows/macOSの実行はCIで確認する。全OS・全形式・全入力に対する保証ではない。
0.4.0の速度は測定しておらず、[0.3.1の数値](PERFORMANCE.md)は当時の実装の履歴として扱う。
