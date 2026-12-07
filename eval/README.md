# 評価データと実際の回答を分ける

このディレクトリの制度・事業者・原文は、`test_fixture: true` と
`example.invalid` で区別した合成データです。実在制度の申請情報として使わないでください。

## 評価の種類

| 入力 | 用途 | 測定しないもの |
| --- | --- | --- |
| `scenarios.json` / `quality-rules.json` | 公開APIの検索・詳細・添付取得と検索拡張の比較 | タイトル規則だけによる資格判定、回答品質 |
| `evidence-cases.json` | 24件の提供原文を実際のエージェントに読ませる | 公開APIへの通信、モデル製品間の性能差 |
| `evidence-followup.json` | 独立レビュー後に作った14件の条件差の試験 | 全制度への一般化、統計的な正答率 |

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

1本目は、保存した初回回答にある過剰推薦を検出して終了コード1を返すことが想定動作です。
`unsupported_recommendations`も期待値との比較であり、出典を読まずに正しさを証明する指標ではありません。
引用IDが実在し、決め手の出典を挙げていても、本文の断定が正しいとは限りません。

公開APIを再照会する検証は、別の`--live`指定又は手動GitHub Actionsでだけ実行します。
通常のCIは実APIを呼びません。過去の実行日時・版・失敗と未確認事項を混ぜずに比較してください。
