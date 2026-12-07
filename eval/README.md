# 評価データと実際の回答を分ける

このディレクトリの制度・事業者・原文は、`test_fixture: true` と
`example.invalid` で区別した合成データです。実在制度の申請情報として使わないでください。

## 評価の種類

| 入力 | 用途 | 測定しないもの |
| --- | --- | --- |
| `scenarios.json` / `quality-rules.json` | 公開APIの検索・詳細・添付取得と検索拡張の比較 | タイトル規則だけによる資格判定、回答品質 |
| `evidence-cases.json` | 24件の提供原文を実際のエージェントに読ませる | 公開APIへの通信、モデル製品間の性能差 |
| `evidence-followup.json` | 独立レビュー後に作った14件の条件差の試験 | 全制度への一般化、統計的な正答率 |
| `evidence-gold-v0.4.2.json` | 既存Skill・旧試行を見ない設計者による新しい20件。原文と採点基準も回答前に別担当が点検 | 製品間の性能比較、実APIの網羅性 |

`evidence-cases.json`の初稿には、新品情報の不足や従業員数の定義を見落とした期待値がありました。
原資料だけを読んだ独立レビューに基づき、**入力と保存済み回答を変えずに期待値を訂正**しています。
訂正前の入力はコミット`9ea859663904b58d1df06ce2f3b1a775b56ae990`で固定され、
訂正理由は`expectation_revision`と[検証記録](../docs/evaluation/2026-12-07-readiness.md)に残しています。
古い保存済み回答を現在の期待値で採点すると、過剰推薦2件により終了コード1になります。
これは失敗を残した回帰資料であり、現行Skillをその場で実行した結果ではありません。

## エージェントの試行

1. 評価者が期待値を先に固定し、回答者には各ケースの`raw_inputs`だけを渡します。
2. 過去の回答・期待値・評価コードを読んでいない新しい会話で、配布するSkillを読み込ませます。
3. 提供資料の範囲で利用者向けの回答を実際に作らせます。架空URLへ通信しません。
4. 回答を保存した後、ラベル・参照IDを機械照合します。
5. 別の評価者が原文と回答だけを読み、主張が出典から導けるか、欠けた情報を補っていないかを確認します。

回答JSONは`{"answers": [...]}`、各回答に`request_index`（1始まり）、`answer_ja`、
`outcomes`を含めます。各outcomeは`candidate_key`（`id`と`round_id`、候補なしはnull）、
`decision`、`evidence_ids`、`reason_ja`を含めます。判定値は
`recommend / conditional / exclude / unverified / no_supported_hit`です。
機械採点だけで根拠との意味上の整合を検証したことにはしません。

### 機械採点の合否

誤推薦だけを検出する方式では、推薦できる候補を全部「未確認」や「除外」にしても通過することがありました。
現行の採点は全判定の一致、候補IDと募集回、未知の引用ID、決め手の出典の有無を検査し、
一つでも違反があれば終了コード1を返します。入力不正・入出力失敗は終了コード2、機械採点合格は0です。
結果の `mechanical_pass` はこの限定された検査の合否であり、回答の意味上の正しさや制度の網羅性の保証ではありません。
`missed_recommendations` と `premature_exclusions` を分けて計数するため、過度な棄却も見逃しません。

従来の期待値の `evidence_ids` は、決め手として指定した出典のうち少なくとも1件を参照する条件として維持します。
新しいfixtureでは必要に応じて `required_evidence_groups` をoutcomeに設定できます。
たとえば現行要領と延長通知の両方が不可欠な場合、`[["GUIDELINE"], ["EXTENSION_PDF", "EXTENSION_HTML"]]` と指定します。
各内側配列から1件以上が必要です。全IDは同じoutcomeの期待 `evidence_ids` に含めます。
これは引用先の組み合わせの検査であり、引用内容が主張を本当に支持するかは独立レビューで確認します。
既存fixtureの期待値、実回答、保存済み採点は変更しません。

入力JSONでは入れ子の重複キー、非有限の数値、解析できない深さ、不正な構造も拒否します。
読み取った同じバイト列を解析し、SHA-256を記録します。`--output`が入力と同じ実体を指す場合は、
シンボリックリンク・ハードリンクを含め拒否します。書込は一時ファイルから置き換え、失敗時は既存レポートを保ちます。

## 保存済み回答の再採点

ネットワークやLLMは使いません。

```bash
python scripts/score_evidence_trials.py \
  --fixtures eval/evidence-cases.json \
  --answers docs/evaluation/2026-12-07-evidence-answers.json \
  --output /tmp/jgrants-initial-reviewed-score.json

python scripts/score_evidence_trials.py \
  --fixtures eval/evidence-followup.json \
  --answers docs/evaluation/2026-12-07-followup-answers.json \
  --output /tmp/jgrants-followup-score.json
```

1本目は、保存した初回回答にある過剰推薦2件と早すぎる除外1件を検出して終了コード1を返すことが想定動作です。
2本目は14判断が一致し、決め手の出典IDもあるため終了コード0を返します。
`unsupported_recommendations`も期待値との比較であり、出典を読まずに正しさを証明する指標ではありません。
引用IDが実在し、決め手の出典を挙げていても、本文の断定が正しいとは限りません。

## 0.4.2の新しい回答

以前の24ケースを新しい会話で解き直した回答と、別に設計した20ケースの回答は別ファイルに保存します。
旧回答を上書きしません。

```bash
python scripts/score_evidence_trials.py \
  --fixtures eval/evidence-cases.json \
  --answers docs/evaluation/2026-12-07-v0.4.2-regression-answers.json \
  --output /tmp/jgrants-regression-v0.4.2-score.json

python scripts/score_evidence_trials.py \
  --fixtures eval/evidence-gold-v0.4.2.json \
  --answers docs/evaluation/2026-12-07-v0.4.2-holdout-answers.json \
  --output /tmp/jgrants-holdout-v0.4.2-score.json
```

新しい20ケースは、独立した事前監査で過剰な必須引用と意味基準の矛盾を修正してから固定しました。
すべての原入力と20件の判定ラベルは維持しています。初稿はコミット
`b4f36382c542462f8bc2e04634e2d8f7518abf72`に残し、修正は`expectation_revision`で追跡できます。
回答者にはシャッフルした原入力とSkillだけを渡し、期待値・過去回答・設計レビューは渡しません。
結果と原文による別レビューは[0.4.2の記録](../docs/evaluation/2026-12-07-v0.4.2.md)を参照してください。

公開APIを再照会する検証は、別の`--live`指定又は手動GitHub Actionsでだけ実行します。
通常のCIは実APIを呼びません。過去の実行日時・版・失敗と未確認事項を混ぜずに比較してください。
