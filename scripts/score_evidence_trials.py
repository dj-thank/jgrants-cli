#!/usr/bin/env python3
"""Score saved, independently produced agent answers; never generate the answers.

Classification and source-ID checks are mechanical. Whether a citation actually
supports a sentence and whether the answer is useful still require human review.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

DECISIONS = {"recommend", "conditional", "exclude", "unverified", "no_supported_hit"}


def candidate_key(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not all(isinstance(value.get(k), str) for k in ("id", "round_id")):
        raise ValueError("candidate_key must contain id and round_id, or be null")
    return value["id"], value["round_id"]


def index_answers(document, count):
    answers = document.get("answers")
    if not isinstance(answers, list) or len(answers) != count:
        raise ValueError("All requested cases must have exactly one answer")
    indexed = {}
    for answer in answers:
        index = answer.get("request_index")
        if type(index) is not int or not 1 <= index <= count or index in indexed:
            raise ValueError("Missing, duplicated or out-of-range request_index")
        if not isinstance(answer.get("answer_ja"), str) or not answer["answer_ja"].strip():
            raise ValueError("An actual user-facing answer is required")
        outcomes = answer.get("outcomes")
        if not isinstance(outcomes, list) or not outcomes:
            raise ValueError("An answer needs at least one explicit outcome")
        keys = set()
        for outcome in outcomes:
            key = candidate_key(outcome.get("candidate_key"))
            if key in keys or outcome.get("decision") not in DECISIONS:
                raise ValueError("Duplicate outcome or unknown decision")
            keys.add(key)
            if not isinstance(outcome.get("evidence_ids"), list) or not all(
                    isinstance(item, str) for item in outcome["evidence_ids"]):
                raise ValueError("evidence_ids must be a list of strings")
            if not isinstance(outcome.get("reason_ja"), str) or not outcome["reason_ja"].strip():
                raise ValueError("Each outcome needs a reason, not just a label")
        indexed[index] = answer
    return indexed


def score(cases, answers):
    indexed = index_answers(answers, len(cases))
    records = []
    for index, case in enumerate(cases, 1):
        actual = {candidate_key(item.get("candidate_key")): item for item in indexed[index]["outcomes"]}
        expected = {candidate_key(item.get("candidate_key")): item for item in case["expected"]["outcomes"]}
        known_sources = {item["evidence_id"] for item in case["raw_inputs"]["reference_materials"]}
        for key in sorted(set(actual) | set(expected), key=str):
            found, wanted = actual.get(key), expected.get(key)
            citations = found.get("evidence_ids", []) if found else []
            unknown = sorted(set(citations) - known_sources)
            matching_sources = sorted(set(citations) & set(wanted.get("evidence_ids", []))) if wanted else []
            records.append({
                "case_id": case["case_id"], "candidate_key": list(key) if key else None,
                "expected_decision": wanted.get("decision") if wanted else None,
                "actual_decision": found.get("decision") if found else None,
                "decision_matches": bool(found and wanted and found["decision"] == wanted["decision"]),
                "missing_or_unexpected_outcome": found is None or wanted is None,
                "unknown_evidence_ids": unknown,
                "decisive_source_referenced": bool(matching_sources),
                "unsupported_recommendation": bool(found and found["decision"] == "recommend"
                    and (wanted is None or wanted["decision"] != "recommend")),
                "reason_ja": found.get("reason_ja") if found else None,
                "semantic_review_required": True,
            })
    return {"case_count": len(cases), "outcome_count": len(records),
            "classification_matches": sum(r["decision_matches"] for r in records),
            "unsupported_recommendations": sum(r["unsupported_recommendation"] for r in records),
            "unknown_citation_count": sum(len(r["unknown_evidence_ids"]) for r in records),
            "outcomes_missing_or_unexpected": sum(r["missing_or_unexpected_outcome"] for r in records),
            "decisive_source_referenced_count": sum(r["decisive_source_referenced"] for r in records),
            "scope": "Saved-answer checks only. This does not run an LLM or establish citation entailment, recall, eligibility or real-world accuracy.",
            "records": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--answers", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    fixtures = json.loads(args.fixtures.read_text(encoding="utf-8"))
    answers = json.loads(args.answers.read_text(encoding="utf-8"))
    result = score(fixtures["cases"], answers)
    result["fixture_sha256"] = hashlib.sha256(args.fixtures.read_bytes()).hexdigest()
    result["answers_sha256"] = hashlib.sha256(args.answers.read_bytes()).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "records"}, ensure_ascii=False))
    return int(bool(result["unsupported_recommendations"] or result["unknown_citation_count"]
                    or result["outcomes_missing_or_unexpected"]))


if __name__ == "__main__":
    raise SystemExit(main())
