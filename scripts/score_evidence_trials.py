#!/usr/bin/env python3
"""Score saved, independently produced agent answers; never generate the answers.

Classification and source-ID checks are mechanical. Whether a citation actually
supports a sentence and whether the answer is useful still require human review.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import tempfile
from pathlib import Path

DECISIONS = {"recommend", "conditional", "exclude", "unverified", "no_supported_hit"}


def candidate_key(value):
    if value is None:
        return None
    if not isinstance(value, dict) or not all(
            isinstance(value.get(k), str) and value[k].strip() for k in ("id", "round_id")):
        raise ValueError("candidate_key must contain id and round_id, or be null")
    return value["id"], value["round_id"]


def evidence_ids(value):
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError("evidence_ids must be a list of nonempty strings")
    if len(set(value)) != len(value):
        raise ValueError("Duplicate evidence IDs")
    return set(value)


def outcome_key(outcome):
    if not isinstance(outcome, dict) or "candidate_key" not in outcome:
        raise ValueError("Each outcome needs an explicit candidate_key")
    key = candidate_key(outcome["candidate_key"])
    decision = outcome.get("decision")
    if not isinstance(decision, str) or decision not in DECISIONS:
        raise ValueError("Unknown decision")
    if (key is None) != (decision == "no_supported_hit"):
        raise ValueError("Only no_supported_hit may have a null candidate_key")
    return key


def index_expected(case):
    raw_inputs, expected_block = case.get("raw_inputs"), case.get("expected")
    if not isinstance(raw_inputs, dict) or not isinstance(expected_block, dict):
        raise ValueError("Each fixture needs raw_inputs and expected objects")
    materials = raw_inputs.get("reference_materials")
    if not isinstance(materials, list) or any(not isinstance(item, dict) for item in materials):
        raise ValueError("reference_materials must be a list of objects")
    known = evidence_ids([item.get("evidence_id") for item in materials])
    outcomes = expected_block.get("outcomes")
    if not isinstance(outcomes, list) or not outcomes:
        raise ValueError("Each fixture needs at least one expected outcome")
    expected = {}
    for item in outcomes:
        # Historical fixtures omit the key only for an explicit no-hit outcome.
        # Saved agent answers must still supply the key, including explicit null.
        if isinstance(item, dict) and "candidate_key" not in item and item.get("decision") == "no_supported_hit":
            key = outcome_key({**item, "candidate_key": None})
        else:
            key = outcome_key(item)
        if key in expected:
            raise ValueError("Duplicate expected candidate_key")
        sources = evidence_ids(item.get("evidence_ids"))
        if not sources <= known:
            raise ValueError("Expected evidence IDs must occur in the supplied materials")
        if item["decision"] in {"recommend", "conditional", "exclude"} and not sources:
            raise ValueError("A verified condition or exclusion needs decisive source IDs")
        groups = item.get("required_evidence_groups", [])
        if not isinstance(groups, list):
            raise ValueError("required_evidence_groups must be a list of lists")
        for group in groups:
            ids = evidence_ids(group)
            if not ids or not ids <= sources:
                raise ValueError("Required groups must be nonempty subsets of expected evidence_ids")
        expected[key] = item
    return expected, known


def index_answers(document, count):
    if not isinstance(document, dict):
        raise ValueError("Answers must be a JSON object")
    if type(count) is not int or count < 1:
        raise ValueError("At least one answer must be requested")
    answers = document.get("answers")
    if not isinstance(answers, list) or len(answers) != count:
        raise ValueError("All requested cases must have exactly one answer")
    indexed = {}
    for answer in answers:
        if not isinstance(answer, dict):
            raise ValueError("Each answer must be a JSON object")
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
            key = outcome_key(outcome)
            if key in keys:
                raise ValueError("Duplicate outcome")
            keys.add(key)
            evidence_ids(outcome.get("evidence_ids"))
            if not isinstance(outcome.get("reason_ja"), str) or not outcome["reason_ja"].strip():
                raise ValueError("Each outcome needs a reason, not just a label")
        indexed[index] = answer
    return indexed


def score(cases, answers):
    if not isinstance(cases, list) or not cases:
        raise ValueError("At least one fixture is required")
    if any(not isinstance(case, dict) for case in cases):
        raise ValueError("Each fixture must be a JSON object")
    evidence_ids([case.get("case_id") for case in cases])
    indexed = index_answers(answers, len(cases))
    records = []
    for index, case in enumerate(cases, 1):
        actual = {outcome_key(item): item for item in indexed[index]["outcomes"]}
        expected, known_sources = index_expected(case)
        for key in sorted(set(actual) | set(expected), key=str):
            found, wanted = actual.get(key), expected.get(key)
            citations = found.get("evidence_ids", []) if found else []
            unknown = sorted(set(citations) - known_sources)
            decisive = set(wanted["evidence_ids"]) if wanted else set()
            matching_sources = sorted(set(citations) & decisive)
            missing_groups = [
                group for group in (wanted.get("required_evidence_groups", []) if wanted else [])
                if not set(citations).intersection(group)
            ]
            records.append({
                "case_id": case["case_id"], "candidate_key": list(key) if key else None,
                "expected_decision": wanted.get("decision") if wanted else None,
                "actual_decision": found.get("decision") if found else None,
                "decision_matches": bool(found and wanted and found["decision"] == wanted["decision"]),
                "missing_or_unexpected_outcome": found is None or wanted is None,
                "unknown_evidence_ids": unknown,
                "decisive_source_referenced": bool(matching_sources),
                "missing_decisive_source": bool(decisive and not matching_sources),
                "missing_required_evidence_groups": missing_groups,
                "unsupported_recommendation": bool(found and found["decision"] == "recommend"
                    and (wanted is None or wanted["decision"] != "recommend")),
                "missed_recommendation": bool(wanted and wanted["decision"] == "recommend"
                    and (found is None or found["decision"] != "recommend")),
                "premature_exclusion": bool(found and wanted and found["decision"] == "exclude"
                    and wanted["decision"] in {"recommend", "conditional", "unverified"}),
                "reason_ja": found.get("reason_ja") if found else None,
                "semantic_review_required": True,
            })
    result = {"case_count": len(cases), "outcome_count": len(records),
            "classification_matches": sum(r["decision_matches"] for r in records),
            "classification_mismatches": sum(not r["decision_matches"] for r in records),
            "unsupported_recommendations": sum(r["unsupported_recommendation"] for r in records),
            "missed_recommendations": sum(r["missed_recommendation"] for r in records),
            "premature_exclusions": sum(r["premature_exclusion"] for r in records),
            "unknown_citation_count": sum(len(r["unknown_evidence_ids"]) for r in records),
            "outcomes_missing_or_unexpected": sum(r["missing_or_unexpected_outcome"] for r in records),
            "decisive_source_referenced_count": sum(r["decisive_source_referenced"] for r in records),
            "missing_decisive_source_count": sum(r["missing_decisive_source"] for r in records),
            "missing_required_evidence_group_count": sum(len(r["missing_required_evidence_groups"]) for r in records),
            "scope": "Saved-answer checks only. This does not run an LLM or establish citation entailment, recall, eligibility or real-world accuracy.",
            "records": records}
    result["mechanical_pass"] = not any(result[key] for key in (
        "classification_mismatches", "unknown_citation_count", "outcomes_missing_or_unexpected",
        "missing_decisive_source_count", "missing_required_evidence_group_count",
    ))
    return result


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON number")
    return value


def reject_constant(_text):
    raise ValueError("Non-finite JSON number")


def read_json_snapshot(path):
    """Parse and fingerprint the very same bytes; never re-read for provenance."""
    raw = path.read_bytes()
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                              parse_float=finite_float, parse_constant=reject_constant)
    except RecursionError as error:
        raise ValueError("JSON nesting is too deep") from error
    if not isinstance(document, dict):
        raise ValueError("Input documents must be JSON objects")
    return document, hashlib.sha256(raw).hexdigest()


def protect_inputs(output, inputs):
    for source in inputs:
        if output.resolve() == source.resolve() or (
                output.exists() and source.exists() and output.samefile(source)):
            raise ValueError("Output must not overwrite a fixture or saved-answer input")


def write_report(output, result):
    """Keep the previous report intact if writing the replacement fails."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=output.parent, prefix=".evidence-score-",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--answers", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        protect_inputs(args.output, [args.fixtures, args.answers])
        fixtures, fixture_digest = read_json_snapshot(args.fixtures)
        answers, answer_digest = read_json_snapshot(args.answers)
        result = score(fixtures.get("cases"), answers)
        result["fixture_sha256"] = fixture_digest
        result["answers_sha256"] = answer_digest
        write_report(args.output, result)
    except (OSError, ValueError) as error:
        print(f"Evidence scoring error: {error}", file=sys.stderr)
        return 2
    print(json.dumps({k: v for k, v in result.items() if k != "records"}, ensure_ascii=False))
    return int(not result["mechanical_pass"])


if __name__ == "__main__":
    raise SystemExit(main())
