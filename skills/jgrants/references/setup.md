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
Rust版は版表示に `(Rust)` が付く。Python互換版も同じ `jgrants` コマンドを使うため、
意図しない版ならPOSIXシェルの `command -v jgrants`、PowerShellの
`Get-Command jgrants -All` で実行先を確認する。PATHにある別の実装を無断で削除しない。

| 操作 | 必要なもの |
| --- | --- |
| Rust版で検索・詳細・資料保存・UTF-8読取 | OS・CPUに合うCLI。API取得時はHTTPS通信 |
| Rust版でPDF・Office読取 | 追加依存を導入したPython 3.11以上の環境 |
| Python互換CLI | Python 3.11以上と当該Python環境に導入したパッケージ |

## Rust CLIを導入する

[Rustの公式導入手順](https://rust-lang.org/tools/install/)でツールチェーンを用意済みなら、
次を実行する。既に取得したリポジトリがあればそのルートを使う。

```sh
git clone https://github.com/dj-thank/jgrants-cli.git
cd jgrants-cli
cargo install --locked --path crates/jgrants-cli
jgrants --version
jgrants --help
```

初回はコンパイルが必要。標準の配置先は `~/.cargo/bin`、Windowsでは
`%USERPROFILE%\.cargo\bin`。対象エージェントのPATHから参照できることを確認する。

コンパイルしない場合は、配布元の [Rust CLIワークフロー](https://github.com/dj-thank/jgrants-cli/actions/workflows/rust.yml)
の成功した実行からOS・CPUに合う成果物を取得する。アーカイブを展開し、同梱の
`INSTALL.txt` とチェックサムを確認する。RustやPythonは基本機能の実行には不要。
取得時のログインやOS側の実行許可が必要な場合は、その環境の正規の手順に従う。
出所未確認の同名パッケージをcrates.ioやPyPIから導入しない。

## PDF・Officeの追加変換

上のリポジトリのルートで、変換用のPython環境を別に作る。以下はPOSIXシェルの例。

```sh
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install '.[documents]'
export JGRANTS_PYTHON="$PWD/.venv-docs/bin/python"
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

Python互換CLIを使う場合は、そのCLI自身のPython環境へ必要な追加依存を導入する。
`JGRANTS_PYTHON` でPython互換CLIの実行環境は切り替わらない。
Python版の導入方法は [Python互換CLIの手順](https://github.com/dj-thank/jgrants-cli/blob/main/docs/PYTHON.md)を参照する。

## 続行できない場合

- CLI未導入やPATH不備なら、必要な実行先・導入手順を示す。導入していないものを使用可能と報告しない。
- 通信権限がなければ公式APIへのHTTPS通信が必要と伝える。APIルートやプロキシを勝手に変更しない。
- `MISSING_DEPENDENCY` は不足している変換環境を確認する。検索だけならその範囲を進める。
- 旧式Office、破損資料、画像だけのPDF等は抽出できない場合がある。依存があっても成功を保証せず、原文未確認と記録する。OCRはCLIに実装されていない。
