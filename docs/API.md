# Jグランツ公開APIの確認記録

確認日: **2026年12月7日（日本時間）**。この文書はAPIの仕様と実通信で確認した範囲を記録する。CLIのインストール・操作は [README](../README.md)、構成を選んだ理由は [RESEARCH.md](RESEARCH.md) を参照する。

## 一次資料と対象版

| 資料 | URL・識別情報 |
| --- | --- |
| デジタル庁 APIドキュメント | <https://developers.digital.go.jp/documents/jgrants/api/> |
| 上記ページが配布するOpenAPI YAML | [jgrants-api.yaml](https://files.microcms-assets.io/assets/7c793323a46a46b7bb9a2ac7d0023301/2bad5ef79255448f8381d9cf2a14dbfc/jgrants-api.yaml) |
| API利用概要 | [Jグランツ公式PDF](https://fs2.jgrants-portal.go.jp/API%E5%88%A9%E7%94%A8%E6%A6%82%E8%A6%81.pdf) |
| API利用規約 | [Jグランツ公式PDF](https://fs2.jgrants-portal.go.jp/API%E5%88%A9%E7%94%A8%E8%A6%8F%E7%B4%84.pdf) |
| v2追加の告知 | [2025年12月15日](https://developers.digital.go.jp/news/ypunii-j6u/) |
| 制度名追加の告知 | [2026年3月27日](https://developers.digital.go.jp/news/z_fk91eu47ko/) |

すべて上記確認日に参照。取得したYAMLは39,919バイト、OpenAPI `3.1.0`、`info.version` は `1.0`。ファイルのSHA-256は次の値だった。これは取得した仕様ファイルの識別値であり、将来の更新を固定するものではない。

```text
4ede2a66d6131d11c8e2045283451ce745ddacd288afe4dc0bdc29ecd4b8f5c9
```

## 通信と認証

**確認した仕様:** 公開情報取得用のREST APIで、HTTPSのGETに対してJSONが返る。公式のAPI利用概要は利用申請・認証ともに不要、呼び出し上限は1秒あたり10回と案内している。補助金を実際に申請する画面の認証とは別の機能である。

**実通信:** この調査ではAuthorizationヘッダーやAPIキーを付けず、一覧検索とv2詳細取得でHTTP 200を確認した。利用申請が不要でも、実行環境から公式APIへの外向き通信は必要になる。

ベースURLは `https://api.jgrants-portal.go.jp/exp`。

| 用途 | GETパス | 注意点 |
| --- | --- | --- |
| 一覧検索 | `/v1/public/subsidies` | 検索はv1。v2検索パスは確認した仕様に存在しない |
| 詳細v1 | `/v1/public/subsidies/id/{id}` | 募集日時・地域等が詳細直下にある |
| 詳細v2 | `/v2/public/subsidies/id/{id}` | 募集日時・地域等を`workflow`配列で表す |

v2の追加告知は、既存の一覧と詳細v1を変更しないと説明している。v1を廃止済みと扱う根拠は、この調査では確認していない。

## 検索の引数

OpenAPIの`subsidiesRequest`を参照。`keyword`だけを送ればよい仕様ではなく、次の4項目が必須として定義されている。CLIが既定値を補っても、HTTPリクエストには値を含める。

| 引数 | 必須 | 値・扱い |
| --- | --- | --- |
| `keyword` | 必須 | 2〜255文字の検索語。仕様にはスペース入力不可の記載がある。空文字や空白だけを検索語にしない |
| `sort` | 必須 | `created_date`、`acceptance_start_datetime`、`acceptance_end_datetime` |
| `order` | 必須 | `ASC`または`DESC` |
| `acceptance` | 必須 | HTTP上は文字列`0`または`1`。`0`は募集期間による絞り込みなし、`1`は募集期間内に絞る |
| `use_purpose` | 任意 | 利用目的。複数値を指定する場合の区切りは` / ` |
| `industry` | 任意 | 業種。複数値を指定する場合の区切りは` / ` |
| `target_number_of_employees` | 任意 | 仕様に定義された従業員数区分 |
| `target_area_search` | 任意 | 仕様に定義された地域。都道府県、地方区分、`全国`、`海外`など |
| `institution_name` | 任意 | 制度名。2026年3月27日の仕様追加で検索対象になった |

従業員数区分は、`従業員数の制約なし`、`5名以下`、`20名以下`、`50名以下`、`100名以下`、`300名以下`、`900名以下`、`901名以上`。自由な数値そのものを送る引数ではない。

目的・業種の正確な選択肢はリンク先のYAMLを参照する。地域の値に複数値用の区切りを使えるとは今回の仕様から確認できない。目的・業種の複数指定がANDかORか、検索結果がどこまで網羅的かは実通信で検証していない。

**ページングの注意:** 確認した検索schemaに`limit`、`offset`、`page`はない。CLI側の件数制限は取得後の表示・出力制限として扱い、APIの取得量を制限できたと説明しない。必須検索語があるため、一度の検索結果を「全補助金」と呼ばない。

### 実際に確認した検索の形

```bash
curl --get 'https://api.jgrants-portal.go.jp/exp/v1/public/subsidies' \
  --header 'Accept: application/json' \
  --data-urlencode 'keyword=研究開発' \
  --data-urlencode 'target_area_search=東京都' \
  --data 'acceptance=1' \
  --data 'sort=acceptance_end_datetime' \
  --data 'order=ASC'
```

この条件では調査時にHTTP 200、0件だった。0件は正常な検索結果であり、接続失敗やAPI未対応を意味しない。

## レスポンスの扱い

公式レスポンスは主に`metadata`と`result`で構成され、`result`は配列。件数情報は`metadata.resultset.count`に置かれる。ID、タイトル、金額、日時などの個々の項目は、スキーマの型だけから常に値があると決めつけない。

**実通信で確認した例:** v2の`granttype`、`workflow[].target_area_search`、`workflow[].fiscal_year_round`には`null`が返った。値の欠落や空欄を、ゼロ円、全国、受付中などへ暗黙に置き換えない。

公式リンクは`front_subsidy_detail_page_url`、業種は`industry`。upstreamの一部整形処理が読む`inquiry_url`や`target_industry`を、現行の公式フィールド名と混同しない。

### 詳細v1とv2の差

| 情報 | v1 | v2 |
| --- | --- | --- |
| 補助金ID・タイトル・制度名 | 詳細直下 | 詳細直下 |
| 類型 | この調査のv1 schemaには定義なし | `granttype` |
| 募集回 | 単一の日時・地域の表現 | `workflow[]`として複数を保持 |
| 募集回のID | この調査のv1 schemaには定義なし | `workflow[].id` |
| 募集名 | この調査のv1 schemaには定義なし | `workflow[].fiscal_year_round` |
| 対象地域・地域詳細 | 詳細直下 | `workflow[].target_area_search`、`target_area_detail` |
| 募集開始・終了 | 詳細直下 | `workflow[].acceptance_start_datetime`、`acceptance_end_datetime` |
| 事業終了期限 | 詳細直下 | `workflow[].project_end_deadline` |

**設計判断:** 詳細v2では募集回を落とさず保持する。一つの代表締切へ集約すると、別の募集回や地域を誤って説明する可能性がある。補助金全体の情報と各募集回の条件を分けて提示する。

日時はタイムゾーンを保持して解析する。実通信では一覧の`2021-02-04T01:00:00.000Z`と、v2の`2021-02-04T01:00Z`を確認した。秒や小数点以下が必ず付くという前提は置けない。日本時間へ表示変換する場合も元の値を失わないようにする。

**設計判断:** 「受付中」を推定する場合は開始日時と終了日時の両方を確認し、開始前・期間内・終了・判定不能を区別する。日時の解析失敗を受付中扱いにしない。日付の範囲内であることだけから、申請資格や募集枠が残っていることまで断定しない。

0.4.1のCLIはAPI取得結果のトップレベルに次の`interpretation`も付ける。
これは公式APIのフィールドではなく、CLIの出力の意味を明示するメタデータである。

```json
{
  "acceptance_basis": "api_procedure_dates",
  "new_application_status": "unverified",
  "eligibility_status": "unverified",
  "workflow_scope": "each_workflow_separately",
  "subsidy_status_scope": "summary_only"
}
```

`subsidy.computed_acceptance_status`は全募集回の要約にすぎない。
別地域の募集回がopenでも、利用者が対象とする募集回の受付がopenとは限らない。
新規公募の状態は同じ募集回の公式案内・訂正・早期終了通知で別途確認する。

文書の`read.sha256`は正規化前の入力バイトを識別する。保存結果のSHA-256と一致しない資料を、
同じ出典として引用しない。PDFの`extraction_completeness`は各ページの文字の有無
（`text_present_on_all_pages` / `partial` / `no_text` / `unknown`）で、内容の完全性の判定ではない。

### 添付ファイルのobject/array不整合

`application_guidelines`、`outline_of_grant`、`application_form`は、v1/v2ともYAMLの型定義では配列で、各要素が`name`とBase64の`data`を持つ。一方、同じYAML内の`example`とHTMLの表示例は単体objectになっている。

**実通信:** 今回取得したv2詳細1件では、3フィールドとも各1要素の配列だった。単体objectが実サービスから返ることまでは確認していない。

**設計判断:** 配列を通常形とし、単体objectを受けた場合は1要素配列に正規化できるようにする。`null`や未設定は添付なしとして扱い、型が壊れたデータやBase64失敗を黙って成功扱いにしない。添付を保存しないモードでも、公式詳細APIの応答自体にはBase64が含まれ得る。出力から省くことと通信量を減らすことは別である。

ファイル保存時はAPIが返したファイル名をそのまま保存先パスにせず、保存先外への書き込み、同名ファイルの上書き、過大なサイズに対処する。これはこのクライアント側で採用する設計であり、公式APIの機能ではない。

## 実通信の検証記録

このAPI仕様調査での通信は**検索2回とv2詳細1回の合計3 GET**。最初の検索が0件だったため、過去募集を含めて条件を広げた。逐次実行し、検索結果からの詳細取得前には1秒間隔を置いた。Authorizationヘッダー、Cookie、APIキーは使用していない。負荷試験、全件の詳細巡回、失敗の大量再試行はしていない。後続のCLI実行4 GETは [VALIDATION.md](VALIDATION.md) に別記する。

| 開始時刻（JST） | リクエスト | HTTP | 結果件数 | 応答サイズ |
| --- | --- | --- | --- | --- |
| 2026-12-07 01:21:47 | v1検索: `keyword=研究開発`、`acceptance=1`、`target_area_search=東京都`、締切昇順 | 200 | 0 | 158 bytes |
| 2026-12-07 01:22:23 | v1検索: `keyword=研究開発`、`acceptance=0`、地域指定なし、締切降順 | 200 | 438 | 232,083 bytes |
| 2026-12-07 01:22:28 | v2詳細: `a0W2x000001OEupEAG` | 200 | 1 | 294,370 bytes |

詳細の返却項目は`workflow`を含むv2の構造で、募集回1件と3種類の添付各1件を確認した。件数や募集状態はこの時刻の結果であり、現在も同じとは限らない。438件すべての内容・並び順・補助金の有効性を検査したわけではない。

取得した応答バイト列のSHA-256:

| 応答 | SHA-256 |
| --- | --- |
| 検索1 | `b0a57e7c82f47c262d90f4405aef63a52d1dbd4727ae39ccb5d5fda600222b66` |
| 検索2 | `08303f32a856d3ea1ea6e57ce78040f117b87738eb9ee2e20ccd588d479b9e10` |
| v2詳細 | `e08bad8b5c61e490cf8d918a0794115d2e4f7af8bb90953603af0d7e6d38db14` |

ここでは応答全体や添付文書を再配布せず、検証に必要なメタデータを記録している。APIの内容が更新されるので、後日の再実行で同じハッシュになることは期待しない。

### 後続のCLI検証で確認した並び順の相違

同日のCLI試験で `keyword=開発`、`target_area_search=東京都`、`acceptance=1`、
`sort=acceptance_end_datetime`、`order=ASC` を指定した。返却4件の先頭2件は
締切が2029年3月31日、2027年1月29日の順で、指定した昇順と一致しなかった。
この1例からすべての検索でソートが無効とは断定しないが、CLIはローカル再ソートをせずAPIの順序を保持するため、
`--limit`で切り出した候補を締切順の上位とは保証できない。期限で比較する場合は、必要な結果を取得して実際の日時で並べ直す。

### 今回実通信では未確認のもの

- 詳細v1の現時点の応答（仕様確認のみ）。
- 複数の募集回、object形式の添付、巨大な添付を実際に返す補助金。
- `institution_name`、全地域・全業種・複数目的指定の検索挙動。
- API側の並び順が一致しない条件の範囲、非公開の件数上限、期間フィルタの厳密な境界時刻。
- 429や5xx、タイムアウト時の本番APIの振る舞い。

これらは仕様・合成fixture・エラーを再現するテストで補えるが、モックで通ったことを実通信で確認済みとは書かない。

## 利用条件を実装・出力に反映する

公式利用規約の第5条に基づき、情報を使ったサービスではJグランツを出典として示す。編集や要約をした場合は加工したことを分かるようにし、政府が作成・保証した説明に見せない。添付資料に第三者の権利表示がある場合は、その扱いを別途確認する。短時間の大量アクセスを行わない。

APIの取得機能をCLIにしても、この条件は変わらない。利用概要の「10回/秒」は目標速度ではなく上限である。複数エージェントを同じ環境で動かす場合、各プロセスが独立に制御しても全体では上限を超え得るため、実運用では合計の呼び出し頻度を管理する。

CLIのコードに適用されるMIT Licenseと、APIから得るコンテンツの利用条件は別である。
