"""Public result contracts, using fixed times and fake API responses."""

from __future__ import annotations

import base64
import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from jgrants_mcp_server import service
from jgrants_mcp_server.client import JGrantsClient, JGrantsError

NOW = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)


def period(start=None, end=None):
    return {"acceptance_start_datetime": start, "acceptance_end_datetime": end}


@pytest.mark.parametrize("dates, expected", [
    (period("2026-12-01T00:00Z", "2026-12-31T23:59Z"), "open"),
    (period("2026-12-08T00:00Z", "2026-12-31T00:00Z"), "upcoming"),
    (period("2026-11-01T00:00Z", "2026-12-06T23:59Z"), "closed"),
    (period("invalid", "2026-12-31T00:00Z"), "unknown"),
    (period("2026-12-01T00:00Z", "invalid"), "unknown"),
    (period(None, None), "unknown"),
    (period("2026-12-01T00:00", "2026-12-31T00:00"), "unknown"),
    (period("2026-12-31T00:00Z", "2026-12-01T00:00Z"), "unknown"),
    (period("2026-12-07T09:00+09:00", "2026-12-08T09:00+09:00"), "open"),
    (period("2026-12-01T00:00:00.100Z", "2026-12-31T00:00:00.100Z"), "open"),
])
def test_acceptance_status_distinguishes_open_upcoming_closed_and_unknown(dates, expected):
    assert service.acceptance_status(dates, NOW) == expected


def test_all_v2_rounds_are_preserved_and_individually_classified():
    subsidy = {
        "id": "fixture1", "title": "複数の募集回",
        "workflow": [
            {"id": "past", "target_area_search": "北海道", **period("2025-01-01T00:00Z", "2025-12-31T00:00Z")},
            {"id": "future", "target_area_search": "東京都", **period("2027-01-01T00:00Z", "2027-12-31T00:00Z")},
            {"id": "active", "target_area_search": "大阪府", **period("2026-12-01T00:00Z", "2026-12-31T00:00Z")},
        ],
    }
    original = copy.deepcopy(subsidy)
    result = service.annotate_periods(subsidy, NOW)
    assert [row["id"] for row in result["workflow"]] == ["past", "future", "active"]
    assert [row["computed_acceptance_status"] for row in result["workflow"]] == ["closed", "upcoming", "open"]
    assert [row["target_area_search"] for row in result["workflow"]] == ["北海道", "東京都", "大阪府"]
    assert result["computed_acceptance_status"] == "open"
    assert subsidy == original


@pytest.mark.parametrize("workflow", [None, []])
def test_null_or_empty_workflows_use_top_level_dates(workflow):
    result = service.annotate_periods({"id": "fixture1", "workflow": workflow, **period("2026-12-01T00:00Z", "2026-12-31T00:00Z")}, NOW)
    assert result["computed_acceptance_status"] == "open"
    assert result["workflow"] == workflow


@pytest.mark.parametrize("workflow", [{"id": "round"}, "unexpected", [None]])
def test_malformed_workflow_is_an_error(workflow):
    with pytest.raises(JGrantsError) as error:
        service.annotate_periods({"workflow": workflow}, NOW)
    assert error.value.code == "INVALID_RESPONSE"


def test_unknown_round_prevents_claiming_all_rounds_closed():
    result = service.annotate_periods({"workflow": [period("2025-01-01T00:00Z", "2025-12-31T00:00Z"), period(None, None)]}, NOW)
    assert result["computed_acceptance_status"] == "unknown"


def test_limit_is_local_and_reported_conditions_match_sent_query(monkeypatch):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"metadata": {"resultset": {"count": 2}}, "result": [{"id": "one"}, {"id": "two"}]})

    monkeypatch.setattr(service, "utc_now", lambda: NOW)
    with JGrantsClient(transport=httpx.MockTransport(handle), retries=0) as client:
        result = service.search_result(client, "  研究開発  ", limit=1, target_area_search=" 東京都 ", order="desc")
    assert len(seen) == 1
    assert "limit" not in seen[0].url.params
    assert seen[0].url.params["keyword"] == "研究開発"
    assert seen[0].url.params["target_area_search"] == "東京都"
    assert result["search_conditions"]["keyword"] == "研究開発"
    assert result["search_conditions"]["target_area_search"] == "東京都"
    assert result["search_conditions"]["order"] == "DESC"
    assert (result["total_count"], result["returned_count"], result["limited"]) == (2, 1, True)
    assert result["metadata"]["resultset"]["count"] == 2
    assert result["source"]["retrieved_at"] == NOW.isoformat()
    assert result["source"]["api_url"].endswith("/v1/public/subsidies")


def test_zero_search_rows_is_successful():
    with JGrantsClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"result": []}))) as client:
        result = service.search_result(client, "該当なし")
    assert result["subsidies"] == []
    assert result["total_count"] == result["returned_count"] == 0
    assert result["limited"] is False
    assert "error" not in result


def test_detail_keeps_v2_metadata_and_never_exposes_base64(monkeypatch):
    encoded = base64.b64encode(b"opaque attachment bytes").decode()
    row = {"id": "fixture1", "title": "制度", "workflow": None, "application_guidelines": {"name": "doc.txt", "data": encoded}}
    seen = []

    def handle(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"result": [row]})

    monkeypatch.setattr(service, "utc_now", lambda: NOW)
    with JGrantsClient(transport=httpx.MockTransport(handle), retries=0) as client:
        result = service.detail_result(client, "fixture1")
    assert seen == ["/exp/v2/public/subsidies/id/fixture1"]
    assert result["api_version"] == 2
    assert result["subsidy"]["workflow"] is None
    assert result["subsidy"]["computed_acceptance_status"] == "unknown"
    assert result["attachments"][0]["available"] is True
    assert encoded not in json.dumps(result)
    assert "data" not in result["subsidy"]["application_guidelines"]
    assert row["application_guidelines"]["data"] == encoded


@pytest.mark.parametrize("rows, code", [([], "NOT_FOUND"), ([{"id": "different"}], "INVALID_RESPONSE"), ([{"id": "fixture1"}, {"id": "fixture1"}], "INVALID_RESPONSE")])
def test_detail_failure_cannot_be_confused_with_success(rows, code):
    with JGrantsClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"result": rows})), retries=0) as client:
        with pytest.raises(JGrantsError) as error:
            service.detail_result(client, "fixture1")
    assert error.value.code == code


def test_api_error_is_propagated_without_a_successful_empty_result():
    with JGrantsClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)), retries=0) as client:
        with pytest.raises(JGrantsError) as error:
            service.search_result(client, "研究開発")
    assert error.value.code == "HTTP_ERROR"
    assert error.value.status_code == 503


def test_files_result_groups_by_id_and_returns_file_hash(tmp_path):
    row = {"id": "fixture1", "application_form": [{"name": "form.txt", "data": base64.b64encode(b"content").decode()}]}
    with JGrantsClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"result": [row]})), retries=0) as client:
        result = service.files_result(client, "fixture1", tmp_path)
    assert result["file_count"] == 1
    assert result["save_directory"] == str(tmp_path / "fixture1")
    assert (tmp_path / "fixture1" / "form.txt").read_bytes() == b"content"
    assert len(result["files"][0]["sha256"]) == 64


def test_files_rejects_non_utf8_output_before_fetch_even_with_no_attachments():
    def forbidden(request):
        pytest.fail("Invalid output path reached the API")

    with JGrantsClient(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(JGrantsError) as captured:
            service.files_result(client, "fixture1", Path("invalid-\udcff"))
    assert captured.value.code == "INVALID_ARGUMENT"
    assert captured.value.exit_code == 2
