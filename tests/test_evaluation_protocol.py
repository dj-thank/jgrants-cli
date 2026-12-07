"""The live evaluator must never turn broken output into evidence of zero results."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts import evaluate_scenarios as audit


def response():
    return {"schema_version": "1.0", "subsidies": [], "total_count": 0,
            "returned_count": 0, "limited": False,
            "source": {"api_url": "https://example.invalid/subsidies",
                       "retrieved_at": "2026-12-07T00:00:00Z"}}


def invoke(monkeypatch, data, code=0):
    payload = data.encode() if isinstance(data, str) else json.dumps(data).encode()
    monkeypatch.setattr(audit.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=code, stdout=payload, stderr=payload))
    return audit.run("fixture-cli", ["search", "--keyword", "設備"])


@pytest.mark.parametrize("payload", ["not-json", "", "null", "[]", "{}",
                                    '{"x":NaN}', '{"schema_version":"1.0","schema_version":"2.0"}'])
def test_malformed_success_cannot_pass_zero_result_control(monkeypatch, payload):
    result = invoke(monkeypatch, payload)
    assert result["exit"] != 0
    assert result["process_exit"] == 0
    assert result["error"] in {"INVALID_CLI_JSON", "INVALID_CLI_RESPONSE"}
    assert not (result["exit"] == 0 and not audit.rows(result))


@pytest.mark.parametrize("patch", [
    {"subsidies": {}}, {"subsidies": [None]}, {"subsidies": [{"title": "broken"}]},
    {"returned_count": True}, {"returned_count": 2}, {"total_count": -1},
    {"limited": True}, {"schema_version": "2.0"}, {"source": None},
    {"error": {"code": "NETWORK_ERROR"}},
])
def test_missing_or_inconsistent_response_fields_fail(monkeypatch, patch):
    result = invoke(monkeypatch, response() | patch)
    assert result["exit"] != 0
    assert result["error"] == "INVALID_CLI_RESPONSE"


def test_real_empty_response_and_api_error_are_distinct(monkeypatch):
    empty = invoke(monkeypatch, response())
    assert empty["exit"] == 0 and audit.rows(empty) == [] and empty["error"] is None
    error = invoke(monkeypatch, {"error": {"code": "NETWORK_ERROR"}}, 3)
    assert error["exit"] == 3 and error["error"] == "NETWORK_ERROR"


def test_failed_process_without_error_envelope_is_a_protocol_failure(monkeypatch):
    assert invoke(monkeypatch, {}, 3)["error"] == "INVALID_CLI_RESPONSE"


@pytest.mark.parametrize("failure,code", [(OSError(), "PROCESS_START_ERROR"),
    (subprocess.TimeoutExpired("fixture", 75), "PROCESS_TIMEOUT")])
def test_process_failure_is_unavailable_not_zero(monkeypatch, failure, code):
    def fail(*a, **kw):
        raise failure
    monkeypatch.setattr(audit.subprocess, "run", fail)
    result = audit.run("fixture-cli", ["search", "--keyword", "設備"])
    assert result["exit"] != 0 and result["error"] == code


def test_partial_document_evidence_is_not_complete_and_detail_failure_fails():
    assert audit.execution_status([{"status": "pass"}, {"status": "unavailable_or_partial"}]) == "partial"
    assert audit.execution_status([{"status": "review_candidate", "v2_evidence": {"exit": 3}}]) == "failed"
    assert audit.execution_status([{"status": "retrieval_error"}]) == "failed"
    assert audit.execution_status([{"status": "no_review_candidate"}]) == "complete"


def test_cache_is_per_binary_and_per_audit(monkeypatch):
    audit.reset_session()
    calls = []
    def fake(binary, args, **kwargs):
        calls.append((binary, args))
        return {"exit": 0, "data": {}, "error": None}
    monkeypatch.setattr(audit, "run", fake)
    for binary in ("old", "old", "new", "new"):
        audit.search(binary, "設備")
        audit.detail(binary, "abc")
    assert len(calls) == 4
    audit.reset_session()
    audit.search("new", "設備")
    audit.detail("new", "abc")
    assert len(calls) == 6
    audit.reset_session()
