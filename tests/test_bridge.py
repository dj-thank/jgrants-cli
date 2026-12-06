"""Python's boundary is a bounded process protocol, not a second API client."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from jgrants_mcp_server import bridge
from jgrants_mcp_server.errors import JGrantsError


@pytest.fixture
def python_binary(monkeypatch):
    monkeypatch.setattr(bridge, "_executable", lambda: sys.executable)
    monkeypatch.setattr(bridge, "_verify_rust", lambda _: None)
    monkeypatch.delenv("JGRANTS_BRIDGE_TIMEOUT", raising=False)


def test_shell_metacharacters_are_passed_as_literal_arguments(python_binary, tmp_path):
    marker = tmp_path / "must-not-exist"
    literal = f"';$(touch {marker}) & echo text"
    result = bridge.execute(["-c", "import sys; print(sys.argv[1])", literal])
    assert result.returncode == 0
    assert result.stdout.decode().strip() == literal
    assert not marker.exists()


def test_bridge_stdin_closed_and_guard_passed(python_binary):
    result = bridge.execute(["-c", "import os,sys; print(os.environ['JGRANTS_BRIDGE_ACTIVE']); print(len(sys.stdin.read()))"])
    assert result.stdout.splitlines() == [b"1", b"0"]


@pytest.mark.parametrize("stream,limit_name", [("stdout", "MAX_STDOUT_BYTES"), ("stderr", "MAX_STDERR_BYTES")])
def test_output_is_bounded_and_child_stopped(python_binary, monkeypatch, stream, limit_name):
    monkeypatch.setattr(bridge, limit_name, 32)
    with pytest.raises(JGrantsError) as error:
        bridge.execute(["-c", f"import sys,time; sys.{stream}.write('x'*1000000); sys.{stream}.flush(); time.sleep(20)"], timeout=2)
    assert error.value.code == "CLI_OUTPUT_TOO_LARGE"
    assert error.value.exit_code == 4


def test_timeout_reaps_the_child(python_binary, tmp_path):
    marker = tmp_path / "late-write"
    start = time.monotonic()
    with pytest.raises(JGrantsError) as error:
        bridge.execute(["-c", "import time,pathlib,sys; time.sleep(1); pathlib.Path(sys.argv[1]).write_text('late')", str(marker)], timeout=0.15)
    assert error.value.code == "CLI_TIMEOUT"
    assert error.value.retryable
    assert time.monotonic() - start < 3
    assert not marker.exists()


def test_process_start_failure_has_no_environment_or_exception_details(python_binary, monkeypatch):
    def failed(*args, **kwargs):
        raise OSError("secret exception and credentials")
    monkeypatch.setattr(bridge.subprocess, "Popen", failed)
    with pytest.raises(JGrantsError) as error:
        bridge.execute(["search"])
    assert error.value.code == "RUST_EXECUTION_ERROR"
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("value", ["", "nan", "inf", "0", "3601", "bad"])
def test_invalid_bridge_timeout(value, monkeypatch):
    monkeypatch.setenv("JGRANTS_BRIDGE_TIMEOUT", value)
    with pytest.raises(JGrantsError) as error:
        bridge._timeout()
    assert error.value.code == "INVALID_ARGUMENT"


def test_missing_rust_has_installation_guidance(monkeypatch):
    monkeypatch.delenv("JGRANTS_BRIDGE_ACTIVE", raising=False)
    monkeypatch.delenv("JGRANTS_BIN", raising=False)
    monkeypatch.setattr(bridge.shutil, "which", lambda _: None)
    with pytest.raises(JGrantsError) as error:
        bridge.execute(["search"])
    assert error.value.code == "MISSING_RUST_CLI"
    assert "JGRANTS_BIN" in error.value.message
    assert "/releases" in error.value.message


def test_python_launcher_cannot_recurse(monkeypatch):
    monkeypatch.setenv("JGRANTS_BRIDGE_ACTIVE", "1")
    with pytest.raises(JGrantsError) as error:
        bridge.execute(["search"])
    assert error.value.code == "INVALID_RUST_EXECUTABLE"


@pytest.mark.parametrize("arguments", [["\ud800"], ["abc\x00def"], [3]])
def test_invalid_arguments_fail_before_process_start(arguments, monkeypatch):
    monkeypatch.setattr(bridge, "_executable", lambda: pytest.fail("invalid input reached process selection"))
    with pytest.raises(JGrantsError) as error:
        bridge.execute(arguments)
    assert error.value.code == "INVALID_ARGUMENT"


def output(monkeypatch, *, returncode=0, stdout=b"", stderr=b""):
    monkeypatch.setattr(bridge, "execute", lambda _: bridge.Output(returncode, stdout, stderr))


def test_json_output_is_forwarded_without_second_business_implementation(monkeypatch):
    payload = {"schema_version": "1.0", "subsidies": [{"id": "abc", "computed_acceptance_status": "unknown"}], "new_future_field": [1, False, "日本語"]}
    output(monkeypatch, stdout=json.dumps(payload).encode())
    assert bridge.invoke(["search"]) == payload


def test_structured_error_preserves_status_exit_and_retryability(monkeypatch):
    payload = {"schema_version": "1.0", "error": {"code": "HTTP_ERROR", "message": "HTTP failure", "retryable": True, "status_code": 503}}
    output(monkeypatch, returncode=3, stderr=json.dumps(payload).encode())
    with pytest.raises(JGrantsError) as error:
        bridge.invoke(["search"])
    assert error.value.as_dict() == payload["error"]
    assert error.value.exit_code == 3


@pytest.mark.parametrize("payload", [
    b"secret backend body", b"[]", b'{}', b'{"schema_version":"2.0"}',
    b'{"schema_version":"1.0","number":NaN}', b'{"schema_version":"1.0","number":1e400}',
    b'{"schema_version":"1.0","text":"\\ud800"}', b'{"schema_version":"1.0","error":{}}',
    b'{"schema_version":"1.0","nested":' + b'[' * 130 + b'0' + b']' * 130 + b'}',
])
def test_invalid_json_is_redacted(payload, monkeypatch):
    output(monkeypatch, stdout=payload)
    with pytest.raises(JGrantsError) as error:
        bridge.invoke(["search"])
    assert error.value.code == "INVALID_CLI_RESPONSE"
    assert "secret" not in error.value.message


@pytest.mark.parametrize("returncode,stdout,stderr", [
    (0, b'{"schema_version":"1.0"}', b"secret log"),
    (3, b"partial", b"secret failure"),
    (1, b"", b"secret failure"),
    (3, b"", b'{"schema_version":"1.0","error":{"code":"bad","message":"secret","retryable":false}}'),
    (3, b"", b'{"schema_version":"1.0","error":{"code":"HTTP_ERROR","message":"secret","retryable":false,"status_code":true}}'),
])
def test_invalid_exit_contract_is_redacted(returncode, stdout, stderr, monkeypatch):
    output(monkeypatch, returncode=returncode, stdout=stdout, stderr=stderr)
    with pytest.raises(JGrantsError) as error:
        bridge.invoke(["search"])
    assert error.value.code == "INVALID_CLI_RESPONSE"
    assert "secret" not in error.value.message


def test_optional_python_package_does_not_install_a_competing_jgrants_script():
    import tomllib
    config = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert config["project"]["dependencies"] == []
    assert "jgrants" not in config["project"]["scripts"]
    assert config["project"]["scripts"]["jgrants-support"] == "jgrants_mcp_server.cli:main"
    package = Path(__file__).parents[1] / "jgrants_mcp_server"
    assert not (package / "client.py").exists()
    assert not (package / "service.py").exists()


@pytest.mark.parametrize("version", [b"jgrants 0.2.1\n", b"jgrants 0.3.1 (Rust)\n", b"unrelated tool 9.0\n"])
def test_old_python_or_old_rust_cannot_silently_become_api_backend(version, monkeypatch):
    bridge._VERIFIED.clear()
    monkeypatch.setattr(bridge, "_run_process", lambda *args, **kwargs: bridge.Output(0, version, b""))
    with pytest.raises(JGrantsError) as error:
        bridge._verify_rust(sys.executable)
    assert error.value.code == "INCOMPATIBLE_RUST_CLI"
    assert error.value.exit_code == 5


def test_verified_rust_version_is_cached_only_for_unchanged_file(monkeypatch, tmp_path):
    executable = tmp_path / "rust"
    executable.write_bytes(b"first binary")
    calls = []
    bridge._VERIFIED.clear()
    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return bridge.Output(0, b"jgrants 0.4.0 (Rust)\n", b"")
    monkeypatch.setattr(bridge, "_run_process", run)
    bridge._verify_rust(str(executable))
    bridge._verify_rust(str(executable))
    assert len(calls) == 1
    assert calls[0][0][1] == ["--version"]
    assert calls[0][1]["stdout_limit"] == 4096
    executable.write_bytes(b"replacement binary")
    bridge._verify_rust(str(executable))
    assert len(calls) == 2



def test_cancelled_mcp_operation_stops_rust_child(python_binary, tmp_path):
    import asyncio
    import threading

    from jgrants_mcp_server import core

    finished = threading.Event()
    outcomes = []

    def operation():
        try:
            bridge.execute(["-c", "import time; time.sleep(20)"], timeout=10)
        except JGrantsError as error:
            outcomes.append(error.code)
        finally:
            finished.set()
        return {}

    async def run():
        task = asyncio.create_task(core._run(operation))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(finished.wait, 3)
        assert bridge.CANCELLATION.get() is None

    asyncio.run(run())
    assert outcomes == ["INTERRUPTED"]
