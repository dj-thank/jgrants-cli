"""Subprocess checks against a tiny loopback API, never the public service."""

from __future__ import annotations

import base64
import errno
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("platform,error_number,use_pipe,expected", [
    ("nt", errno.EINVAL, True, True),
    ("nt", errno.EINVAL, False, False),
    ("nt", errno.ENOSPC, True, False),
    ("posix", errno.EINVAL, True, False),
    ("posix", errno.EPIPE, True, True),
])
def test_windows_closed_pipe_classification_preserves_other_write_failures(
    monkeypatch, tmp_path, platform, error_number, use_pipe, expected,
):
    from jgrants_mcp_server import cli

    read_fd, write_fd = os.pipe()
    try:
        with (tmp_path / "output.txt").open("wb") as regular:
            descriptor = write_fd if use_pipe else regular.fileno()
            stream = SimpleNamespace(fileno=lambda: descriptor)
            monkeypatch.setattr(cli, "os", SimpleNamespace(name=platform, fstat=os.fstat))
            assert cli._is_closed_pipe(OSError(error_number, "synthetic failure"), stream) is expected
    finally:
        os.close(read_fd)
        os.close(write_fd)


@pytest.fixture
def local_api():
    routes = {}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            request = urlsplit(self.path)
            requests.append({"path": request.path, "query": parse_qs(request.query)})
            status, payload = routes.get(request.path, (404, {"error": "fixture route missing"}))
            body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/exp", routes=routes, requests=requests)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def run_cli(tmp_path):
    guard = tmp_path / "import_guard"
    guard.mkdir()
    # Fail loudly if a one-shot command imports server or document frameworks.
    # This works even when a developer happens to have the extras installed.
    (guard / "sitecustomize.py").write_text(
        "import os, sys\n"
        "class BlockOptional:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname.split('.')[0] in {'fastmcp','uvicorn','pdfplumber','markitdown'}:\n"
        "            raise RuntimeError('unexpected optional import: ' + fullname)\n"
        "        if fullname == 'socksio' and os.environ.get('TEST_BLOCK_SOCKS') == '1':\n"
        "            raise ImportError('socksio deliberately unavailable in this test')\n"
        "sys.meta_path.insert(0, BlockOptional())\n",
        encoding="utf-8",
    )

    def run(*arguments, base_url=None, environment=None):
        env = os.environ.copy()
        # This subprocess only calls the loopback fixture. Do not let a
        # developer's proxy route local test traffic to an external machine.
        for key in list(env):
            if key.lower().endswith("_proxy"):
                env.pop(key)
        env["PYTHONPATH"] = os.pathsep.join((str(guard), str(REPOSITORY)))
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["JGRANTS_API_BASE_URL"] = base_url or "http://127.0.0.1:1/exp"
        if environment:
            env.update(environment)
        return subprocess.run(
            [sys.executable, "-m", "jgrants_mcp_server.cli", "--timeout", "2", "--retries", "0", *arguments],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10,
        )

    return run


@pytest.mark.parametrize("option_position", ["before", "after"])
def test_search_emits_valid_json_without_mcp_and_limit_is_local(local_api, run_cli, option_position):
    local_api.routes["/exp/v1/public/subsidies"] = (200, {"result": [{"id": "one", "title": "一つ目"}, {"id": "two", "title": "二つ目"}]})
    common = ["--base-url", local_api.url, "--json"]
    command = ["search", "--keyword", "研究開発", "--area", "東京都", "--limit", "1"]
    args = common + command if option_position == "before" else command + common
    process = run_cli(*args)
    assert process.returncode == 0, process.stderr
    assert process.stderr == ""
    result = json.loads(process.stdout)
    assert (result["total_count"], result["returned_count"]) == (2, 1)
    assert result["subsidies"][0]["title"] == "一つ目"
    assert result["limited"] is True
    assert len(local_api.requests) == 1
    query = local_api.requests[0]["query"]
    assert query["keyword"] == ["研究開発"]
    assert query["target_area_search"] == ["東京都"]
    assert query["acceptance"] == ["1"]
    assert "limit" not in query


def test_detail_files_read_workflow_uses_json_and_stores_bytes(local_api, run_cli, tmp_path):
    content = "公募要領の本文\n対象条件を確認してください。"
    encoded = base64.b64encode(content.encode()).decode()
    local_api.routes["/exp/v2/public/subsidies/id/fixture1"] = (200, {"result": [{
        "id": "fixture1", "title": "実行テスト用制度", "workflow": None,
        "application_guidelines": {"name": "公募要領.txt", "data": encoded},
    }]})
    detail = run_cli("detail", "fixture1", base_url=local_api.url)
    assert detail.returncode == 0, detail.stderr
    assert detail.stderr == ""
    result = json.loads(detail.stdout)
    assert result["subsidy"]["id"] == "fixture1"
    assert result["attachments"][0]["name"] == "公募要領.txt"
    assert encoded not in detail.stdout
    assert "data" not in result["subsidy"]["application_guidelines"]

    files = run_cli("files", "fixture1", "--output", str(tmp_path / "downloads"), base_url=local_api.url)
    assert files.returncode == 0, files.stderr
    saved = json.loads(files.stdout)
    path = Path(saved["files"][0]["path"])
    assert path.read_text() == content
    assert saved["file_count"] == 1
    assert len(saved["files"][0]["sha256"]) == 64

    read = run_cli("read", str(path))
    assert read.returncode == 0, read.stderr
    assert json.loads(read.stdout)["content"] == content
    assert len(local_api.requests) == 2  # Local read made no API request.

    duplicate = run_cli("files", "fixture1", "--output", str(tmp_path / "downloads"), base_url=local_api.url)
    assert duplicate.returncode == 4
    assert duplicate.stdout == ""
    assert json.loads(duplicate.stderr)["error"]["code"] == "FILE_EXISTS"


def test_search_zero_rows_and_api_failure_are_distinct(local_api, run_cli):
    route = "/exp/v1/public/subsidies"
    local_api.routes[route] = (200, {"result": []})
    empty = run_cli("search", "--keyword", "該当なし", base_url=local_api.url)
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty.stdout)["subsidies"] == []
    assert empty.stderr == ""

    local_api.routes[route] = (503, {"message": "private backend detail must not leak"})
    failed = run_cli("search", "--keyword", "研究開発", base_url=local_api.url)
    assert failed.returncode == 3
    assert failed.stdout == ""
    error = json.loads(failed.stderr)["error"]
    assert error["code"] == "HTTP_ERROR"
    assert error["status_code"] == 503
    assert error["retryable"] is True
    assert "private backend detail" not in failed.stderr
    assert len(local_api.requests) == 2


@pytest.mark.parametrize("payload", [b"not valid JSON", {"result": {}}, {"unexpected": []}])
def test_invalid_api_response_is_json_error_on_stderr(local_api, run_cli, payload):
    local_api.routes["/exp/v1/public/subsidies"] = (200, payload)
    result = run_cli("search", "--keyword", "研究開発", base_url=local_api.url)
    assert result.returncode == 3
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "INVALID_RESPONSE"
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("args", [
    ["search", "--keyword", "一"],
    ["search", "--keyword", "研究", "--limit", "0"],
    ["search", "--keyword", "研究", "--acceptance", "2"],
    ["search", "--unknown-argument"],
    ["detail", "../outside"],
    ["search", "--keyword", "研究", "--base-url", ""],
    ["search", "--keyword", "研究", "--timeout", "nan"],
])
def test_bad_arguments_fail_without_requesting_api(local_api, run_cli, args):
    result = run_cli(*args, base_url=local_api.url)
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "INVALID_ARGUMENT"
    assert local_api.requests == []


def test_read_text_is_explicit_and_cannot_be_combined_with_json(run_cli, tmp_path):
    path = tmp_path / "example.txt"
    path.write_text("日本語の文書", encoding="utf-8")
    text = run_cli("read", str(path), "--text")
    assert text.returncode == 0
    assert text.stdout == "日本語の文書\n"
    assert text.stderr == ""
    conflict = run_cli("--json", "read", str(path), "--text")
    assert conflict.returncode == 2
    assert conflict.stdout == ""
    assert json.loads(conflict.stderr)["error"]["code"] == "INVALID_ARGUMENT"


def test_missing_detail_is_not_found(local_api, run_cli):
    local_api.routes["/exp/v2/public/subsidies/id/fixture1"] = (200, {"result": []})
    result = run_cli("detail", "fixture1", base_url=local_api.url)
    assert result.returncode == 4
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "NOT_FOUND"


def test_explicit_v1_detail_uses_requested_route(local_api, run_cli):
    local_api.routes["/exp/v1/public/subsidies/id/fixture1"] = (200, {"result": [{
        "id": "fixture1", "acceptance_start_datetime": "2000-01-01T00:00Z",
        "acceptance_end_datetime": "2000-12-31T00:00Z",
    }]})
    result = run_cli("detail", "fixture1", "--api-version", "1", base_url=local_api.url)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["api_version"] == 1
    assert payload["subsidy"]["computed_acceptance_status"] == "closed"
    assert [request["path"] for request in local_api.requests] == ["/exp/v1/public/subsidies/id/fixture1"]


def test_help_does_not_require_network_or_optional_packages(run_cli):
    result = run_cli("--help")
    assert result.returncode == 0
    assert "search" in result.stdout
    assert "detail" in result.stdout
    assert result.stderr == ""


def test_missing_proxy_dependency_reports_json_without_ignoring_proxy(run_cli):
    result = run_cli("search", "--keyword", "研究開発", environment={
        "ALL_PROXY": "socks5://127.0.0.1:1",
        "TEST_BLOCK_SOCKS": "1",
    })
    assert result.returncode == 5
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "MISSING_DEPENDENCY"
    assert "Traceback" not in result.stderr
