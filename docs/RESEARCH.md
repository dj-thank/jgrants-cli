# Skills＋CLI構成の調査と設計判断

調査日: **2026年12月7日（日本時間）**。

この文書の構成比較はPython版0.2の調査を基にしている。その後、CLI本体をRust版0.3へ移植した。
0.4.0ではAPI実装をRustに集約し、Pythonを文書変換とMCP互換に限定した。
現在の導入手順はREADME、保守の境界は [ARCHITECTURE.md](ARCHITECTURE.md)、
独立実装だった時期の実測比較は [PERFORMANCE.md](PERFORMANCE.md) に記録する。

比較対象はデジタル庁の [digital-go-jp/jgrants-mcp-server](https://github.com/digital-go-jp/jgrants-mcp-server)、コミット **`a3bd8d62076f83d897bd2d6ad8990d568637fc66`**。現行ブランチの実装・使い方は [README](../README.md)、APIの仕様と実通信の証拠は [API.md](API.md) を参照する。

## 結論

Jグランツの検索を、コード実行と外向きHTTPSを許可されたエージェントから使うなら、**Skillが検索の進め方を教え、CLIが公式APIを直接呼ぶ構成は妥当**である。利用者が管理するHTTP待受、ポート、MCPセッションを増やさず、引数検証・エラー処理・JSON出力を再利用できる。

これはこの用途に対する設計判断であって、MCP全体の否定や、公式のJグランツ推奨方式を変更するものではない。公式APIのサーバーは引き続き利用する。「サーバー不要」は、利用者が新たなMCPサーバープロセスを運用しない、という意味で使う。

## 公式文書が示す位置づけ

以下は調査日に読んだ一次資料に基づく事実である。

| 事実 | 根拠 |
| --- | --- |
| Claude Codeは外部システムにCLIがある場合、通常それが最も簡単な利用方法と案内している。未知のCLIには`--help`を参照できるとしている | [Claude Code: Best practices / Connect the tools Claude needs](https://code.claude.com/docs/en/best-practices) |
| CodexのSkillは命令・参照資料・任意の実行スクリプトを組み合わせられる。決定的な処理や外部ツールが必要な場合はスクリプトを使う構成が説明されている | [OpenAI: Build skills](https://learn.chatgpt.com/docs/build-skills)（[旧URL](https://developers.openai.com/codex/skills/)からの転送先） |
| Claude CodeのSkillもスクリプトなどの補助ファイルを持てる | [Claude Code: Skills](https://code.claude.com/docs/en/skills) |
| Agent Skillsの形式は`SKILL.md`、任意の`scripts/`、`references/`等を定義する。必要環境は`compatibility`へ記述できる | [Agent Skills specification](https://agentskills.io/specification) |

したがって、「Skills＋CLIそのものが公式に推奨されていない」という捉え方は正確ではない。一方、これらの文書は「すべての既存MCPをCLIに作り直すべき」とは言っていない。すでに十分なCLIがあるか、MCPしか使えないクライアントも対象か、資格情報を中央管理する必要があるかで選ぶ。

## upstreamの現状

固定したコミットの [core.py](https://github.com/digital-go-jp/jgrants-mcp-server/blob/a3bd8d62076f83d897bd2d6ad8990d568637fc66/jgrants_mcp_server/core.py)、[requirements.txt](https://github.com/digital-go-jp/jgrants-mcp-server/blob/a3bd8d62076f83d897bd2d6ad8990d568637fc66/requirements.txt)、[README](https://github.com/digital-go-jp/jgrants-mcp-server/blob/a3bd8d62076f83d897bd2d6ad8990d568637fc66/README.md)を比較した。

| 確認した実装 | Skills＋CLI化への意味 |
| --- | --- |
| `main()`は`--host`と`--port`を受け、Streamable HTTPのMCPを起動する | コマンドとして起動できても、検索して終了するCLIとは異なる |
| `_search_subsidies_internal()`と`_get_json()`がAPI呼び出しを担う | APIクライアント処理を再利用・分離する足場がある |
| API、入力検証、統計、添付保存、文書変換、MCP登録が一つのモジュールにある | 単に`core.py`をimportするだけでは、CLIの依存を軽くできない |
| import時にFastMCPを作成し、保存ディレクトリを作り、PDF変換ライブラリ等も読み込む | 検索だけのCLIにHTTPサーバーや文書変換の依存を要求しない分離が有効 |
| 詳細取得はv1へ接続し、取得時に添付を保存する | v2対応や明示的な保存操作は、CLI側の振る舞いとして設計する必要がある |
| 統計は既定検索語による結果集合から計算する | 全補助金の公式統計と呼ばず、検索条件と対象件数を示す必要がある |
| 依存一覧にサーバー、HTTPクライアント、文書変換、テスト用パッケージがまとめられている | 基本CLIとオプション機能の依存を分ける余地がある |

これらはupstreamに用途の違うCLIを追加する根拠であり、MCPとしての実装が不要だったという結論ではない。

## このforkで重視する境界

### 1. Skill: いつ何を調べるか

Skillは検索の手順、検索語の広げ方、候補の比較、募集回と原文の確認、出典の示し方を記述する。APIの全仕様を毎回プロンプトへ展開せず、詳細は参照資料へ分ける。

Skillを置いただけでCLI本体やネットワーク権限が用意されるわけではない。また、Skillの文章はアクセス制御の強制機構ではない。引数や保存先など、必ず守る必要のある条件はCLIと実行環境で処理する。

### 2. CLI: 同じ入力を安定して処理する

CLIは入力の検証、公式APIへの要求、結果とエラーの区別、機械可読な出力、明示的なファイル保存を担当する。人も他のプログラムも同じコマンドを利用できることを目指す。

毎回エージェントがHTTP処理を書き直す方式でも一度きりの調査はできるが、繰り返し使う用途では次の点を固定する価値がある。

- 公式の引数名・値と、タイムアウトや失敗時の振る舞い。
- JSONの形、エラーの終了コード、標準出力と診断メッセージの分離。
- Base64を含む大きな結果の取り扱いと、表示件数を絞ったことの明示。
- 募集回を落とさないv2対応と、欠損値の扱い。
- APIの出典、検索条件、取得時刻を後から確認できること。

### 3. APIクライアント: MCPに依存させない

APIクライアントをMCPの登録・通信コードから分け、CLIが直接呼べるようにする。CLIの内部からローカルMCPへ接続するだけでは、MCPサーバーを起動しないという目的は達成できない。

Python版0.2ではCLIとMCPが共通のクライアント・整形・ファイル処理を利用する。
Rust版0.3ではCLIを独立した実装に移し、Python版との入出力契約を同じ合成APIで比較するテストを設けた。
任意のMCPアダプターとPDF／Office変換はPython側に残している。二つの実装を保守する費用は増えるため、
速度・単一バイナリでの配布の利点と、その費用を合わせて評価する。

## 方式の使い分け

| 構成 | 利用者側のHTTP待受 | MCP通信 | 向く条件 |
| --- | --- | --- | --- |
| Skill＋API直結CLI | なし | なし | シェルを使えるエージェント、同じ処理の反復、人の手動利用 |
| ローカルstdio MCP | なし | あり | MCPのツール定義・検出を使いたいローカルクライアント |
| ローカルHTTP MCP | あり | あり | HTTP接続する複数クライアント、既存構成の維持 |
| リモートHTTP MCP | 運用する側に必要 | あり | 利用者へ実行環境を配らず、ツールを中央提供したい場合 |

[MCP transport仕様](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)では、stdioはクライアントがサーバーを子プロセスとして起動する。待受ポートがなくてもMCPは動いている。HTTPをなくすこととMCPをなくすことを区別する。

**トレードオフ:** CLIは待受やMCP接続設定を省ける一方、利用するコンピューターごとの実行環境・バージョン管理が必要になる。リモートMCPはサービスごとの認証やツール提供をまとめやすい。Jグランツの公開情報取得はAPI認証が不要で、CLI化のために複雑な認証機構を再実装する必要がない点が今回の適合性を高める。

CLIの方が必ず高速・安価・少トークンとは主張しない。MCPとCLIの性能比較は実施していない。Rust版とPython版CLIの比較は [PERFORMANCE.md](PERFORMANCE.md) に記録する。現行MCPクライアントにもツール定義の遅延読込や結果の制限があるため、「全ツール定義を毎回読む」と仮定した一律比較は避ける。

## Codex・Claude Code・その他のコンピューターへの導入

| 対象 | Skillの検出場所など | 別途必要なもの |
| --- | --- | --- |
| CodexのローカルCLI | リポジトリの`.agents/skills/`、個人用の`~/.agents/skills/` | CLI実行環境とAPIへの通信権限 |
| Claude Codeのローカル利用 | リポジトリの`.claude/skills/`、個人用の`~/.claude/skills/` | 同上 |
| クラウド上のセッション | 対象環境が読み込めるリポジトリ内Skill、製品が用意する登録・配布経路 | そのクラウド環境内へのCLI配置と通信許可 |
| Muse・Dotsなどが使うコンピューター | 各エージェントが実際に参照できるSkill配置先 | シェル実行、OS・CPUに合うRust CLI、保存場所、通信許可の実機確認。PDF・Office変換時だけ任意のPython環境 |

配置場所の根拠は前掲のCodex・Claude Code公式Skills文書。クラウドはユーザーのローカルホームディレクトリを自動的に共有するとは限らない。Claude Codeの文書も、ローカル個人用SkillsとCowork・クラウドの読み込みを区別している。

Muse・Dotsの名前だけから、現在のVMの権限やSkill読込仕様を断定しない。この調査ではそれらの実機への導入・試験は行っていない。

## API側の変化を取り込む理由

upstreamの固定コミットと比較すると、現在の公式APIには次の対応箇所がある。細部と一次資料は [API.md](API.md) にまとめた。

| 観察 | 実装上の判断 |
| --- | --- |
| v2詳細に複数募集回の`workflow`がある | 募集ごとの地域・期間を保持する |
| `institution_name`が検索と戻り値に追加された | 制度名の絞り込みと出力を扱えるようにする |
| 添付はschemaが配列、exampleがobject | 受け取りを正規化し、不正値を明示する |
| 実データに`null`や秒なしの日時がある | schemaの見た目だけに依存しない |
| 0件でも正常にHTTP 200が返る | 検索結果なしとAPI失敗を区別する |
| 公式検索にページング引数が定義されていない | 出力制限をAPI側のページングと説明しない |

upstreamの詳細整形には、締切のみで受付状態を判定し、日時解析エラーでも受付中にする処理がある。また、現行仕様とは異なる業種・リンクのフィールド名を読む箇所がある。このforkの新しいCLIでは、元の処理を機械的にコピーするより、公式項目と未確認状態を明示する設計が適切だと判断した。

## 確認できたこと・未確認のこと

**確認済み:** 固定コミットのコード、公式APIの現行YAML、利用概要・利用規約、Codex・Claude Code・Agent Skillsの公式説明を読んだ。公式APIへ認証なしで3回のGETを行い、検索とv2詳細で正常応答を確認した。手順・時刻・応答サイズ・ハッシュは [API.md](API.md) に記録した。

**この調査で未確認:** MCPとの速度・トークン消費の比較、多数エージェントの同時利用、すべての検索条件・補助金・添付形式、Muse・Dotsの実機配置、Windowsなど全プラットフォームでの動作。CLIの自動テストや公開状態については、実装側の記録を確認する必要がある。この調査記録を、すべての動作が実機検証済みという意味に読まない。

## ライセンスと出典

upstreamは [MIT License](https://github.com/digital-go-jp/jgrants-mcp-server/blob/a3bd8d62076f83d897bd2d6ad8990d568637fc66/LICENSE)で公開され、既存の著作権表示・ライセンス表示を残して扱う。APIのコンテンツの再利用条件はコードのライセンスとは別に、Jグランツの利用規約を参照する。

この文書は独立した調査・設計判断である。デジタル庁、OpenAI、Anthropicがこのforkを推奨・保証したという意味ではない。
