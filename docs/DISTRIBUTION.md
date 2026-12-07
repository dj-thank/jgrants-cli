# バイナリの配布・導入

通常の利用には、GitHub Releasesから取得するバイナリかHomebrewを使います。
`search / detail / files` とUTF-8文書の `read` は、実行時にRust・Pythonの開発環境を必要としません。
PDF・Office変換は別の任意機能です。`jgrants doctor` と[変換環境の導入](../skills/jgrants/references/setup.md)を参照してください。

## GitHub Releases

[v0.4.2](https://github.com/dj-thank/jgrants-cli/releases/tag/v0.4.2)のAssetsから、自分の環境に合うものを選びます。

| 環境 | アーカイブ |
| --- | --- |
| Linux x86_64 / glibc 2.35以降 | `jgrants-v0.4.2-x86_64-unknown-linux-gnu.tar.gz` |
| macOS Apple Silicon | `jgrants-v0.4.2-aarch64-apple-darwin.tar.gz` |
| Windows x64 | `jgrants-v0.4.2-x86_64-pc-windows-msvc.zip` |

macOS Intel、Linux ARM64、musl向けのビルドは、このリリースにはありません。
OSの実行許可・署名確認が出る場合は、その環境の正規の手順に従ってください。

アーカイブには実行ファイル、`LICENSE`、`INSTALL.txt`、`BUILD.json`、`SHA256SUMS`に加え、同じソースの`skills/jgrants`一式と`scripts/install_skill.py`が入っています。
展開前に隣の`.sha256`でアーカイブを確認し、展開後の手順は`INSTALL.txt`に従います。
実行ファイルをPATHの通った場所へ置き、`jgrants --version`で版を確認します。

公開時の`release.json`には、全ビルドのターゲット・ソースコミット・バイナリとアーカイブのSHA-256を記録します。
`BUILD.json`の`skill_files`には各Skillファイル・配置スクリプトのSHA-256も記録します。公開前に同じコミットの内容と照合します。
Gitのテキスト改行を`.gitattributes`でLFに固定し、WindowsとUnixで同梱Skillのバイト列を一致させます。実行ファイル等のバイナリは変換しません。
外側の`SHA256SUMS`では3アーカイブ、Homebrew formula、`release.json`を検査できます。
SHA-256はダウンロード内容の一致を調べるための値で、独立した発行者の署名ではありません。

## Homebrew

既存のGitHubリポジトリを、明示したURLのtapとして使います。別のtap用リポジトリは必要ありません。

```bash
brew tap dj-thank/jgrants https://github.com/dj-thank/jgrants-cli
brew install dj-thank/jgrants/jgrants
jgrants --version
```

`Formula/jgrants.rb`は、実際にビルド・検査したReleaseアーカイブのURLとSHA-256を固定します。
macOS Apple SiliconとLinux x86_64が対象です。導入時にソースをコンパイルしません。
更新は`brew update`の後に`brew upgrade dj-thank/jgrants/jgrants`を実行します。

リリース直後の生成formulaは、同じReleaseの`jgrants.rb` assetにも保存します。
CIはそのassetを一時tapへ入れ、実際の公開URLからインストールして`brew test`を実行します。
この試験に成功した公開assetとSHA-256が一致するformulaを、
リポジトリの`Formula/jgrants.rb`へ反映します。

Homebrewは同じ版のSkillと配置スクリプトも`share/jgrants/`へ保存します。たとえばプロジェクトへの配置は次のとおりです。既存Skillは上書きしません。

```bash
python3 "$(brew --prefix jgrants)/share/jgrants/scripts/install_skill.py" \
  --agent codex --scope project --project-dir /path/to/project
```

## cargo-binstall

crates.ioには公開していないため、単に`cargo binstall jgrants-cli`を実行する方式にはしていません。
GitHubのタグからCargo.tomlを取得し、そこに記載した公開バイナリを導入します。

```bash
cargo binstall --git https://github.com/dj-thank/jgrants-cli --tag v0.4.2 \
  --strategies crate-meta-data jgrants-cli
```

Cargoがない環境で`cargo-binstall`単体を導入している場合は、先頭の`cargo binstall`を`cargo-binstall`に置き換えます。
Gitからのメタデータ取得にはGitも必要です。Skillは自動配置されないため、同じタグのソースまたはアーカイブから取得します。対応するバイナリがない場合は終了し、ソースビルドへ自動で切り替えません。
確認待ちのない導入が必要な自分の環境では`--no-confirm`を追加できます。

CIではcargo-binstall **1.29.0**を使い、ソースコンパイルを無効にした状態で、公開Releaseから導入・版表示・日本語文書の読取を確認済みです。
Homebrewとcargo-binstallの最新の実行結果は [0.4.2の検証記録](evaluation/2026-12-07-v0.4.2.md) にあります。
過去の記録は [0.4.1](evaluation/2026-12-07-readiness.md) と [0.4.0](VALIDATION_0.4.0.md) に残しています。
新しい版を選ぶ場合も、タグと希望するバージョンが一致することを確認してください。

## ソースからの導入

Rustツールチェーンが導入済みなら、タグを固定してビルドできます。

```bash
cargo install --locked --git https://github.com/dj-thank/jgrants-cli \
  --tag v0.4.2 jgrants-cli
```

PythonサポートパッケージはRust CLIと同じリリース番号にそろえます。
Pythonを導入しても`jgrants`という実行ファイルを作らず、PATH上のRust CLIと競合しません。

## リリースの作り方

1. Rust、Pythonサポート、対応するバージョン情報を更新し、`python scripts/check_versions.py`を通します。
2. `docs/releases/vX.Y.Z.md`に変更と移行手順を記載します。
3. 公開するコミットを`release/vX.Y.Z`ブランチへpushします。これは公開を指示する操作です。
4. Releaseワークフローがブランチ名と版の一致を検査し、Rustの3 OSビルド・契約テストとPython/MCPのCIを実行します。
5. 全ジョブ成功後に、3アーカイブの内側・外側のハッシュとソースコミットを検証します。formulaとrelease manifestを生成し、同じコミットをタグにしてReleaseへ公開します。
6. 公開後のHomebrew・cargo-binstall導入試験を確認します。この試験は公開後に実際のURLを使うため、事前のビルド試験と区別して表示されます。
7. 公開した`jgrants.rb`を取得して、検査済みの内容を`Formula/jgrants.rb`へ反映します。

通常のmainへのpushやPull Requestでは新規公開しません。書込権限は公開ジョブと既存本文の同期ジョブだけに与えています。
既存Releaseを上書きしません。途中失敗でdraftやtagが残った場合は、状態を確認してから復旧してください。
公開済みバイナリに修正が必要な場合は、新しいパッチ版を発行します。

公開済みの現行版で説明やリンクだけを訂正する場合は、mainの`docs/releases/vX.Y.Z.md`を更新します。
`Sync published release notes`が既存Releaseの本文だけを同期し、アーカイブやタグは変更しません。
未公開版のノートをmainに追加しても、この同期処理から新規Releaseは作りません。
Releaseページは相対リンクの基準がMarkdownファイルと異なるため、ノート内のリンクは絶対URLにします。

## 仕様の一次情報

確認日：2026年12月7日。

- [cargo-binstallの配布メタデータ](https://github.com/cargo-bins/cargo-binstall/blob/v1.29.0/SUPPORT.md)
- [cargo-binstall 1.29.0のコマンド・Git/tag/manifest指定](https://github.com/cargo-bins/cargo-binstall/blob/v1.29.0/HELP.md)
- [Homebrewのtapと明示URL](https://docs.brew.sh/Taps)
- [Homebrew Formula Cookbook](https://docs.brew.sh/Formula-Cookbook)
- [GitHub CLI release create](https://cli.github.com/manual/gh_release_create)
