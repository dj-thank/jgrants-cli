"""Converter protocol stays independent of the Rust executable and API."""
from __future__ import annotations

import hashlib
import json
import sys
from types import SimpleNamespace

import pytest

from jgrants_mcp_server import __version__, cli, converter


def test_doctor_reports_missing_modules_without_paths_or_tracebacks(monkeypatch, capsys):
    def unavailable(name):
        raise ImportError("secret local environment path")
    monkeypatch.setattr(converter.importlib, "import_module", unavailable)
    monkeypatch.setenv("JGRANTS_BIN", "/not-installed")
    assert converter.main(["doctor"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    result = json.loads(captured.out)
    assert result["converter_protocol"] == "1.0"
    assert result["helper_version"] == __version__
    assert result["capabilities"]["pdf"] == {"available": False, "missing": ["pdfplumber"]}
    assert not result["capabilities"]["office"]["available"]
    assert "secret" not in captured.out


def test_doctor_import_noise_cannot_corrupt_json(monkeypatch, capsys):
    def noisy_import(name):
        print("unstructured stdout")
        print("unstructured stderr", file=sys.stderr)
        return SimpleNamespace()
    monkeypatch.setattr(converter.importlib, "import_module", noisy_import)
    assert converter.main(["doctor"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    result = json.loads(captured.out)
    assert all(item["available"] and item["missing"] == [] for item in result["capabilities"].values())


def test_dedicated_and_legacy_converter_have_identical_results(tmp_path, monkeypatch, capsys):
    path = tmp_path / "要領.txt"
    path.write_text("対象者の条件\n", encoding="utf-8")
    monkeypatch.setenv("JGRANTS_BRIDGE_ACTIVE", "1")
    monkeypatch.setenv("JGRANTS_BIN", "/not-installed")
    assert converter.main(["read", str(path)]) == 0
    direct = json.loads(capsys.readouterr().out)
    assert cli.main(["--json", "--timeout", "2", "read", str(path)]) == 0
    compatibility = json.loads(capsys.readouterr().out)
    assert direct == compatibility
    assert direct["content"] == "対象者の条件\n"
    assert direct["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("arguments", [["--version"], ["--help"]])
def test_support_diagnostics_do_not_require_rust(arguments, monkeypatch, capsys):
    monkeypatch.setenv("JGRANTS_BIN", "/not-installed")
    assert cli.main(arguments) == 0
    assert "jgrants-support" in capsys.readouterr().out


def test_converter_never_delegates_unknown_commands(monkeypatch, capsys):
    monkeypatch.setenv("JGRANTS_BIN", "/not-installed")
    assert converter.main(["search", "--keyword", "設備"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "INVALID_ARGUMENT"


def test_read_rejects_json_and_text_conflict(tmp_path, capsys):
    path = tmp_path / "doc.txt"
    path.write_text("data")
    assert converter.main(["read", str(path), "--json", "--text"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "INVALID_ARGUMENT"



def test_legacy_read_preserves_literal_option_like_filename(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "--timeout.txt"
    path.write_text("literal filename", encoding="utf-8")
    monkeypatch.setenv("JGRANTS_BIN", "/not-installed")
    assert cli.main(["--json", "read", "--", "--timeout.txt"]) == 0
    assert json.loads(capsys.readouterr().out)["content"] == "literal filename"
    assert cli._local_arguments(["--json", "read", "--", "--timeout", "--base-url"]) == ["read", "--json", "--", "--timeout", "--base-url"]


def test_legacy_entry_validates_unicode_before_choosing_converter(capsys):
    assert cli.main(["--base-url", "\ud800", "read", "ignored.txt"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "INVALID_ARGUMENT"


def test_missing_command_is_an_argument_error(capsys):
    assert cli.main([]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "INVALID_ARGUMENT"
