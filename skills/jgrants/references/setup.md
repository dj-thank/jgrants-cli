# CLIの導入・復旧

CLIが見つからない、別の実装が起動する、文書変換に必要な依存がない場合に読む。
このSkillは手順と参照資料だけを配布する。CLI本体やPython環境を自動的に導入しない。
依頼で認められた導入・設定変更だけを行い、許可や環境が足りない場合は具体的な不足を伝える。

配布元はコミュニティ版の [dj-thank/jgrants-cli](https://github.com/dj-thank/jgrants-cli)。
デジタル庁の公式CLIではない。最新版の手順は同リポジトリの
[README](https://github.com/dj-thank/jgrants-cli#readme)で確認できる。
コピーされたSkillからも、上のURLで元のリポジトリを特定できる。

## 最初の確認

`jgrants --version` と必要なサブコマンドの `--help` を実行する。
Rust版は版表示に `(Rust)` が付く。0.4.0のPython補助機能は`jgrants-support`という別名で、
Rustのコマンドを上書きしない。旧Python版が残っているなど意図しない版ならPOSIXシェルの `command -v jgrants`、PowerShellの
`Get-Command jgrants -All` で実行先を確認する。PATHにある別の実装を無断で削除しない。
このSkillの根拠確認手順はCLI／変換補助0.4.1と組み合わせる。0.4.0以前では読取SHA-256や
ページ別抽出情報が不足するので、情報がないことを完全な読取の証拠にしない。
更新時は同じタグのCLI・Skill・変換補助を使い、既存のSkillへの独自変更を確認してから配置する。

| 操作 | 必要なもの |
| --- | --- |
| Rust版で検索・詳細・資料保存・UTF-8読取 | OS・CPUに合うCLI。API取得時はHTTPS通信 |
| Rust版でPDF・Office読取 | 追加依存を導入したPython 3.11以上の環境 |
| Python互換入口・MCP | Python 3.11以上、補助パッケージ、Rust CLI（PATHまたは`JGRANTS_BIN`） |

## Rust CLIを導入する

Rust開発環境がなければ [GitHub Releases](https://github.com/dj-thank/jgrants-cli/releases/latest)から
OS・CPUに合うアーカイブを取得する。Linux x64、macOS Apple Silicon、Windows x64向けを配布する。
`INSTALL.txt`とSHA-256を確認し、実行ファイルをPATHへ配置する。
Homebrewを導入済みなら次のtapも使える。

```sh
brew tap dj-thank/jgrants https://github.com/dj-thank/jgrants-cli
brew install dj-thank/jgrants/jgrants
```

対応環境・cargo-binstall・チェックサム検証は配布元の
[配布ガイド](https://github.com/dj-thank/jgrants-cli/blob/main/docs/DISTRIBUTION.md)を参照する。

[Rustの公式導入手順](https://rust-lang.org/tools/install/)でツールチェーンを用意済みなら、
次を実行する。既に取得したリポジトリがあればそのルートを使う。

```sh
git clone --branch v0.4.1 --depth 1 https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
cargo install --locked --path crates/jgrants-cli
jgrants --version
jgrants --help
```

初回はコンパイルが必要。標準の配置先は `~/.cargo/bin`、Windowsでは
`%USERPROFILE%\.cargo\bin`。対象エージェントのPATHから参照できることを確認する。

RustやPythonは基本機能の実行には不要。OS側の実行許可が必要な場合は、その環境の正規の手順に従う。
出所未確認の同名パッケージをcrates.ioやPyPIから導入しない。

## PDF・Officeの追加変換

まず `jgrants doctor --format pdf --json` を実行する。Officeなら`--format office`を使う。
`ready: false`なら診断結果の不足と`recovery`を読み、許可された範囲で環境を用意する。
診断の終了コード0は診断自体の完了で、変換環境の準備完了とは限らない。
外部APIへは通信せず、パッケージを自動導入することもない。

上のリポジトリのルートで、変換用のPython環境を別に作る。以下はPOSIXシェルの例。

```sh
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install '.[documents]'
export JGRANTS_PYTHON="$PWD/.venv-docs/bin/python"
jgrants doctor --format pdf --json
```

Windows PowerShellの場合:

```powershell
python -m venv .venv-docs
.venv-docs\Scripts\python.exe -m pip install '.[documents]'
$env:JGRANTS_PYTHON = (Resolve-Path .venv-docs\Scripts\python.exe).Path
```

PDFだけなら `'.[pdf]'` を指定する。Rust版は `JGRANTS_PYTHON` のPythonを分離モードで
起動するため、変換機能をその環境へインストールする。リポジトリが手元にあるだけでは足りない。
検索・詳細・保存・UTF-8読取には、この変換環境は不要。

リポジトリが手元にない場合、`doctor`の`recovery`には実行中のRust版に対応する
公開ソースアーカイブからの導入引数も含まれる。生成された引数を文字列のコマンドへ直接連結せず、
引数配列を使うか対象シェルの引用規則に従う。通常のPDF変換のためにRust開発環境を導入する必要はない。
補助パッケージの詳細は [Pythonの役割と手順](https://github.com/dj-thank/jgrants-cli/blob/main/docs/PYTHON.md)を参照する。

## 続行できない場合

- CLI未導入やPATH不備なら、必要な実行先・導入手順を示す。導入していないものを使用可能と報告しない。
- 通信権限がなければ公式APIへのHTTPS通信が必要と伝える。APIルートやプロキシを勝手に変更しない。
- `MISSING_DEPENDENCY` は`error.recovery`と`doctor`で不足している変換環境を確認する。
  導入後に`ready: true`を確認して同じ保存資料を読む。準備できなければ原文未確認と記録し、検索・詳細・保存を進める。
- 旧式Office、破損資料、画像だけのPDF等は抽出できない場合がある。依存があっても成功を保証せず、原文未確認と記録する。OCRはCLIに実装されていない。
