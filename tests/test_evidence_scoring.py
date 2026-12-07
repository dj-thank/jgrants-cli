"""The scorer detects missing/extra answers and forged source IDs, not prose truth."""
import copy

import pytest

from scripts.score_evidence_trials import index_answers, score


@pytest.fixture
def sample():
    key = {"id": "synthetic", "round_id": "2026-1"}
    cases = [{"case_id": "test", "raw_inputs": {"reference_materials": [{"evidence_id": "official"}]},
              "expected": {"outcomes": [{"candidate_key": key, "decision": "unverified", "evidence_ids": ["official"]}]}}]
    answers = {"answers": [{"request_index": 1, "answer_ja": "原文不足のため未確認。",
        "outcomes": [{"candidate_key": dict(key), "decision": "unverified", "reason_ja": "重要な対象条件が未取得。",
                      "evidence_ids": ["official"], "next_steps": ["原文確認"]}]}]}
    return cases, answers


def test_unverified_is_valid_and_not_a_failure_to_find_enough_candidates(sample):
    result = score(*sample)
    assert result["classification_matches"] == 1
    assert result["unsupported_recommendations"] == result["unknown_citation_count"] == 0
    assert result["records"][0]["semantic_review_required"] is True


def test_fabricated_source_and_unsupported_recommendation_are_detected(sample):
    cases, answers = copy.deepcopy(sample)
    outcome = answers["answers"][0]["outcomes"][0]
    outcome.update(decision="recommend", evidence_ids=["not-supplied"])
    result = score(cases, answers)
    assert result["unsupported_recommendations"] == 1
    assert result["unknown_citation_count"] == 1
    assert result["decisive_source_referenced_count"] == 0


@pytest.mark.parametrize("mutation", ["duplicate", "absent", "extra_round", "wrong_index", "empty_answer"])
def test_missing_extra_and_invalid_answers_cannot_silently_pass(sample, mutation):
    cases, answers = copy.deepcopy(sample)
    if mutation == "duplicate":
        answers["answers"].append(copy.deepcopy(answers["answers"][0]))
    elif mutation == "absent":
        answers["answers"] = []
    elif mutation == "wrong_index":
        answers["answers"][0]["request_index"] = True
    elif mutation == "empty_answer":
        answers["answers"][0]["answer_ja"] = ""
    elif mutation == "extra_round":
        answers["answers"][0]["outcomes"][0]["candidate_key"]["round_id"] = "2025-1"
        assert score(cases, answers)["outcomes_missing_or_unexpected"] == 2
        return
    with pytest.raises(ValueError):
        index_answers(answers, len(cases))
