"""Offline public diagnostics and recovery, independent of optional parsers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]


@pytest.fixture
def run_rust(tmp_path):
    setting = os.environ.get("JGRANTS_RUST_BIN")
    binary = Path(setting) if setting else REPOSITORY / "target/release" / (
        "jgrants.exe" if os.name == "nt" else "jgrants"
    )
    if not binary.is_absolute():
        binary = REPOSITORY / binary
    if not binary.is_file():
        if setting:
            pytest.fail(f"JGRANTS_RUST_BIN does not exist: {binary}")
        pytest.skip("Build the Rust CLI or set JGRANTS_RUST_BIN")

    def run(*arguments, python=None):
        environment = {
            **os.environ,
            "JGRANTS_API_BASE_URL": "http://127.0.0.1:1/unused",
            "JGRANTS_PYTHON": python or str(tmp_path / "missing-python"),
        }
        return subprocess.run(
            [str(binary), *arguments], cwd=tmp_path, env=environment,
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )

    return run


def test_missing_python_diagnostic_is_actionable_and_does_not_call_api(run_rust):
    process = run_rust("doctor", "--format", "pdf", "--json")
    assert process.returncode == 0, process.stderr
    assert process.stderr == ""
    report = json.loads(process.stdout)
    assert report["ready"] is False
    assert report["network_checked"] is False
    assert report["converter"]["error"]["code"] == "MISSING_DEPENDENCY"
    assert report["python_selection"] == {"source": "JGRANTS_PYTHON"}
    recovery = report["recovery"]
    assert recovery["diagnostic_command"] == ["jgrants", "doctor", "--format", "pdf", "--json"]
    assert recovery["environment_variable"] == "JGRANTS_PYTHON"
    assert "[pdf] @ https://github.com/dj-thank/jgrants-cli/" in recovery["install_steps"][1]["argv"][-1]
    assert "files" in recovery["fallback"]["available_commands"]
    assert "missing-python" not in process.stdout


def test_text_diagnostic_and_utf8_read_do_not_need_python(run_rust, tmp_path):
    process = run_rust("doctor", "--format", "text")
    assert process.returncode == 0
    report = json.loads(process.stdout)
    assert report["ready"] is True
    assert report["converter"]["status"] == "not_checked"
    path = tmp_path / "公募要領.txt"
    path.write_text("本文はUTF-8です。", encoding="utf-8")
    process = run_rust("read", str(path))
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["content"] == "本文はUTF-8です。"


def test_pdf_error_explains_recovery_and_keeps_stdout_clean(run_rust, tmp_path):
    path = tmp_path / "公募要領 ' dollars $.pdf"
    path.write_bytes(b"%PDF-fixture: parser unavailable")
    process = run_rust("read", str(path))
    assert process.returncode == 5
    assert process.stdout == ""
    error = json.loads(process.stderr)["error"]
    assert error["code"] == "MISSING_DEPENDENCY"
    assert error["recovery"]["diagnostic_command"] == [
        "jgrants", "doctor", "--format", "pdf", "--json",
    ]
    assert "Traceback" not in process.stderr


def test_installed_helper_protocol_reaches_rust_without_api_or_bridge(run_rust):
    # This uses the same environment in which CI installed the helper. Missing
    # optional parser imports are legitimate capabilities, not test skips.
    helper = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-m", "jgrants_mcp_server.converter", "doctor"],
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert helper.returncode == 0, helper.stderr
    expected = json.loads(helper.stdout)
    process = run_rust("doctor", "--format", "pdf", python=sys.executable)
    assert process.returncode == 0, process.stderr
    report = json.loads(process.stdout)
    assert report["converter"]["converter_protocol"] == "1.0"
    assert report["converter"]["capabilities"] == expected["capabilities"]
    assert report["ready"] == expected["capabilities"]["pdf"]["available"]
