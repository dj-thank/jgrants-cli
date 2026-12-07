"""Malformed trial files cannot pass or destroy the evidence being scored."""
import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import score_evidence_trials as scorer


@pytest.fixture
def trial_files(tmp_path):
    key = {"id": "synthetic", "round_id": "2026-1"}
    fixture = {"cases": [{
        "case_id": "input-validation",
        "raw_inputs": {"reference_materials": [{"evidence_id": "official"}]},
        "expected": {"outcomes": [{"candidate_key": key, "decision": "unverified",
                                    "evidence_ids": ["official"]}]},
    }]}
    answers = {"answers": [{
        "request_index": 1, "answer_ja": "対象条件の原文が未取得です。",
        "outcomes": [{"candidate_key": key, "decision": "unverified",
                      "evidence_ids": ["official"], "reason_ja": "重要な条件が未取得。"}],
    }]}
    paths = {"fixtures": tmp_path / "fixtures.json", "answers": tmp_path / "answers.json",
             "output": tmp_path / "report.json"}
    for name, value in [("fixtures", fixture), ("answers", answers)]:
        paths[name].write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return paths


def arguments(paths):
    return ["--fixtures", str(paths["fixtures"]), "--answers", str(paths["answers"]),
            "--output", str(paths["output"])]


def invoke(paths):
    script = Path(__file__).resolve().parents[1] / "scripts/score_evidence_trials.py"
    return subprocess.run([sys.executable, str(script), *arguments(paths)],
                          capture_output=True, text=True, encoding="utf-8", timeout=20)


def assert_invalid(paths):
    originals = {name: paths[name].read_bytes() for name in ("fixtures", "answers")}
    result = invoke(paths)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("Evidence scoring error:")
    assert "Traceback" not in result.stderr
    assert not paths["output"].exists()
    assert all(paths[name].read_bytes() == value for name, value in originals.items())


@pytest.mark.parametrize("name", ["fixtures", "answers"])
def test_duplicate_decision_keys_cannot_silently_select_a_passing_value(trial_files, name):
    path = trial_files[name]
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace('"decision": "unverified"',
                                     '"decision": "recommend", "decision": "unverified"'),
                    encoding="utf-8")
    assert_invalid(trial_files)


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400", "-1e400"])
@pytest.mark.parametrize("name", ["fixtures", "answers"])
def test_nonfinite_json_is_rejected_even_in_optional_metadata(trial_files, name, number):
    path = trial_files[name]
    original = path.read_text(encoding="utf-8")
    path.write_text('{"observed_value": ' + number + "," + original[1:], encoding="utf-8")
    assert_invalid(trial_files)


@pytest.mark.parametrize("name", ["fixtures", "answers"])
def test_excessive_json_nesting_has_a_controlled_input_error(trial_files, name):
    path = trial_files[name]
    original = path.read_text(encoding="utf-8")
    path.write_text('{"nested":' + '[' * 20000 + '0' + ']' * 20000 + ',' + original[1:],
                    encoding="utf-8")
    assert_invalid(trial_files)


@pytest.mark.parametrize("mutation", [
    "fixture_root", "cases_missing", "case_type", "case_id_missing", "raw_inputs_type",
    "expected_type", "materials_type", "material_type", "evidence_id_missing",
    "answer_root", "answer_type",
])
def test_malformed_structures_have_a_controlled_input_error(trial_files, mutation):
    name = "answers" if mutation.startswith("answer_") else "fixtures"
    path = trial_files[name]
    document = json.loads(path.read_text(encoding="utf-8"))
    if mutation in {"fixture_root", "answer_root"}:
        document = None
    elif mutation == "cases_missing":
        document = {}
    elif mutation == "case_type":
        document["cases"] = [None]
    elif mutation == "case_id_missing":
        del document["cases"][0]["case_id"]
    elif mutation == "raw_inputs_type":
        document["cases"][0]["raw_inputs"] = []
    elif mutation == "expected_type":
        document["cases"][0]["expected"] = None
    elif mutation == "materials_type":
        document["cases"][0]["raw_inputs"]["reference_materials"] = {"evidence_id": "official"}
    elif mutation == "material_type":
        document["cases"][0]["raw_inputs"]["reference_materials"] = [None]
    elif mutation == "evidence_id_missing":
        document["cases"][0]["raw_inputs"]["reference_materials"] = [{}]
    elif mutation == "answer_type":
        document["answers"] = [None]
    path.write_text(json.dumps(document), encoding="utf-8")
    assert_invalid(trial_files)


@pytest.mark.parametrize("decision", ["recommend", "conditional", "exclude"])
def test_expected_verified_decisions_without_any_source_are_invalid(trial_files, decision):
    path = trial_files["fixtures"]
    document = json.loads(path.read_text(encoding="utf-8"))
    document["cases"][0]["expected"]["outcomes"][0].update(decision=decision, evidence_ids=[])
    path.write_text(json.dumps(document), encoding="utf-8")
    assert_invalid(trial_files)


def test_unverified_can_legitimately_have_no_available_document(trial_files):
    fixtures = json.loads(trial_files["fixtures"].read_text(encoding="utf-8"))
    answers = json.loads(trial_files["answers"].read_text(encoding="utf-8"))
    fixtures["cases"][0]["raw_inputs"]["reference_materials"] = []
    fixtures["cases"][0]["expected"]["outcomes"][0]["evidence_ids"] = []
    answers["answers"][0]["outcomes"][0]["evidence_ids"] = []
    assert scorer.score(fixtures["cases"], answers)["mechanical_pass"] is True


@pytest.mark.parametrize("name", ["fixtures", "answers"])
@pytest.mark.parametrize("alias", ["same_path", "symlink", "hardlink"])
def test_report_cannot_replace_original_inputs_through_aliases(trial_files, name, alias):
    source = trial_files[name]
    originals = {key: trial_files[key].read_bytes() for key in ("fixtures", "answers")}
    if alias == "same_path":
        trial_files["output"] = source
    else:
        try:
            if alias == "symlink":
                trial_files["output"].symlink_to(source)
            else:
                os.link(source, trial_files["output"])
        except OSError as error:
            pytest.skip(f"Filesystem does not support {alias}: {error}")
    result = invoke(trial_files)
    assert result.returncode == 2
    assert "Output must not overwrite" in result.stderr
    assert all(trial_files[key].read_bytes() == value for key, value in originals.items())


def test_hashes_describe_the_parsed_snapshot_even_if_inputs_change(trial_files, monkeypatch):
    originals = {name: trial_files[name].read_bytes() for name in ("fixtures", "answers")}
    original_score = scorer.score

    def change_inputs_after_parsing(cases, answers):
        for name in ("fixtures", "answers"):
            trial_files[name].write_text('{"later_replacement": true}', encoding="utf-8")
        return original_score(cases, answers)

    monkeypatch.setattr(scorer, "score", change_inputs_after_parsing)
    monkeypatch.setattr(sys, "argv", ["score_evidence_trials.py", *arguments(trial_files)])
    assert scorer.main() == 0
    report = json.loads(trial_files["output"].read_text(encoding="utf-8"))
    assert report["fixture_sha256"] == hashlib.sha256(originals["fixtures"]).hexdigest()
    assert report["answers_sha256"] == hashlib.sha256(originals["answers"]).hexdigest()
    assert report["mechanical_pass"] is True


def test_failed_report_replacement_preserves_previous_report(trial_files, monkeypatch, capsys):
    previous = b'{"previous_report": true}\n'
    trial_files["output"].write_bytes(previous)
    originals = copy.deepcopy({name: trial_files[name].read_bytes()
                               for name in ("fixtures", "answers")})

    def fail_replace(_source, _destination):
        raise OSError("Simulated output failure")

    monkeypatch.setattr(scorer.os, "replace", fail_replace)
    monkeypatch.setattr(sys, "argv", ["score_evidence_trials.py", *arguments(trial_files)])
    assert scorer.main() == 2
    assert "Simulated output failure" in capsys.readouterr().err
    assert trial_files["output"].read_bytes() == previous
    assert not list(trial_files["output"].parent.glob(".evidence-score-*.tmp"))
    assert all(trial_files[name].read_bytes() == value for name, value in originals.items())
