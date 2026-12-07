"""The scorer detects missing/extra answers and forged source IDs, not prose truth."""
import copy
import json
import subprocess
import sys
from pathlib import Path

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


def run_scorer(tmp_path, cases, answers):
    fixture_path = tmp_path / "fixtures.json"
    answers_path = tmp_path / "answers.json"
    output = tmp_path / "report.json"
    fixture_path.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    answers_path.write_text(json.dumps(answers), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts/score_evidence_trials.py"
    completed = subprocess.run(
        [sys.executable, str(script), "--fixtures", str(fixture_path),
         "--answers", str(answers_path), "--output", str(output)],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert output.exists(), completed.stderr
    return completed.returncode, json.loads(output.read_text(encoding="utf-8"))


@pytest.mark.parametrize("actual", ["conditional", "exclude", "unverified"])
def test_suppressing_eligible_candidates_fails_cli_gate(sample, tmp_path, actual):
    cases, answers = copy.deepcopy(sample)
    cases[0]["expected"]["outcomes"][0]["decision"] = "recommend"
    answers["answers"][0]["outcomes"][0]["decision"] = actual
    code, report = run_scorer(tmp_path, cases, answers)
    assert code == 1
    assert report["mechanical_pass"] is False
    assert report["classification_mismatches"] == 1
    assert report["missed_recommendations"] == 1
    assert report["unsupported_recommendations"] == 0
    assert report["premature_exclusions"] == int(actual == "exclude")


def test_premature_exclusion_of_unknown_applicant_fact_fails(sample, tmp_path):
    cases, answers = copy.deepcopy(sample)
    cases[0]["expected"]["outcomes"][0]["decision"] = "conditional"
    answers["answers"][0]["outcomes"][0]["decision"] = "exclude"
    code, report = run_scorer(tmp_path, cases, answers)
    assert code == 1
    assert report["premature_exclusions"] == 1
    assert report["missed_recommendations"] == 0


@pytest.mark.parametrize("cited", [[], ["irrelevant"]])
def test_correct_label_without_decisive_evidence_fails(sample, tmp_path, cited):
    cases, answers = copy.deepcopy(sample)
    cases[0]["raw_inputs"]["reference_materials"].append({"evidence_id": "irrelevant"})
    answers["answers"][0]["outcomes"][0]["evidence_ids"] = cited
    code, report = run_scorer(tmp_path, cases, answers)
    assert code == 1
    assert report["classification_matches"] == 1
    assert report["unknown_citation_count"] == 0
    assert report["missing_decisive_source_count"] == 1


@pytest.mark.parametrize("cited,passes", [
    (["official", "extension"], True),
    (["official", "extension_html"], True),
    (["official"], False),
    (["extension"], False),
])
def test_required_source_groups_need_one_citation_each(sample, tmp_path, cited, passes):
    cases, answers = copy.deepcopy(sample)
    cases[0]["raw_inputs"]["reference_materials"].extend([
        {"evidence_id": "extension"}, {"evidence_id": "extension_html"},
    ])
    expected = cases[0]["expected"]["outcomes"][0]
    expected.update(evidence_ids=["official", "extension", "extension_html"],
                    required_evidence_groups=[["official"], ["extension", "extension_html"]])
    answers["answers"][0]["outcomes"][0]["evidence_ids"] = cited
    code, report = run_scorer(tmp_path, cases, answers)
    assert code == int(not passes)
    assert report["mechanical_pass"] is passes
    assert report["decisive_source_referenced_count"] == 1
    assert report["missing_required_evidence_group_count"] == int(not passes)


@pytest.mark.parametrize("mutation", ["empty", "duplicate_expected", "unknown_expected_source", "empty_group",
                                      "unknown_group", "missing_candidate_key", "wrong_null_decision"])
def test_invalid_fixtures_or_null_outcomes_are_rejected(sample, mutation):
    cases, answers = copy.deepcopy(sample)
    expected = cases[0]["expected"]["outcomes"][0]
    actual = answers["answers"][0]["outcomes"][0]
    if mutation == "empty":
        cases, answers = [], {"answers": []}
    elif mutation == "duplicate_expected":
        cases[0]["expected"]["outcomes"].append(copy.deepcopy(expected))
    elif mutation == "unknown_expected_source":
        expected["evidence_ids"] = ["not-supplied"]
    elif mutation == "empty_group":
        expected["required_evidence_groups"] = [[]]
    elif mutation == "unknown_group":
        expected["required_evidence_groups"] = [["not-supplied"]]
    elif mutation == "missing_candidate_key":
        del actual["candidate_key"]
    elif mutation == "wrong_null_decision":
        actual["candidate_key"] = None
    with pytest.raises(ValueError):
        score(cases, answers)


@pytest.mark.parametrize("fixture,answer,expected_metrics", [
    ("evidence-cases.json", "2026-12-07-evidence-answers.json", (25, 22, 2, 1, False)),
    ("evidence-followup.json", "2026-12-07-followup-answers.json", (14, 14, 0, 0, True)),
])
def test_saved_trials_are_reproducible_without_rewriting_history(fixture, answer, expected_metrics):
    root = Path(__file__).resolve().parents[1]
    cases = json.loads((root / "eval" / fixture).read_text(encoding="utf-8"))["cases"]
    answers = json.loads((root / "docs/evaluation" / answer).read_text(encoding="utf-8"))
    report = score(cases, answers)
    assert (report["outcome_count"], report["classification_matches"],
            report["unsupported_recommendations"], report["premature_exclusions"],
            report["mechanical_pass"]) == expected_metrics
    assert report["missing_decisive_source_count"] == 0
    assert all(record["semantic_review_required"] for record in report["records"])
