"""MCP schemas and legacy presentation over a mocked Rust process boundary."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jgrants_mcp_server import core
from jgrants_mcp_server.errors import JGrantsError

fastmcp = pytest.importorskip("fastmcp", reason="optional MCP dependencies are not installed")


SOURCE = {"name": "Jグランツ（jGrants）", "retrieved_at": "2026-12-15T12:00:00Z", "api_url": "https://api.jgrants-portal.go.jp/exp/v1/public/subsidies"}


def unpack(result):
    data = getattr(result, "data", None)
    if isinstance(data, dict):
        return data
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    return json.loads(next(content.text for content in result.content if content.type == "text"))


@pytest.fixture
def mock_rust(monkeypatch, tmp_path):
    commands = []

    def install(handler):
        def tracked(arguments):
            commands.append(arguments)
            return handler(arguments)
        monkeypatch.setattr(core.bridge, "invoke", tracked)
        return commands

    monkeypatch.setattr(core, "FILES_DIR", tmp_path / "attachments")
    return install


def test_tools_prompts_resources_and_ping_are_compatible(mock_rust):
    mock_rust(lambda _: pytest.fail("ping and discovery must not run Rust or call the API"))

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            assert set(tools) == {"search_subsidies", "get_subsidy_detail", "get_subsidy_overview", "get_file_content", "ping"}
            search_schema = tools["search_subsidies"].inputSchema
            assert search_schema["required"] == ["keyword"]
            assert set(search_schema["properties"]) == {
                "keyword", "use_purpose", "industry", "target_number_of_employees",
                "target_area_search", "sort", "order", "acceptance", "institution_name",
            }
            assert {prompt.name for prompt in await client.list_prompts()} == {"subsidy_search_guide", "api_usage_agreement"}
            assert {str(item.uri) for item in await client.list_resources()} == {"jgrants://guidelines"}
            assert unpack(await client.call_tool("ping", {}))["status"] == "ok"
            await client.get_prompt("subsidy_search_guide")
            await client.get_prompt("api_usage_agreement")
            await client.read_resource("jgrants://guidelines")

    asyncio.run(check())


def test_mcp_search_delegates_all_filters_as_literal_arguments(mock_rust):
    payload = {"schema_version": "1.0", "total_count": 1, "subsidies": [{"id": "abc123", "title": "補助金"}], "search_conditions": {"keyword": "設備"}, "source": SOURCE}
    commands = mock_rust(lambda _: payload)

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("search_subsidies", {
                "keyword": "設備", "target_area_search": "東京都", "institution_name": "-$(unexpected)",
            }))
            assert result == payload

    asyncio.run(check())
    assert len(commands) == 1
    assert commands[0][0] == "search"
    assert "--area=東京都" in commands[0]
    assert "--institution=-$(unexpected)" in commands[0]
    assert "--keyword=設備" in commands[0]
    assert "--acceptance=1" in commands[0]


def test_mcp_failure_preserves_safe_structured_error(mock_rust):
    def failure(_):
        raise JGrantsError("HTTP_ERROR", "API request failed", status_code=401)
    mock_rust(failure)

    async def check():
        async with fastmcp.Client(core.mcp) as client:
            result = unpack(await client.call_tool("search_subsidies", {"keyword": "設備"}))
            assert result["error_details"]["code"] == "HTTP_ERROR"
            assert result["error_details"]["status_code"] == 401
            assert "subsidies" not in result

    asyncio.run(check())


def test_legacy_detail_uses_one_combined_rust_call_and_retains_attachment_access(mock_rust):
    content = "公募要領の本文\n".encode()
    directory = core.FILES_DIR / "abc123"
    path = directory / "公募要領.txt"
    subsidy = {
        "id": "abc123", "title": "補助金", "detail": "説明", "industry": "情報通信業",
        "acceptance_start_datetime": "2020-01-01T00:00:00Z", "acceptance_end_datetime": "not-a-date",
        "front_subsidy_detail_page_url": "https://www.jgrants-portal.go.jp/subsidy/abc123",
        "computed_acceptance_status": "unknown",
    }

    def save(_):
        directory.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return {
            "schema_version": "1.0", "subsidy": subsidy, "save_directory": str(directory),
            "source": SOURCE, "files": [{"name": path.name, "original_name": path.name,
                "kind": "application_guidelines", "path": str(path), "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest()}],
        }
    commands = mock_rust(save)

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
            assert file["url"] == path.as_uri()
            assert "content_base64" not in json.dumps(result)
            text = unpack(await client.call_tool("get_file_content", file["mcp_access"]["params"]))
            assert text["content_markdown"] == content.decode()
            assert len(commands) == 1
            repeated = unpack(await client.call_tool("get_subsidy_detail", {"subsidy_id": "abc123"}))
            assert "error" not in repeated

    asyncio.run(check())
    assert len(commands) == 2
    for command in commands:
        assert command[:4] == ["files", "abc123", "--api-version", "1"]
        assert "--include-detail" in command and "--overwrite" in command


def test_overview_uses_japanese_calendar_months_and_explicit_scope(mock_rust, monkeypatch):
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(core, "utc_now", lambda: now)
    periods = [
        ("this", "2026-12-31T14:59:59Z", "open"),
        ("next", "2026-12-31T15:00:00Z", "open"),
        ("later", "2027-02-01T00:00Z", "open"),
        ("bad", "bad date", "unknown"),
        ("future", "2027-02-01T00:00Z", "upcoming"),
        ("past", "2026-12-01T00:00Z", "closed"),
    ]
    payload = {"total_count": 6, "search_conditions": {"keyword": "事業", "acceptance": 1}, "source": SOURCE, "subsidies": [
        {"id": identifier, "title": identifier, "computed_acceptance_status": state,
         "acceptance_end_datetime": end, "subsidy_max_limit": 0}
        for identifier, end, state in periods
    ]}
    commands = mock_rust(lambda _: payload)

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
    assert commands == [["search", "--keyword=事業", "--acceptance=1"]] * 2


@pytest.mark.parametrize(("subsidy_id", "filename"), [("..", "secret.txt"), ("abc123", "../../secret.txt"), ("abc123", "/secret.txt")])
def test_saved_files_cannot_escape_storage(mock_rust, subsidy_id, filename):
    mock_rust(lambda _: pytest.fail("Reading a saved file must not use the API"))
    result = asyncio.run(core.get_file_content(subsidy_id, filename))
    assert result["error_details"]["code"] == "INVALID_ARGUMENT"
    assert "content_markdown" not in result


@pytest.mark.skipif(os.name != "posix", reason="requires unprivileged Unix symlinks")
def test_saved_file_symlinks_are_rejected(mock_rust, tmp_path):
    mock_rust(lambda _: pytest.fail("network"))
    directory = core.FILES_DIR / "abc123"
    directory.mkdir(parents=True)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    (directory / "linked.txt").symlink_to(outside)
    result = asyncio.run(core.get_file_content("abc123", "linked.txt"))
    assert result["error_details"]["code"] == "UNSAFE_PATH"
    assert "secret" not in json.dumps(result)


def test_binary_output_requires_explicit_base64_selection(mock_rust):
    mock_rust(lambda _: pytest.fail("network"))
    directory = core.FILES_DIR / "abc123"
    directory.mkdir(parents=True)
    (directory / "sample.bin").write_bytes(b"\x00\x01\x02")
    default_result = asyncio.run(core.get_file_content("abc123", "sample.bin"))
    assert default_result["error_details"]["code"] == "UNSUPPORTED_FORMAT"
    assert "content_base64" not in default_result
    explicit = asyncio.run(core.get_file_content("abc123", "sample.bin", "base64"))
    assert explicit["content_base64"] == "AAEC"


def test_mcp_file_size_is_bounded_before_base64_read(mock_rust, monkeypatch):
    mock_rust(lambda _: pytest.fail("network"))
    monkeypatch.setattr(core, "MAX_SAVED_FILE_BYTES", 4)
    directory = core.FILES_DIR / "abc123"
    directory.mkdir(parents=True)
    (directory / "sample.bin").write_bytes(b"12345")
    result = asyncio.run(core.get_file_content("abc123", "sample.bin", "base64"))
    assert result["error_details"]["code"] == "FILE_TOO_LARGE"


@pytest.mark.parametrize(("argv", "expected"), [
    (["jgrants-mcp"], {"transport": "streamable-http", "host": "127.0.0.1", "port": 8000}),
    (["jgrants-mcp", "--transport", "stdio"], {"transport": "stdio"}),
    (["jgrants-mcp", "--host", "localhost", "--port", "8123"], {"transport": "streamable-http", "host": "localhost", "port": 8123}),
])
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
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(__file__).parents[1])
    environment["JGRANTS_FILES_DIR"] = str(tmp_path / "not-created")
    result = subprocess.run([sys.executable, "-c", "import jgrants_mcp_server.core"], env=environment, cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout == b""
    assert not (tmp_path / "not-created").exists()
