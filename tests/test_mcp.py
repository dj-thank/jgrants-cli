"""Exercise the optional MCP adapter in process, with all HTTP traffic mocked."""

import asyncio
import base64
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from jgrants_mcp_server import core, service
from jgrants_mcp_server.client import JGrantsClient

fastmcp = pytest.importorskip("fastmcp", reason="optional MCP dependencies are not installed")


def unpack(result):
    data = getattr(result, "data", None)
    if isinstance(data, dict):
        return data
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    return json.loads(next(content.text for content in result.content if content.type == "text"))


@pytest.fixture
def mock_api(monkeypatch, tmp_path):
    requests = []

    def install(handler):
        def tracked(request):
            requests.append(request)
            return handler(request)

        monkeypatch.setattr(
            core, "JGrantsClient",
            lambda: JGrantsClient(transport=httpx.MockTransport(tracked), retries=0),
        )
        return requests

    monkeypatch.setattr(core, "FILES_DIR", tmp_path / "attachments")
    return install


def test_tools_prompts_resources_and_ping_are_compatible(mock_api):
    mock_api(lambda _: pytest.fail("ping and discovery must not call the public API"))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            assert {tool.name for tool in await client.list_tools()} == {
                "search_subsidies", "get_subsidy_detail", "get_subsidy_overview", "get_file_content", "ping"
            }
            assert {prompt.name for prompt in await client.list_prompts()} == {
                "subsidy_search_guide", "api_usage_agreement"
            }
            assert {str(item.uri) for item in await client.list_resources()} == {"jgrants://guidelines"}
            assert unpack(await client.call_tool("ping", {}))["status"] == "ok"
            await client.get_prompt("subsidy_search_guide")
            await client.get_prompt("api_usage_agreement")
            await client.read_resource("jgrants://guidelines")

    asyncio.run(check())


def test_mcp_search_delegates_to_shared_client_and_preserves_filters(mock_api):
    requests = mock_api(lambda _: httpx.Response(200, json={"result": [{"id": "abc123", "title": "補助金"}]}))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("search_subsidies", {
                "keyword": "設備", "target_area_search": "東京都", "institution_name": "東京都",
            }))
            assert result["total_count"] == 1
            assert result["subsidies"][0]["id"] == "abc123"
            assert result["search_conditions"]["keyword"] == "設備"
            assert result["source"]["name"] == "Jグランツ（jGrants）"

    asyncio.run(check())
    assert len(requests) == 1
    assert requests[0].url.path == "/exp/v1/public/subsidies"
    assert requests[0].url.params["target_area_search"] == "東京都"
    assert requests[0].url.params["institution_name"] == "東京都"


def test_mcp_api_failure_is_an_explicit_safe_error(mock_api):
    mock_api(lambda _: httpx.Response(401, text="secret response body"))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("search_subsidies", {"keyword": "設備"}))
            assert result["error_details"]["code"] == "HTTP_ERROR"
            assert result["error_details"]["status_code"] == 401
            assert "subsidies" not in result
            assert "secret" not in json.dumps(result)

    asyncio.run(check())


def test_legacy_detail_uses_v1_once_and_retains_attachment_access(mock_api):
    content = "公募要領の本文\n".encode()
    payload = {
        "result": [{
            "id": "abc123", "title": "補助金", "detail": "説明", "industry": "情報通信業",
            "acceptance_start_datetime": "2020-01-01T00:00:00Z",
            "acceptance_end_datetime": "not-a-date",
            "front_subsidy_detail_page_url": "https://www.jgrants-portal.go.jp/subsidy/abc123",
            "application_guidelines": {"name": "公募要領.txt", "data": base64.b64encode(content).decode()},
        }]
    }
    requests = mock_api(lambda _: httpx.Response(200, json=payload))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("get_subsidy_detail", {"subsidy_id": "abc123"}))
            assert result["api_version"] == 1
            assert result["id"] == "abc123"
            assert result["target"]["industry"] == "情報通信業"
            assert result["status"] == "不明"
            assert result["application_url"].endswith("/abc123")
            file = result["files"]["application_guidelines"][0]
            assert file["size"] == len(content)
            assert Path(file["path"]).read_bytes() == content
            assert "content_base64" not in json.dumps(result)
            text = unpack(await client.call_tool("get_file_content", file["mcp_access"]["params"]))
            assert text["content_markdown"] == content.decode()
            assert len(requests) == 1
            # Repeated legacy detail calls replace the same downloaded file,
            # preserving the old tool's behavior instead of failing on exists.
            repeated = unpack(await client.call_tool("get_subsidy_detail", {"subsidy_id": "abc123"}))
            assert "error" not in repeated

    asyncio.run(check())
    assert len(requests) == 2
    assert all(request.url.path == "/exp/v1/public/subsidies/id/abc123" for request in requests)


def test_overview_uses_japanese_calendar_months_and_explicit_scope(mock_api, monkeypatch):
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(core, "utc_now", lambda: now)
    monkeypatch.setattr(service, "utc_now", lambda: now)
    periods = [
        ("this", "2026-12-01T00:00Z", "2026-12-31T14:59:59Z"),
        ("next", "2026-12-01T00:00Z", "2026-12-31T15:00:00Z"),
        ("later", "2026-12-01T00:00Z", "2027-02-01T00:00Z"),
        ("bad", "2026-12-01T00:00Z", "bad date"),
        ("future", "2027-01-01T00:00Z", "2027-02-01T00:00Z"),
        ("past", "2026-11-01T00:00Z", "2026-12-01T00:00Z"),
    ]
    payload = {"result": [
        {"id": identifier, "title": identifier, "acceptance_start_datetime": start,
         "acceptance_end_datetime": end, "subsidy_max_limit": 0}
        for identifier, start, end in periods
    ]}
    requests = mock_api(lambda _: httpx.Response(200, json=payload))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("get_subsidy_overview", {}))
            assert result["statistics_scope"]["keyword"] == "事業"
            assert result["statistics_scope"]["acceptance"] == 1
            assert result["calendar_timezone"] == "Asia/Tokyo"
            assert result["by_deadline_period"] == {
                "accepting": 3, "this_month": 1, "next_month": 1,
                "after_next_month": 2, "past_deadline": 1, "unknown": 1,
            }
            assert result["unknown_acceptance_count"] == 1
            assert result["by_amount_range"]["under_1m"] == 6
            csv_result = unpack(await client.call_tool("get_subsidy_overview", {"output_format": "csv"}))
            assert csv_result["statistics_scope"] == result["statistics_scope"]
            assert "今月締切,1" in csv_result["deadline_statistics"]

    asyncio.run(check())
    assert requests[0].url.params["keyword"] == "事業"
    assert requests[0].url.params["acceptance"] == "1"


@pytest.mark.parametrize(
    ("subsidy_id", "filename"), [("..", "secret.txt"), ("abc123", "../../secret.txt"), ("abc123", "/secret.txt")]
)
def test_saved_files_cannot_escape_storage(mock_api, subsidy_id, filename):
    mock_api(lambda _: pytest.fail("Reading a saved file must not use the API"))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("get_file_content", {
                "subsidy_id": subsidy_id, "filename": filename,
            }))
            assert result["error_details"]["code"] == "INVALID_ARGUMENT"
            assert "content_markdown" not in result

    asyncio.run(check())


def test_saved_file_symlinks_are_rejected(mock_api, tmp_path):
    mock_api(lambda _: pytest.fail("network"))
    directory = core.FILES_DIR / "abc123"
    directory.mkdir(parents=True)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    (directory / "linked.txt").symlink_to(outside)
    result = asyncio.run(core.get_file_content("abc123", "linked.txt"))
    assert result["error_details"]["code"] == "UNSAFE_PATH"
    assert "secret" not in json.dumps(result)


def test_binary_output_requires_explicit_base64_selection(mock_api):
    mock_api(lambda _: pytest.fail("network"))
    directory = core.FILES_DIR / "abc123"
    directory.mkdir(parents=True)
    (directory / "sample.bin").write_bytes(b"\x00\x01\x02")
    default_result = asyncio.run(core.get_file_content("abc123", "sample.bin"))
    assert "error" in default_result
    assert default_result["error_details"]["code"] == "UNSUPPORTED_FORMAT"
    assert "content_base64" not in default_result
    explicit = asyncio.run(core.get_file_content("abc123", "sample.bin", "base64"))
    assert explicit["content_base64"] == "AAEC"


def test_mcp_file_size_is_bounded_before_base64_read(mock_api, monkeypatch):
    mock_api(lambda _: pytest.fail("network"))
    monkeypatch.setattr(core, "MAX_SAVED_FILE_BYTES", 4)
    directory = core.FILES_DIR / "abc123"
    directory.mkdir(parents=True)
    (directory / "sample.bin").write_bytes(b"12345")
    result = asyncio.run(core.get_file_content("abc123", "sample.bin", "base64"))
    assert result["error_details"]["code"] == "FILE_TOO_LARGE"


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["jgrants-mcp"], {"transport": "streamable-http", "host": "127.0.0.1", "port": 8000}),
        (["jgrants-mcp", "--transport", "stdio"], {"transport": "stdio"}),
        (["jgrants-mcp", "--host", "localhost", "--port", "8123"],
         {"transport": "streamable-http", "host": "localhost", "port": 8123}),
    ],
)
def test_entry_point_selects_transport_without_starting_server(monkeypatch, argv, expected):
    calls = []
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(core.mcp, "run", lambda **kwargs: calls.append(kwargs))
    core.main()
    assert calls == [expected]


def test_missing_mcp_dependency_has_actionable_message(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["jgrants-mcp"])
    monkeypatch.setattr(core, "mcp", None)
    with pytest.raises(SystemExit) as captured:
        core.main()
    assert captured.value.code == 5
    assert ".[mcp]" in capsys.readouterr().err


def test_import_does_not_create_storage_or_start_listener(tmp_path):
    repository = Path(__file__).resolve().parents[1]
    storage = tmp_path / "should-not-exist"
    environment = dict(os.environ, PYTHONPATH=str(repository), JGRANTS_FILES_DIR=str(storage))
    imported = subprocess.run(
        [sys.executable, "-c", "import jgrants_mcp_server.core"], cwd=tmp_path,
        env=environment, capture_output=True, text=True, timeout=30,
    )
    assert imported.returncode == 0, imported.stderr
    assert not storage.exists()
