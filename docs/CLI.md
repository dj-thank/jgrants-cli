# CLI詳細リファレンス

[README](../README.md)のクイックスタートに続く、v0.4.2の詳細仕様・運用・開発向けの補足です。CLI本体とSkillは同じ公開タグを利用してください。

## PDF・Officeの追加変換環境（必要な場合だけ）

最初に診断すると、不足しているPython環境・補助パッケージ・変換ライブラリと導入手順を確認できます。

```bash
jgrants doctor --format pdf --json
```

`doctor`は外部APIへ通信せず、依存を自動インストールしません。PDF変換が未導入でも検索・詳細・添付保存・
UTF-8読取は使えます。Office資料なら`--format office`を指定します。
診断の終了コード0は診断の完了を意味します。環境の準備状態はJSONの`ready`で判断してください。
`read`の依存不足エラーにも診断コマンドと復旧情報を付けています。

検索や添付保存だけなら、この設定は不要です。[ソースの導入手順](../README.md#導入)でv0.4.2をcloneし、そのルートで実行してください。
Python 3.11以上の別環境へ変換機能を入れます。

```bash
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install '.[documents]'
export JGRANTS_PYTHON="$PWD/.venv-docs/bin/python"
jgrants doctor --format pdf --json
jgrants read --json -- ./jgrants-files/補助金ID/公募要領.pdf
```

PDFだけなら`'.[pdf]'`を指定できます。Windows PowerShellでは次のように設定します。

```powershell
python -m venv .venv-docs
.venv-docs\Scripts\python.exe -m pip install '.[documents]'
$env:JGRANTS_PYTHON = (Resolve-Path .venv-docs\Scripts\python.exe).Path
```

Rust版は文書変換時だけ指定したPythonを分離モードで起動し、shellを経由しません。
作業ディレクトリや`PYTHONPATH`による別モジュールの読込を避けるため、変換機能はそのPython環境へインストールしてください。自動的な依存の追加はしません。
変換処理には60秒、出力には本文32 MiB・エラー256 KiBの上限を設けています。
サイズを検査して読み取った資料のスナップショットを渡すため、読み取り中に元のファイルが変わっても
別の内容を変換しません。中断時は起動した変換プロセスを終了・回収し、一時ファイルを削除します。
DOCX・XLSX・PPTXなど変換ライブラリの対応形式が対象で、旧式のDOC・PPT等は変換できない場合があります。
OCRは実装していません。画像だけのPDFや変換に失敗した資料は未確認として扱います。
部分的に読めたPDFもページごとの情報と警告を返します。全ページに文字があっても、画像・表の完全な読取を保証しません。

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
`interpretation`にも、API掲載手続の日時判定であり、新規応募の受付と資格は`unverified`であると明示します。
元のタイムゾーン付き日時を残し、欠落・解析失敗を受付中として扱いません。

詳細JSONから添付のBase64本文を除き、`attachments` に名前などのメタデータを返します。
APIからの受信自体に添付本文が含まれることはあります。エラー時のv1への自動切替はしません。

### 3. 資料を保存して読む

```bash
jgrants files "<検索結果のID>" --output ./jgrants-files --json
jgrants read --json -- "<files[].pathで返された保存先>"
```

`files` は `保存先/補助金ID/` の下に保存します。既存ファイルは上書きしません。
再取得で置換する場合は `--overwrite` を明示します。
同じ応答内の重複ファイル名は連番化し、元の名前も記録します。

保存上限は1ファイル25 MiB・1回100 MiB・1レコード1,024添付です。
添付件数の上限は詳細のメタデータ生成時にも適用し、超過は`TOO_MANY_ATTACHMENTS`（終了コード4）で返します。
APIのJSON応答上限は展開後64 MiBです。Python互換入口とMCPも同じRustの通信・保存処理を利用します。
添付データを実行したり、ZIPを自動展開したりしません。
`read` の既定出力はJSON、`--text` を付けた場合だけ本文をそのまま出します。
初回はJSONで`sha256`を保存時の値と照合し、`warnings`と抽出範囲を確認してください。
PDFは`page_count`、`pages`（ファイル内1始まり）、`pages_without_text`、`extraction_completeness`を返します。
`--text`はこの情報を省くため、根拠確認後の本文加工向けです。

エージェントは返されたパスを、できるだけ`["jgrants", "read", "--json", "--", path]`のような
引数配列で渡してください。シェルのコマンド文字列へそのまま埋め込むと、ファイル名に含まれる
`$()`などが命令として展開される場合があります。シェル別の引用方法は[Skill](../skills/jgrants/SKILL.md)にあります。

## JSON・終了コード・通信設定

成功結果は **stdoutにUTF-8のJSON**、失敗は **stderrにUTF-8のJSON** を出し、非ゼロで終了します。
`--help` と `--version` は人が読むテキストです。JSON結果には `schema_version: "1.0"` を付けます。
API取得コマンドには出典・取得日時を、検索結果には検索条件も付けます。`read --text` は本文だけを出力します。
Python互換入口のAPI操作もRustのJSON schema 1.0を返します。
UTF-8で忠実に表現できない引数やパスは`INVALID_ARGUMENT`として拒否します。
同じJSONオブジェクト内で項目名が重複するAPI応答は、`INVALID_RESPONSE`として拒否します。
結果・期限・エラーの後ろの値を黙って採用せず、不正応答を正常な検索0件と区別します。
`head`など後段がパイプを閉じた場合は正常終了し、容量不足など出力先の障害は`OUTPUT_ERROR`（4）です。
stderr自体が使えない場合はエラーをstdoutへ混ぜず、終了コードで失敗を通知します。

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

`--timeout`の既定は30秒で、1回の試行の接続から本文の受信完了までを含みます。
Python互換入口とMCPも同じ通信実装を呼びます。再試行と待機を含むコマンド全体が、
この秒数以内に終わるとは限りません。

一時的な通信障害とHTTP 429/502/503/504のみ再試行します。既定2回の追加試行、最初の通信を含め最大3回です。
Retry-Afterが5秒を超える場合は指定より早く再送せず、再試行可能なエラーを返します。
通常のHTTP(S)/SOCKS5プロキシ環境設定、`NO_PROXY`、TLS証明書検証を尊重します。
`SSL_CERT_FILE`・`SSL_CERT_DIR`も扱い、不正な設定値や資格情報をエラーへ露出しません。

`JGRANTS_API_BASE_URL` または `--base-url` でAPIルートを明示変更できます。既定値は
`https://api.jgrants-portal.go.jp/exp` です。テスト用以外では公式URLを使ってください。

公式の10回/秒という上限は、複数プロセスを合わせて守る必要があります。
本ツールにプロセス間の集中レート制限はありません。

## 任意のMCP互換入口

MCPを利用する既存クライアント向けに5ツール・プロンプト・リソースを残しています。
MCPアダプターはPythonが担当し、検索・詳細・添付保存はRust CLIへ委譲します。
Rust CLIをPATHへ配置するか、`JGRANTS_BIN`に実行ファイルのパスを設定してください。
Rust CLIはMCPアダプターを起動・経由しません。

```bash
python -m pip install -e '.[mcp]'
python -m jgrants_mcp_server.core --transport stdio
```

MCPでもPDFやOffice資料を読む場合は、`'.[mcp,pdf]'`または`'.[mcp,documents]'`を導入します。

HTTP方式は次のとおりです。

```bash
python -m jgrants_mcp_server.core --transport http --host 127.0.0.1 --port 8000
```

MCPの `get_subsidy_detail` は旧クライアント向けに詳細v1・自動資料保存の動作を維持します。
内部で`files --include-detail`を使い、1回のAPI取得から詳細と添付を返します。
この互換入口は従来どおり同名資料を再取得時に置換します。CLIの保存は明示指定なしに置換しません。
MCPの受付状態には正確性のため「受付開始前」「不明」が加わります。
統計は既定検索語「事業」・受付中の検索結果の集計であり、全補助金の統計ではありません。
詳細は [元のREADMEの記録](UPSTREAM_README.md) と [検証記録](VALIDATION.md) を参照してください。

## 開発・検証

```bash
cargo fmt --all -- --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo build --release --locked
```

Rustの振る舞いとPython互換入口の委譲をローカルの合成APIで確認します。以下はLinux・macOS向けです。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
JGRANTS_RUST_BIN=target/release/jgrants .venv/bin/python -m pytest tests_rust -q
.venv/bin/python -m pytest -q
.venv/bin/python scripts/check_versions.py
```

通常の自動テストは政府APIへ通信しません。旧Python独立実装とのベンチマークは
[当時のコミットからの再現手順](PERFORMANCE.md#再現方法)を参照してください。

保存はUnixでディレクトリFDを固定し、symlinkと同名ファイルの競合を検査します。
Windowsにもsymlink/reparse point検査と原子的な保存がありますが、祖先ディレクトリの同時差し替えへの耐性はUnixと同じではありません。

[Python版の検証記録](VALIDATION.md)、[Rust版の性能・互換性検証](PERFORMANCE.md)、
[0.4.2の再検証](evaluation/2026-12-07-v0.4.2.md)、[API調査](API.md)で、確認した範囲と未確認事項を分けています。

## 調査と設計

- [設計と公式ドキュメントの調査](RESEARCH.md)
- [0.4.0の保守の境界と移行](ARCHITECTURE.md)
- [Release・Homebrew・cargo-binstall](DISTRIBUTION.md)
- [API v1/v2・利用条件・実通信の確認](API.md)
- [Agent Skill](../skills/jgrants/SKILL.md)
- [0.4.2：不合格ケースの再試行・新しい20ケース・厳格な採点](evaluation/2026-12-07-v0.4.2.md)
- [実際の20ケースによる検索品質評価（2026-12-07、2回）](evaluation/2026-12-07.md)
- [本番利用を想定した根拠確認・独立エージェント試行](evaluation/2026-12-07-readiness.md)
- [Python版の検証結果と限界](VALIDATION.md)
- [Rust版の性能・互換性検証](PERFORMANCE.md)
- [Rust 0.3.1 / Python 0.2.1の品質改善と検証](QUALITY.md)
- [MIT License](../LICENSE)

元の実装を保持した基準コミットは `a3bd8d62076f83d897bd2d6ad8990d568637fc66` です。
出典を付けた調査結果と公募要領を照合し、実際の申請前に公式の最新情報を確認してください。
