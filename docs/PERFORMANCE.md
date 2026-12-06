# Rust CLIの性能検証 — 0.3.1

> これはRust 0.3.1と、独立したPython API実装0.2.1の履歴です。
> 0.4.0以降のPython互換入口はRustへ委譲するため、この比較を現行版の性能差として使いません。
> 旧ベンチマークとPython実装は測定コミットに保存されています。

**Rust版は今回の同一環境比較で、起動・ローカル処理の時間とピークRSSが小さくなりました。**
合成APIから1,000件を取得・整形する処理はPython版182.381 ms、Rust版21.396 msの中央値で、
ピークRSSの中央値はそれぞれ26,288 KiBと7,220 KiBでした。
政府APIの処理時間、MCPとの速度差、エージェントの推論時間は測っていません。

測定時刻は **2026-12-07 06:01:25〜06:02:00 JST**。
全240時間サンプルと40メモリサンプルは [benchmark-results-0.3.1.json](benchmark-results-0.3.1.json)、
実装は [測定コミットのbenchmark_cli.py](https://github.com/dj-thank/jgrants-cli/blob/c7ff436047cc7a3b9f1a97f06c0d5cb5e2e871aa/scripts/benchmark_cli.py) にあります。

## 所要時間

単位はmsです。「中央値の比」はPython中央値をRust中央値で割った値です。

| 対象 | Python 中央値 | Python p95 | Rust 中央値 | Rust p95 | 中央値の比 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 起動して `--help` を出力 | 108.350 | 128.900 | 2.171 | 2.548 | 49.92 |
| 合成APIから1,000件を取得・JSON出力 | 182.381 | 224.205 | 21.396 | 30.710 | 8.52 |
| 同じ検索に人工的な100 ms待機を追加 | 286.370 | 314.311 | 122.005 | 127.705 | 2.35 |
| UTF-8文書1,000行を読取・JSON出力 | 110.048 | 131.711 | 2.869 | 4.500 | 38.35 |

この結果では、短いCLI呼出しの起動負担を減らせています。1,000件検索の短縮は中央値160.984 msでした。
人工的な100 ms待機を含む検索でも短縮はありますが、全体の比は8.52から2.35になります。
通信先やネットワークの待ちが長ければ、実際の利用での短縮率はさらに小さくなります。

`--help`は両実装で文面が異なり、最後の出力はPython 1,289 bytes、Rust 1,000 bytesです。
検索は両方とも1,000件すべてを処理・出力し、通常検索555,520 bytes、待機付き555,528 bytes、
UTF-8読取86,233 bytesで一致しています。ヘルプを除くJSONは件数だけでなく内容全体も照合しています。

## メモリ使用量

所要時間の測定とは別に、各実装・条件を5回ずつGNU timeの`%M`で測りました。
表はピークRSSの中央値、単位はKiBです。1 MiBは1,024 KiBです。

| 対象 | Python ピークRSS中央値 | Rust ピークRSS中央値 | 中央値の削減率 |
| --- | ---: | ---: | ---: |
| 起動して `--help` を出力 | 17,280 | 2,428 | 85.9% |
| 合成APIから1,000件を取得・JSON出力 | 26,288 | 7,220 | 72.5% |
| 同じ検索に人工的な100 ms待機を追加 | 26,352 | 7,276 | 72.4% |
| UTF-8文書1,000行を読取・JSON出力 | 17,920 | 2,812 | 84.3% |

1,000件検索では約25.67 MiBから7.05 MiB、約72.5%の減少でした。
これはLinuxが報告したCLI子プロセスの最大常駐メモリです。ローカルAPIサーバー、計測用Python、
エージェント本体、OS全体、PDF/Office変換のメモリは含めていません。
共有ページやランタイムの構成にも影響されるため、すべての入力・OSで同じ削減率になるとは扱いません。

今回使用したのは[GNU Time](https://www.gnu.org/software/time/) 1.9です。
公式のソースアーカイブから一時ディレクトリにビルドし、`--time-bin /tmp/time`で指定しました。
ソースURLとSHA-256も測定JSONへ記録しています。時間サンプルをGNU timeで包んではいません。

## 実行ファイルと来歴

Rust実行ファイルは **4,484,968 bytes（約4.28 MiB）** です。動的リンクするシステムライブラリは含みません。
Pythonインタープリター単体のサイズは環境全体を表さないため、配布サイズの比として比較していません。

```text
Rust binary SHA-256
03a894857be8021e968727f34a088513945ceffa7d2fd606b1d3f8783a8c777b
```

| 項目 | 条件 |
| --- | --- |
| コードのコミット | `c7ff436047cc7a3b9f1a97f06c0d5cb5e2e871aa` |
| Git tree | `b52a576d64614c600ca93ae35d596b95ccfcbd5c` |
| 作業ツリー | clean。未コミット変更・未追跡ファイル0 |
| CPUの報告名 | INTEL(R) XEON(R) PLATINUM 8573C |
| 実行環境 | Linux 6.18.64、x86_64、glibc 2.41 |
| 利用環境から見えるCPU数 | 9。affinityも9 |
| Rust | CLI 0.3.1、rustc 1.100.1、locked releaseビルド |
| Python | CLI 0.2.1、Python 3.12.16、HTTPX 0.29.0と基本依存のみ |
| 回数 | 時間は各条件・各実装30回、別にウォームアップ各5回、RSS各5回 |
| 実行順 | 時間サンプルはPython先・Rust先を交互。CLI同士は同時に起動しない |
| 入力 | 合成データ1,000件、HTTP応答428,942 bytes、UTF-8文書1,000行 |
| 通信 | loopback HTTP、TLSなし、政府APIへは通信しない |
| 待機条件 | サーバー側で同じ100 msの人工的な待ちを追加 |
| 再試行 | 0回 |
| 時間の範囲 | プロセス起動〜終了とstdout/stderr回収。解析・JSON整形・出力を含む |
| p95 | nearest-rank方式。30サンプルの昇順29番目 |

毎回新しいCLIプロセスを起動していますが、OS・ランタイムのキャッシュは温まった状態です。
マシン起動直後のコールドスタートではありません。API応答は各回取得し、クライアントキャッシュは使っていません。
検索の各条件でHTTP要求数80回は、2実装×（5 warmups＋30時間サンプル＋5 RSS）と一致しています。

## 結果の同等性と再現性

ヘルプ以外は各条件80回の出力を、最初のPythonウォームアップのJSONと比較しました。
除外する項目は`source.retrieved_at`だけです。配列順・型・値・項目の増減も比較し、差があれば失敗します。
この確認は各タイマー停止後に行い、時間の集計へは含めていません。

Git HEAD/tree/dirty、Cargo.lockのハッシュ・主要依存版、実際に測ったPythonの依存版、
RustツールチェーンとバイナリのハッシュをJSONに残しました。
現環境のtoolchain情報は既存バイナリから来歴を逆算するものではありませんが、
今回は上記treeのソースから`cargo build --release --locked`した同じバイナリを測っています。

計測後にOS固有の試験と、Python互換版のWindowsでのパイプ切断判定・stdio初期化順を修正しました。
上表は記録したコミットでの測定値です。後続修正の性能差を測った値としては扱いません。

公開時に変更したのは実行コマンドの絶対パス2か所だけです。リポジトリ相対パスへ置換したことを
`publication_note`に記載し、GNU timeの入手元・ハッシュを追記しました。
サンプル値、集計値、日時、Git情報、バイナリハッシュは変更していません。

## 再現方法

Rustツールチェーンが導入済みの環境で、まず測定コミットを別のworktreeへ取り出します。
現行ブランチには独立したPython API実装や旧比較スクリプトを残していません。

```bash
git worktree add --detach ../jgrants-benchmark-0.3.1 c7ff436047cc7a3b9f1a97f06c0d5cb5e2e871aa
cd ../jgrants-benchmark-0.3.1
cargo build --release --locked
python3 -m venv .venv-bench
.venv-bench/bin/python -m pip install .
.venv-bench/bin/python scripts/benchmark_cli.py \
  --python .venv-bench/bin/python \
  --rust-bin target/release/jgrants \
  --samples 30 --warmups 5 --rows 1000 --include-read \
  --rss-samples 5 --output benchmark-results-local.json
```

GNU timeの場所を指定する場合は`--time-bin /path/to/time`を付けます。
未指定では`/usr/bin/time`、PATHの`gtime`・`time`を探し、GNU版であることを確認します。
利用できない環境ではRSSを未測定と明示し、`--rss-samples 0`なら明示的な無効化として記録します。
Windowsの既定バイナリ名は`jgrants.exe`です。PowerShellでは環境・コマンドのパスを該当形式へ置き換えてください。

## 過去の記録との関係

[0.3.0 / 0.2.0の記録](PERFORMANCE_0.3.0.md)と[当時の全サンプル](benchmark-results.json)は保持しています。
前回はAMD EPYC、今回はIntel Xeonと、実行ホストが異なります。
**前回の絶対時間と今回の絶対時間を引いて、バージョン間の高速化・遅延と判断することはできません。**
比較の対象は、各回の同一ホストにおけるPythonとRustです。

品質改善、3 OSの契約テスト、Skill試行の結果は[QUALITY.md](QUALITY.md)を参照してください。
