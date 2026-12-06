from scripts.evaluate_quality import RULES, classify_title, eligible_for_review, screen


def row(title, id_="a", area="東京都", status="open"):
    return {"title": title, "id": id_, "target_area_search": area,
            "computed_acceptance_status": status}


def test_known_false_positives_are_not_shortlisted():
    assert classify_title(row("宿泊事業者向け省力化推進事業補助金"), RULES["01"])[0] == "explicit_mismatch"
    assert classify_title(row("設備投資支援事業_事業完了後申請"), RULES["01"])[0] == "stage_mismatch"
    assert classify_title(row("太陽光発電導入拡大等技術開発事業"), RULES["13"])[0] == "explicit_mismatch"
    assert classify_title(row("情報通信システム基盤強化研究開発（委託）"), RULES["13"])[0] == "funding_type_review"


def test_municipality_and_unknown_dates_are_not_eligibility():
    assert classify_title(row("【飯塚市】海外展開支援事業費補助金"), RULES["06"])[0] == "municipality_conditional"
    assert classify_title(row("設備導入補助金", status="unknown"), RULES["01"])[0] == "not_open"
    assert classify_title(row("ＡＩ研究開発"), RULES["13"])[0] == "review_candidate"


def test_merge_keeps_local_and_national_not_other_prefectures():
    results = [
        {"exit": 0, "data": {"subsidies": [row("設備導入"), row("設備導入", "b", "大阪府")]}},
        {"exit": 0, "data": {"subsidies": [row("設備導入"), row("省力化", "c", "全国")]}},
    ]
    ranked = eligible_for_review(screen(results, "東京都", RULES["01"]))
    assert {r["id"] for r in ranked} == {"a", "c"}
