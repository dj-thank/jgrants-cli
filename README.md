# Jグランツ — CLI for Agents + Agent Skills

**Rust製のCLIでJグランツ公開APIを直接使い、Agent Skillsで調査手順を再利用するプロジェクトです。**
Codex、Claude Code、シェルを使えるエージェントのコンピューターで動きます。
MCPサーバー・待受ポート・APIキーは不要です。

- **CLI for Agents:** JSON出力、明確な終了コード、`--help`を備え、必要な処理を1回実行して終了します。
- **Agent Skills:** 検索を広げる手順、募集回・公募要領の確認、出典と未確認事項の示し方を教えます。

**0.4.0から、API通信・検索条件・結果整形・添付保存の実装をRustへ集約しました。**
PythonはPDF/Office変換、MCP互換アダプターと旧コマンドからRustへの橋渡しを担当します。
CLIとPython補助パッケージは同じ版でリリースし、版の不一致をCIで検査します。
役割と移行手順は [保守の境界](docs/ARCHITECTURE.md) を参照してください。

[digital-go-jp/jgrants-mcp-server](https://github.com/digital-go-jp/jgrants-mcp-server) を元にしたコミュニティ版です。
デジタル庁の公式CLIではありません。元のMITライセンスと著作権表示を保持しています。
APIから取得する情報・添付資料には別途公式の利用条件が適用されます。

## できること

| コマンド | 処理 | Rust版の実行時依存 |
| --- | --- | --- |
| `jgrants search` | キーワード・地域・業種・利用目的・従業員数・制度名で検索 | Python不要 |
| `jgrants detail ID` | 詳細v2と募集回を取得。v1も明示指定可能 | Python不要 |
| `jgrants files ID` | 資料を保存し、サイズとSHA-256を返す | Python不要 |
| `jgrants read PATH` | UTF-8テキストを読む | Python不要 |
| `jgrants read PATH`（PDF・Office） | 既存の文書変換機能を必要時だけ呼び出す | 任意のPython変換環境 |
| `jgrants doctor --format pdf` | 文書変換環境と復旧手順をJSONで確認 | 外部APIへ通信しない |

Rust CLI本体は単一の実行ファイルです。標準のTLS証明書・ネットワーク設定を使い、HTTPS通信が必要です。
Rustへの移植は、起動・ローカル処理・メモリ・配布を改善するためのものです。
外部API自体の応答速度は変えられません。比較条件と実測結果は [性能検証](docs/PERFORMANCE.md) を参照してください。

旧Rust 0.3.1と旧Python実装0.2.1を同じLinux環境で各30回測った中央値は、`--help`が108.35 msから2.17 ms、
ローカルの合成APIで1,000件を取得・JSON出力する処理が182.38 msから21.40 msでした。
別に各5回測った検索時のピークRSS中央値は26,288 KiBから7,220 KiBでした。
OSのキャッシュが温まった新規プロセスでの比較であり、本番APIの速度やMCPとの速度差を示すものではありません。
0.4.0のPython互換入口は同じRustを呼ぶため、上記は現行の二つのAPI実装を比較した値ではありません。

## 導入

### Rust環境なしで導入する

[GitHub Releases](https://github.com/dj-thank/jgrants-cli/releases/latest)から、OS・CPUに合うアーカイブを取得します。
Linux x64、Apple SiliconのmacOS、Windows x64が対象です。検索等の基本機能にはPythonも不要です。
アーカイブには実行ファイル、同じ版のSkill一式、`LICENSE`、`INSTALL.txt`、`SHA256SUMS`を同梱し、配布ファイル自体の
SHA-256も公開します。検証・配置方法、対応OS、`cargo-binstall`は [配布・導入ガイド](docs/DISTRIBUTION.md) を参照してください。

Homebrewを利用する場合は、このリポジトリをtapとして登録します。

```bash
brew tap dj-thank/jgrants https://github.com/dj-thank/jgrants-cli
brew install dj-thank/jgrants/jgrants
jgrants --version
```

Homebrew本体が導入済みである必要があります。公式Homebrew/coreへの登録ではなく、このプロジェクトのtapです。

### ソースからRust版を入れる

[Rust公式のrustup](https://rust-lang.org/tools/install/)を導入した環境で実行します。
使用するツールチェーンは`rust-toolchain.toml`で固定しています。初回はコンパイルが必要です。

```bash
git clone --branch v0.4.2 --depth 1 https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
cargo install --locked --path crates/jgrants-cli
jgrants --version
jgrants --help
```

`jgrants --version`が`jgrants 0.4.2 (Rust)`を返すことを確認してください。
0.4系のPython補助パッケージは`jgrants-support`を使い、Rustの`jgrants`を上書きしません。
0.2系のPython版が別の環境に残っている場合は、PATHで先に見つかる方が使われるため、
実行先を確認してから [移行手順](docs/PYTHON.md) に従ってください。
Rustの標準インストール先は`~/.cargo/bin`（Windowsでは`%USERPROFILE%\.cargo\bin`）です。

crates.io・PyPIへの公開はしていません。Python補助機能は [Pythonの役割と導入手順](docs/PYTHON.md) を参照してください。

### PDF・Officeの追加変換環境（必要な場合だけ）

最初に診断すると、不足しているPython環境・補助パッケージ・変換ライブラリと導入手順を確認できます。

```bash
jgrants doctor --format pdf --json
```

`doctor`は外部APIへ通信せず、依存を自動インストールしません。PDF変換が未導入でも検索・詳細・添付保存・
UTF-8読取は使えます。Office資料なら`--format office`を指定します。
診断の終了コード0は診断の完了を意味します。環境の準備状態はJSONの`ready`で判断してください。
`read`の依存不足エラーにも診断コマンドと復旧情報を付けています。

検索や添付保存だけなら、この設定は不要です。上の手順でリポジトリをcloneし、そのルートで実行してください。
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
- `--institution` は制度名です。`--purpose`、`--industry`、`--employees` の正式な値は [検索条件リファレンス](skills/jgrants/references/api-filters.md) を参照してください。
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
`$()`などが命令として展開される場合があります。シェル別の引用方法は[Skill](skills/jgrants/SKILL.md)にあります。

## Codex・Claude Code・その他のエージェント

このSkillによる検索手順を使う場合は、**CLI本体とSkillを導入します。** CLIは単体でも利用できます。
SkillはCLI本体やネットワーク権限を用意するものではありません。

**CLIとSkillは同じ公開タグの組み合わせを使ってください。** v0.4.2のネイティブアーカイブには
`skills/jgrants`と配置スクリプトを同梱し、各ファイルのSHA-256を`BUILD.json`に記録しています。
Homebrewでは`$(brew --prefix jgrants)/share/jgrants/`の下に同じ内容を配置します。
`cargo-binstall`はバイナリのみを配置するので、Skillは同じタグのアーカイブかソースから取得してください。

このリポジトリ内では `.agents/skills/jgrants` と `.claude/skills/jgrants` が共通の
[Skill](skills/jgrants/SKILL.md) を参照します。リポジトリでエージェントを起動し、CLIをPATHに通してください。

ほかの作業でも使う場合は、`skills/jgrants`フォルダーを下表の配置先へコピーします。
Pythonがある環境では、次の配置スクリプトも使えます。既存のSkillは上書きしません。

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

Skillは[主張ごとの根拠確認](skills/jgrants/references/evidence-record.md)に従い、
所在地・対象者・経費・申請段階・新規公募期限・金額を、同じ募集回の原文と対応させます。
利用者の条件不足は「条件次第」、原文不足や矛盾未解消は「未確認」として残します。
最終的な申請資格・採択・支給を自動判定する機能ではありません。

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
詳細は [元のREADMEの記録](docs/UPSTREAM_README.md) と [検証記録](docs/VALIDATION.md) を参照してください。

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
[当時のコミットからの再現手順](docs/PERFORMANCE.md#再現方法)を参照してください。

保存はUnixでディレクトリFDを固定し、symlinkと同名ファイルの競合を検査します。
Windowsにもsymlink/reparse point検査と原子的な保存がありますが、祖先ディレクトリの同時差し替えへの耐性はUnixと同じではありません。

[Python版の検証記録](docs/VALIDATION.md)、[Rust版の性能・互換性検証](docs/PERFORMANCE.md)、
[0.4.2の再検証](docs/evaluation/2026-12-07-v0.4.2.md)、[API調査](docs/API.md)で、確認した範囲と未確認事項を分けています。

## 調査と設計

- [設計と公式ドキュメントの調査](docs/RESEARCH.md)
- [0.4.0の保守の境界と移行](docs/ARCHITECTURE.md)
- [Release・Homebrew・cargo-binstall](docs/DISTRIBUTION.md)
- [API v1/v2・利用条件・実通信の確認](docs/API.md)
- [Agent Skill](skills/jgrants/SKILL.md)
- [0.4.2：不合格ケースの再試行・新しい20ケース・厳格な採点](docs/evaluation/2026-12-07-v0.4.2.md)
- [実際の20ケースによる検索品質評価（2026-12-07、2回）](docs/evaluation/2026-12-07.md)
- [本番利用を想定した根拠確認・独立エージェント試行](docs/evaluation/2026-12-07-readiness.md)
- [Python版の検証結果と限界](docs/VALIDATION.md)
- [Rust版の性能・互換性検証](docs/PERFORMANCE.md)
- [Rust 0.3.1 / Python 0.2.1の品質改善と検証](docs/QUALITY.md)
- [MIT License](LICENSE)

元の実装を保持した基準コミットは `a3bd8d62076f83d897bd2d6ad8990d568637fc66` です。
出典を付けた調査結果と公募要領を照合し、実際の申請前に公式の最新情報を確認してください。


