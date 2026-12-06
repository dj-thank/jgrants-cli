"""Black-box Python/Rust CLI contract checks against loopback fixtures only.

Run with the Python development environment::

    JGRANTS_RUST_BIN=target/release/jgrants .venv/bin/python -m pytest tests_rust -q

An absent default Rust binary skips Rust cases while still checking the Python
baseline. An explicitly selected, missing binary is an error. No test calls the
government API; even error paths receive a loopback-only default API root.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
SEARCH_PATH = "/exp/v1/public/subsidies"
DETAIL_PATH = "/exp/v2/public/subsidies/id/fixture1"


@dataclass
class Reply:
    payload: object = field(default_factory=lambda: {"result": []})
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0


@pytest.fixture
def local_api():
    routes: dict[str, Reply | list[Reply]] = {}
    requests: list[dict] = []
    counts: dict[str, int] = {}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            with lock:
                requests.append({
                    "path": parsed.path,
                    "query": parse_qs(parsed.query, keep_blank_values=True),
                    "accept": self.headers.get("Accept"),
                    "authorization": self.headers.get("Authorization"),
                })
                index = counts.get(parsed.path, 0)
                counts[parsed.path] = index + 1
                selection = routes.get(parsed.path, Reply({"error": "missing fixture"}, 404))
                reply = selection[min(index, len(selection) - 1)] if isinstance(selection, list) else selection
            if reply.delay:
                time.sleep(reply.delay)
            body = reply.payload if isinstance(reply.payload, bytes) else json.dumps(
                reply.payload, ensure_ascii=False
            ).encode("utf-8")
            try:
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for key, value in reply.headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                # A timeout test deliberately closes the connection early.
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()

    def reset_requests():
        with lock:
            requests.clear()
            counts.clear()

    try:
        yield SimpleNamespace(
            url=f"http://127.0.0.1:{server.server_port}/exp",
            routes=routes,
            requests=requests,
            reset=reset_requests,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def command_for(implementation: str) -> list[str]:
    if implementation == "python":
        return [sys.executable, "-m", "jgrants_mcp_server.cli"]
    setting = os.environ.get("JGRANTS_RUST_BIN")
    binary = Path(setting) if setting else REPOSITORY / "target/release/jgrants"
    if not binary.is_absolute():
        binary = REPOSITORY / binary
    if not binary.is_file():
        if setting:
            pytest.fail(f"JGRANTS_RUST_BIN does not exist: {binary}")
        pytest.skip("Build the Rust release binary or set JGRANTS_RUST_BIN")
    return [str(binary)]


@pytest.fixture
def invoke(tmp_path):
    def run(implementation: str, *arguments: str, base_url: str | None = None):
        environment = os.environ.copy()
        for key in list(environment):
            if key.lower().endswith("_proxy") or key in {"SSL_CERT_FILE", "SSL_CERT_DIR"}:
                environment.pop(key)
        environment.update({
            "PYTHONPATH": str(REPOSITORY),
            "PYTHONIOENCODING": "utf-8",
            "NO_PROXY": "127.0.0.1,localhost",
            "JGRANTS_API_BASE_URL": base_url or "http://127.0.0.1:1/exp",
        })
        return subprocess.run(
            [*command_for(implementation), *arguments],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )

    return run


@pytest.fixture(params=["python", "rust"])
def implementation(request):
    command_for(request.param)
    return request.param


def success(process):
    assert process.returncode == 0, process.stderr
    assert process.stderr == "", process.stderr
    result = json.loads(process.stdout)
    assert result["schema_version"] == "1.0"
    assert "error" not in result
    return result


def failure(process, exit_code: int, code: str, *, retryable: bool | None = None):
    assert process.returncode == exit_code, (process.stdout, process.stderr)
    assert process.stdout == ""
    result = json.loads(process.stderr)
    assert result["schema_version"] == "1.0"
    assert result["error"]["code"] == code
    assert isinstance(result["error"]["message"], str)
    assert "Traceback" not in process.stderr
    if retryable is not None:
        assert result["error"]["retryable"] is retryable
    return result


def semantic(value, *, in_error: bool = False):
    """Ignore only declared run-specific values, not substantive result fields."""
    if isinstance(value, dict):
        normalized = {}
        for key, item in value.items():
            if key == "retrieved_at" or (in_error and key == "message"):
                continue
            if key in {"path", "save_directory"} and isinstance(item, str):
                normalized[key] = Path(item).name
            else:
                normalized[key] = semantic(item, in_error=key == "error")
        return normalized
    if isinstance(value, list):
        return [semantic(item, in_error=in_error) for item in value]
    return value


def assert_source(result, api_url):
    assert result["source"]["name"] == "Jグランツ（jGrants）"
    assert result["source"]["api_url"] == api_url
    assert result["source"]["documentation_url"] == "https://developers.digital.go.jp/documents/jgrants/api/"
    timestamp = datetime.fromisoformat(result["source"]["retrieved_at"].replace("Z", "+00:00"))
    assert timestamp.tzinfo is not None


def detail_fixture():
    encoded = base64.b64encode("合成の公募要領。外部通信なし。".encode()).decode()
    return {
        "id": "fixture1",
        "title": "複数募集回の合成補助金",
        "institution_name": "契約テスト制度",
        "granttype": None,
        "subsidy_max_limit": None,
        "front_subsidy_detail_page_url": "https://example.invalid/subsidy/fixture1",
        "workflow": [
            {"id": "past", "target_area_search": "東京都", "fiscal_year_round": None,
             "acceptance_start_datetime": "1999-01-01T00:00Z", "acceptance_end_datetime": "2000-01-01T00:00Z"},
            {"id": "active", "target_area_search": None,
             "acceptance_start_datetime": "2000-01-01T09:00+09:00", "acceptance_end_datetime": "2999-01-01T00:00:00.123Z"},
            {"id": "future", "target_area_search": "大阪府",
             "acceptance_start_datetime": "2999-01-01T00:00Z", "acceptance_end_datetime": "3000-01-01T00:00Z"},
            {"id": "unknown", "acceptance_start_datetime": "invalid", "acceptance_end_datetime": "2999-01-01T00:00Z"},
        ],
        "application_guidelines": {"name": "公募要領.txt", "data": encoded},
        "outline_of_grant": [{"name": "参考.txt", "data": encoded}],
        "application_form": None,
    }


@pytest.mark.parametrize("arguments", [["--help"], ["search", "--help"], ["detail", "--help"], ["--version"]])
def test_help_and_version_are_plain_text_without_network(implementation, invoke, local_api, arguments):
    process = invoke(implementation, *arguments, base_url=local_api.url)
    assert process.returncode == 0, process.stderr
    assert process.stdout.strip()
    assert process.stderr == ""
    assert local_api.requests == []


@pytest.mark.parametrize("position", ["before", "after"])
def test_global_flags_and_normalized_filters(implementation, invoke, local_api, position):
    local_api.routes[SEARCH_PATH] = Reply({"metadata": {"resultset": {"count": 3}}, "result": [
        {"id": "third", "title": "API返却順の先頭", "subsidy_max_limit": None},
        {"id": "first", "title": "二番目"}, {"id": "second", "title": "三番目"},
    ]})
    common = ["--base-url", local_api.url + "/", "--timeout", "2", "--retries", "0", "--json"]
    arguments = [
        "search", "--keyword", "  研究開発  ", "--area", " 東京都 ",
        "--industry", "情報通信業", "--purpose", "研究開発・実証事業を行いたい",
        "--employees", "20名以下", "--institution", " 合成制度 ",
        "--acceptance", "0", "--sort", "created_date", "--order", "desc", "--limit", "2",
    ]
    arguments = common + arguments if position == "before" else arguments + common
    result = success(invoke(implementation, *arguments))
    assert len(local_api.requests) == 1
    request = local_api.requests[0]
    expected = {
        "keyword": "研究開発", "target_area_search": "東京都", "industry": "情報通信業",
        "use_purpose": "研究開発・実証事業を行いたい", "target_number_of_employees": "20名以下",
        "institution_name": "合成制度", "acceptance": "0", "sort": "created_date", "order": "DESC",
    }
    assert request["path"] == SEARCH_PATH
    assert request["query"] == {key: [value] for key, value in expected.items()}
    assert request["accept"] == "application/json"
    assert request["authorization"] is None
    assert result["search_conditions"] == {**expected, "acceptance": 0}
    assert (result["total_count"], result["returned_count"], result["limited"]) == (3, 2, True)
    assert result["limit_scope"] == "local_output_only"
    assert [row["id"] for row in result["subsidies"]] == ["third", "first"]
    assert result["subsidies"][0]["subsidy_max_limit"] is None
    assert_source(result, local_api.url + "/v1/public/subsidies")


def test_empty_search_is_success_and_not_an_api_error(implementation, invoke, local_api):
    local_api.routes[SEARCH_PATH] = Reply({"metadata": {"resultset": {"count": 0}}, "result": []})
    result = success(invoke(implementation, "search", "--keyword", "該当なし", base_url=local_api.url))
    assert result["subsidies"] == []
    assert result["total_count"] == result["returned_count"] == 0
    assert result["limited"] is False


def test_v2_rounds_nulls_dates_and_attachment_redaction(implementation, invoke, local_api):
    row = detail_fixture()
    local_api.routes[DETAIL_PATH] = Reply({"result": [row]})
    result = success(invoke(implementation, "detail", "fixture1", base_url=local_api.url))
    assert result["api_version"] == 2
    subsidy = result["subsidy"]
    assert subsidy["granttype"] is None
    assert subsidy["subsidy_max_limit"] is None
    assert subsidy["workflow"][1]["target_area_search"] is None
    assert [item["id"] for item in subsidy["workflow"]] == ["past", "active", "future", "unknown"]
    assert [item["computed_acceptance_status"] for item in subsidy["workflow"]] == ["closed", "open", "upcoming", "unknown"]
    assert subsidy["computed_acceptance_status"] == "open"
    for original, actual in zip(row["workflow"], subsidy["workflow"]):
        assert all(actual[key] == value for key, value in original.items())
    assert "data" not in subsidy["application_guidelines"]
    assert "data" not in subsidy["outline_of_grant"][0]
    assert row["application_guidelines"]["data"] not in json.dumps(result)
    assert len(result["attachments"]) == 2
    assert all(item["available"] for item in result["attachments"])
    assert_source(result, local_api.url + "/v2/public/subsidies/id/fixture1")


@pytest.mark.parametrize("version", [1, 2])
def test_requested_detail_version_and_null_workflow(implementation, invoke, local_api, version):
    path = f"/exp/v{version}/public/subsidies/id/fixture1"
    local_api.routes[path] = Reply({"result": [{
        "id": "fixture1", "workflow": None,
        "acceptance_start_datetime": "2000-01-01T00:00Z", "acceptance_end_datetime": "2000-12-31T00:00Z",
    }]})
    result = success(invoke(implementation, "detail", "fixture1", "--api-version", str(version), base_url=local_api.url))
    assert result["api_version"] == version
    assert result["subsidy"]["workflow"] is None
    assert result["subsidy"]["computed_acceptance_status"] == "closed"
    assert [request["path"] for request in local_api.requests] == [path]


@pytest.mark.parametrize("rows,exit_code,code", [
    ([], 4, "NOT_FOUND"),
    ([{"id": "different"}], 3, "INVALID_RESPONSE"),
    ([{"id": "fixture1"}, {"id": "fixture1"}], 3, "INVALID_RESPONSE"),
    ([{"id": "fixture1", "workflow": [None]}], 3, "INVALID_RESPONSE"),
])
def test_detail_failures_are_explicit(implementation, invoke, local_api, rows, exit_code, code):
    local_api.routes[DETAIL_PATH] = Reply({"result": rows})
    failure(invoke(implementation, "detail", "fixture1", base_url=local_api.url), exit_code, code)
    assert len(local_api.requests) == 1


def test_files_hashes_duplicate_names_no_clobber_and_explicit_overwrite(implementation, invoke, local_api, tmp_path):
    first = "合成公募要領の本文".encode()
    second = b"independent second document"
    row = {"id": "fixture1", "application_guidelines": [
        {"name": "資料.txt", "data": base64.b64encode(first).decode()},
        {"name": "資料.txt", "data": base64.b64encode(second).decode()},
    ]}
    local_api.routes[DETAIL_PATH] = Reply({"result": [row]})
    output = tmp_path / "downloads"
    args = ["files", "fixture1", "--output", str(output)]
    result = success(invoke(implementation, *args, base_url=local_api.url))
    assert result["file_count"] == 2
    assert [item["name"] for item in result["files"]] == ["資料.txt", "資料_2.txt"]
    for item, expected in zip(result["files"], [first, second]):
        path = Path(item["path"])
        assert path.parent == output / "fixture1"
        assert path.read_bytes() == expected
        assert item["sha256"] == hashlib.sha256(expected).hexdigest()
        assert item["size_bytes"] == len(expected)
        assert item["original_name"] == "資料.txt"
    failure(invoke(implementation, *args, base_url=local_api.url), 4, "FILE_EXISTS")
    assert (output / "fixture1" / "資料.txt").read_bytes() == first
    replacement = b"explicit replacement"
    row["application_guidelines"][0]["data"] = base64.b64encode(replacement).decode()
    replaced = success(invoke(implementation, *args, "--overwrite", base_url=local_api.url))
    assert Path(replaced["files"][0]["path"]).read_bytes() == replacement
    assert replaced["files"][0]["sha256"] == hashlib.sha256(replacement).hexdigest()


def test_invalid_attachment_is_not_a_successful_save(implementation, invoke, local_api, tmp_path):
    local_api.routes[DETAIL_PATH] = Reply({"result": [{"id": "fixture1", "application_form": {
        "name": "invalid.txt", "data": "not!valid!base64",
    }}]})
    output = tmp_path / "invalid-files"
    failure(invoke(implementation, "files", "fixture1", "--output", str(output), base_url=local_api.url), 3, "INVALID_ATTACHMENT_DATA")
    assert not list(output.rglob("invalid.txt"))


def test_local_utf8_read_and_plain_text_mode_do_not_call_api(implementation, invoke, local_api, tmp_path):
    path = tmp_path / "document.txt"
    content = "日本語の文書\n募集条件を確認する。"
    path.write_text("\ufeff" + content, encoding="utf-8")
    result = success(invoke(implementation, "read", str(path), base_url=local_api.url))
    assert result["content"] == content
    assert result["format"] == "text"
    plain = invoke(implementation, "read", str(path), "--text", base_url=local_api.url)
    assert plain.returncode == 0
    assert plain.stdout == content + "\n"
    assert plain.stderr == ""
    failure(invoke(implementation, "--json", "read", str(path), "--text", base_url=local_api.url), 2, "INVALID_ARGUMENT")
    assert local_api.requests == []


@pytest.mark.parametrize("arguments", [
    ["search", "--keyword", "一"],
    ["search", "--keyword", "研究", "--limit", "0"],
    ["search", "--keyword", "研究", "--acceptance", "2"],
    ["search", "--keyword", "研究", "--timeout", "nan"],
    ["search", "--keyword", "研究", "--retries", "6"],
    ["search", "--unknown-argument"],
    ["detail", "../outside"],
])
def test_invalid_arguments_fail_before_http(implementation, invoke, local_api, arguments):
    failure(invoke(implementation, *arguments, base_url=local_api.url), 2, "INVALID_ARGUMENT", retryable=False)
    assert local_api.requests == []


@pytest.mark.parametrize("body", [b"not-json", b'{"result": [], "value": NaN}', {"result": {}}, {"result": ["invalid"]}])
def test_invalid_response_is_not_an_empty_success(implementation, invoke, local_api, body):
    local_api.routes[SEARCH_PATH] = Reply(body)
    failure(invoke(implementation, "search", "--keyword", "研究", base_url=local_api.url), 3, "INVALID_RESPONSE", retryable=False)
    assert len(local_api.requests) == 1


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_transient_http_errors_retry_then_succeed(implementation, invoke, local_api, status):
    local_api.routes[SEARCH_PATH] = [Reply({"message": "private backend data"}, status, {"Retry-After": "0"}), Reply()]
    result = success(invoke(implementation, "search", "--keyword", "研究", "--retries", "1", base_url=local_api.url))
    assert result["total_count"] == 0
    assert len(local_api.requests) == 2


def test_retry_budget_is_additional_attempts(implementation, invoke, local_api):
    local_api.routes[SEARCH_PATH] = Reply({"message": "private backend data"}, 503, {"Retry-After": "0"})
    process = invoke(implementation, "search", "--keyword", "研究", "--retries", "2", base_url=local_api.url)
    error = failure(process, 3, "HTTP_ERROR", retryable=True)
    assert error["error"]["status_code"] == 503
    assert "private backend data" not in process.stderr
    assert len(local_api.requests) == 3


def test_long_retry_after_returns_control_without_early_request(implementation, invoke, local_api):
    local_api.routes[SEARCH_PATH] = Reply({}, 429, {"Retry-After": "60"})
    failure(invoke(implementation, "search", "--keyword", "研究", "--retries", "2", base_url=local_api.url), 3, "HTTP_ERROR", retryable=True)
    assert len(local_api.requests) == 1


@pytest.mark.parametrize("status", [302, 400, 404, 500])
def test_permanent_errors_and_redirects_are_not_followed_or_retried(implementation, invoke, local_api, status):
    local_api.routes[SEARCH_PATH] = Reply({"secret": "private backend data"}, status, {"Location": local_api.url + "/redirect-target"})
    local_api.routes["/exp/redirect-target"] = Reply()
    process = invoke(implementation, "search", "--keyword", "研究", "--retries", "2", base_url=local_api.url)
    error = failure(process, 3, "HTTP_ERROR", retryable=False)
    assert error["error"]["status_code"] == status
    assert "private backend data" not in process.stderr
    assert [request["path"] for request in local_api.requests] == [SEARCH_PATH]


def test_timeout_is_reported_and_does_not_return_empty_success(implementation, invoke, local_api):
    local_api.routes[SEARCH_PATH] = Reply(delay=0.4)
    failure(invoke(implementation, "search", "--keyword", "研究", "--timeout", "0.05", "--retries", "0", base_url=local_api.url), 3, "TIMEOUT", retryable=True)
    assert len(local_api.requests) == 1


def test_timeout_can_retry_with_a_bounded_budget(implementation, invoke, local_api):
    local_api.routes[SEARCH_PATH] = [Reply(delay=0.4), Reply()]
    result = success(invoke(implementation, "search", "--keyword", "研究", "--timeout", "0.05", "--retries", "1", base_url=local_api.url))
    assert result["total_count"] == 0
    assert len(local_api.requests) == 2


def test_v2_http_failure_never_falls_back_to_v1(implementation, invoke, local_api):
    local_api.routes[DETAIL_PATH] = Reply({}, 404)
    local_api.routes["/exp/v1/public/subsidies/id/fixture1"] = Reply({"result": [{"id": "fixture1"}]})
    failure(invoke(implementation, "detail", "fixture1", base_url=local_api.url), 3, "HTTP_ERROR")
    assert [request["path"] for request in local_api.requests] == [DETAIL_PATH]


@pytest.mark.parametrize("operation", ["search", "detail", "files", "read", "http_error"])
def test_python_and_rust_have_equivalent_semantic_outputs(invoke, local_api, tmp_path, operation):
    command_for("rust")
    local_api.routes[SEARCH_PATH] = Reply({"metadata": {"resultset": {"count": 2}}, "result": [
        {"id": "fixture1", "title": "制度一", "subsidy_max_limit": None}, {"id": "fixture2", "title": "制度二"},
    ]})
    local_api.routes[DETAIL_PATH] = Reply({"result": [detail_fixture()]})
    source = tmp_path / "local.txt"
    source.write_text("合成ローカル文書", encoding="utf-8")
    observed = []
    for language in ("python", "rust"):
        if operation == "search":
            args = ["search", "--keyword", " 研究 ", "--limit", "1", "--area", "東京都", "--order", "desc"]
        elif operation == "detail":
            args = ["detail", "fixture1"]
        elif operation == "files":
            args = ["files", "fixture1", "--output", str(tmp_path / language)]
        elif operation == "read":
            args = ["read", str(source)]
        else:
            local_api.routes[SEARCH_PATH] = Reply({"secret": "private backend data"}, 503)
            args = ["search", "--keyword", "研究", "--retries", "0"]
        process = invoke(language, *args, base_url=local_api.url)
        result = failure(process, 3, "HTTP_ERROR") if operation == "http_error" else success(process)
        observed.append(semantic(copy.deepcopy(result)))
    assert observed[0] == observed[1]
