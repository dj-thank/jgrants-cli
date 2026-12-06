"""HTTP contract tests; no real API calls or MCP server are required."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from jgrants_mcp_server import client as client_module
from jgrants_mcp_server.client import JGrantsClient, JGrantsError


@pytest.fixture(autouse=True)
def no_retry_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(client_module.time, "sleep", sleeps.append)
    return sleeps


def test_search_encodes_all_filters_and_keeps_api_envelope():
    expected = {
        "metadata": {"resultset": {"count": 1}},
        "result": [{"id": "test-id", "title": "設備補助"}],
    }
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=expected)

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        result = client.search(
            " IT ",
            acceptance=0,
            sort="created_date",
            order="desc",
            target_area_search="東京都 / 全国",
            industry="情報通信業",
            use_purpose="設備整備・IT導入をしたい",
            target_number_of_employees="20名以下",
            institution_name="東京都",
        )
    assert result == expected
    request = requests[0]
    assert request.method == "GET"
    assert request.url.host == "api.jgrants-portal.go.jp"
    assert request.url.path == "/exp/v1/public/subsidies"
    assert dict(request.url.params) == {
        "keyword": "IT",
        "acceptance": "0",
        "sort": "created_date",
        "order": "DESC",
        "target_area_search": "東京都 / 全国",
        "industry": "情報通信業",
        "use_purpose": "設備整備・IT導入をしたい",
        "target_number_of_employees": "20名以下",
        "institution_name": "東京都",
    }
    assert request.headers["accept"] == "application/json"


@pytest.mark.parametrize("version", [1, 2])
def test_detail_uses_explicit_version_and_preserves_workflows(version):
    requested = []
    payload = {"result": [{"id": "abc123", "workflow": [{"target_area_search": "東京都"}]}]}

    def handle(request):
        requested.append(request.url.path)
        return httpx.Response(200, json=payload)

    with JGrantsClient(
        base_url="http://127.0.0.1:8080/exp/", transport=httpx.MockTransport(handle)
    ) as client:
        assert client.detail("abc123", version=version) == payload
    assert requested == [f"/exp/v{version}/public/subsidies/id/abc123"]


def test_detail_defaults_to_v2_and_never_falls_back_on_404():
    requested = []

    def handle(request):
        requested.append(request.url.path)
        return httpx.Response(404, text="private upstream message")

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(JGrantsError) as captured:
            client.detail("abc123")
    assert requested == ["/exp/v2/public/subsidies/id/abc123"]
    assert captured.value.as_dict() == {
        "code": "HTTP_ERROR",
        "message": "JGrants API returned HTTP 404.",
        "status_code": 404,
        "retryable": False,
    }


@pytest.mark.parametrize(
    "arguments",
    [
        {"keyword": ""},
        {"keyword": "a"},
        {"keyword": " a "},
        {"keyword": "a" * 256},
        {"keyword": 123},
        {"keyword": "IT", "acceptance": 2},
        {"keyword": "IT", "acceptance": True},
        {"keyword": "IT", "acceptance": "1"},
        {"keyword": "IT", "sort": "wrong"},
        {"keyword": "IT", "sort": []},
        {"keyword": "IT", "order": "up"},
        {"keyword": "IT", "target_area_search": " "},
        {"keyword": "IT", "industry": ["情報通信業"]},
    ],
)
def test_search_rejects_invalid_arguments_before_any_http_request(arguments):
    def forbidden(request):
        pytest.fail("Invalid input reached the network")

    with JGrantsClient(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search(**arguments)
    assert captured.value.code == "INVALID_ARGUMENT"
    assert captured.value.exit_code == 2
    assert captured.value.retryable is False


@pytest.mark.parametrize(
    "subsidy_id", ["", " ", "../secret", "a/b", "a\\b", "%2e%2e", ".", "a" * 19, "x?token=y", None]
)
def test_detail_rejects_unsafe_or_invalid_ids_before_request(subsidy_id):
    def forbidden(request):
        pytest.fail("Invalid ID reached the network")

    with JGrantsClient(transport=httpx.MockTransport(forbidden)) as client:
        with pytest.raises(JGrantsError) as captured:
            client.detail(subsidy_id)
    assert captured.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("version", [0, 3, "2", 2.0, True])
def test_detail_rejects_invalid_api_version(version):
    with JGrantsClient(transport=httpx.MockTransport(lambda _: pytest.fail("network"))) as client:
        with pytest.raises(JGrantsError) as captured:
            client.detail("abc", version=version)
    assert captured.value.exit_code == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"base_url": "file:///etc/passwd"},
        {"base_url": "https://user:secret@example.com/exp"},
        {"base_url": "https://example.com/exp?key=secret"},
        {"base_url": "https://example.com/exp#fragment"},
        {"base_url": 7},
        {"timeout": 0},
        {"timeout": True},
        {"timeout": float("inf")},
        {"timeout": float("nan")},
        {"retries": -1},
        {"retries": 6},
        {"retries": True},
    ],
)
def test_invalid_client_configuration_has_safe_error(kwargs):
    with pytest.raises(JGrantsError) as captured:
        JGrantsClient(**kwargs)
    assert captured.value.exit_code == 2
    assert "secret" not in str(captured.value)


def test_empty_search_result_is_not_an_error():
    payload = {"metadata": {"resultset": {"count": 0}}, "result": []}
    with JGrantsClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as client:
        assert client.search("IT") == payload


@pytest.mark.parametrize(
    "payload", [{}, {"result": None}, {"result": {}}, {"result": ["bad"]}, [], {"result": [], "error": "failed"}]
)
def test_bad_envelope_is_not_misreported_as_empty_search(payload):
    with JGrantsClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert captured.value.code == "INVALID_RESPONSE"
    assert captured.value.retryable is False


@pytest.mark.parametrize("body", [b"", b"<html>upstream error</html>", b'{"result":', b'{"result": [], "x": NaN}', b"\xff"])
def test_invalid_json_returns_sanitized_error(body):
    with JGrantsClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    ) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert captured.value.code == "INVALID_RESPONSE"
    assert "upstream" not in str(captured.value)


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_only_transient_http_statuses_are_retried(status, no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        if len(attempts) < 3:
            return httpx.Response(status, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"result": []})

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        assert client.search("IT") == {"result": []}
    assert len(attempts) == 3
    assert no_retry_sleep == [0.2, 0.2]


@pytest.mark.parametrize("status", [301, 400, 401, 403, 404, 500])
def test_permanent_http_errors_and_redirects_are_not_retried(status, no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        return httpx.Response(
            status, text="access_token=secret", headers={"Location": "https://other.example"}
        )

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert len(attempts) == 1
    assert no_retry_sleep == []
    assert captured.value.status_code == status
    assert captured.value.retryable is False
    assert "secret" not in str(captured.value)


@pytest.mark.parametrize(
    ("exception_type", "code"),
    [(httpx.ReadTimeout, "TIMEOUT"), (httpx.ConnectError, "NETWORK_ERROR"), (httpx.RemoteProtocolError, "NETWORK_ERROR")],
)
def test_transport_failures_have_bounded_retries_and_safe_errors(exception_type, code, no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        raise exception_type("https://user:secret@example.com/?token=private", request=request)

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert len(attempts) == 3
    assert no_retry_sleep == [0.5, 1.0]
    assert captured.value.code == code
    assert captured.value.retryable is True
    assert captured.value.exit_code == 3
    assert "secret" not in str(captured.value.as_dict())
    assert "private" not in str(captured.value.as_dict())


def test_retries_can_be_disabled(no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        return httpx.Response(503)

    with JGrantsClient(retries=0, transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(JGrantsError):
            client.search("IT")
    assert len(attempts) == 1
    assert no_retry_sleep == []


def test_retry_after_is_honored_within_limit(no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json={"result": []})

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        client.search("IT")
    assert no_retry_sleep == [2.0]


@pytest.mark.parametrize(
    "retry_after", ["3600", format_datetime(datetime.now(timezone.utc) + timedelta(hours=1))]
)
def test_long_retry_after_returns_control_without_retrying_early(retry_after, no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        return httpx.Response(429, headers={"Retry-After": retry_after})

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert len(attempts) == 1
    assert no_retry_sleep == []
    assert captured.value.retryable is True


@pytest.mark.parametrize("retry_after", ["nonsense", "nan", "inf"])
def test_malformed_retry_after_uses_bounded_backoff(retry_after, no_retry_sleep):
    attempts = []

    def handle(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(503, headers={"Retry-After": retry_after})
        return httpx.Response(200, json={"result": []})

    with JGrantsClient(transport=httpx.MockTransport(handle)) as client:
        client.search("IT")
    assert no_retry_sleep == [0.5]


def test_declared_oversized_response_is_rejected_without_reading(monkeypatch):
    monkeypatch.setattr(client_module, "MAX_RESPONSE_BYTES", 64)

    class UnreadableStream(httpx.SyncByteStream):
        def __iter__(self):
            pytest.fail("Oversized response body was read")
            yield b""

    with JGrantsClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"Content-Length": "65"}, stream=UnreadableStream())
        )
    ) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert captured.value.code == "RESPONSE_TOO_LARGE"


def test_streamed_body_limit_also_applies_without_content_length(monkeypatch):
    monkeypatch.setattr(client_module, "MAX_RESPONSE_BYTES", 64)

    class LargeStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"result": [], "padding": "'
            yield b"x" * 64
            yield b'"}'

    with JGrantsClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=LargeStream()))
    ) as client:
        with pytest.raises(JGrantsError) as captured:
            client.search("IT")
    assert captured.value.code == "RESPONSE_TOO_LARGE"


def test_context_manager_closes_http_client_even_on_error():
    with pytest.raises(JGrantsError):
        with JGrantsClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(400))
        ) as client:
            client.search("IT")
    assert client._http.is_closed


@pytest.mark.parametrize("setting", ["HTTPS_PROXY", "SSL_CERT_FILE"])
def test_invalid_proxy_or_certificate_settings_are_redacted_configuration_errors(
    monkeypatch, tmp_path, setting
):
    for name in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    private_value = (
        "ftp://private-user:private-password@private-proxy.invalid"
        if setting == "HTTPS_PROXY" else str(tmp_path / "private-missing-ca.pem")
    )
    monkeypatch.setenv(setting, private_value)
    # Client construction does not send a request, even in the unexpected
    # success case. Exercise HTTPX's real environment parsing and file lookup.
    with pytest.raises(JGrantsError) as captured:
        with JGrantsClient():
            pass
    assert captured.value.code == "INVALID_ARGUMENT"
    assert captured.value.exit_code == 2
    assert captured.value.retryable is False
    assert "private" not in str(captured.value.as_dict())
    assert str(tmp_path) not in str(captured.value.as_dict())
