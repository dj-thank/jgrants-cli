"""Reproducibility checks without running timing samples or the Rust toolchain."""

from __future__ import annotations

import copy
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("benchmark_cli", REPOSITORY / "scripts/benchmark_cli.py")
benchmark = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(benchmark)


def search_output():
    return {
        "schema_version": "1.0", "total_count": 2, "returned_count": 2,
        "limited": False, "limit_scope": "local_output_only",
        "search_conditions": {"keyword": "合成試験", "acceptance": 0},
        "subsidies": [
            {"id": "first", "title": "制度一", "amount": 100, "region": None},
            {"id": "second", "title": "制度二", "amount": 200, "region": "東京都"},
        ],
        "metadata": {"resultset": {"count": 2}},
        "source": {"api_url": "http://127.0.0.1/fast", "retrieved_at": "2026-01-01T00:00Z"},
    }


def encoded(value, **kwargs):
    return json.dumps(value, ensure_ascii=False, **kwargs).encode("utf-8")


def test_windows_default_and_environment_binary_override(monkeypatch):
    assert benchmark.default_rust_binary("nt").name == "jgrants.exe"
    assert benchmark.default_rust_binary("posix").name == "jgrants"
    monkeypatch.setenv("JGRANTS_RUST_BIN", "custom release/jgrants.exe")
    args = benchmark.build_parser().parse_args(["--time-bin", "/opt/tools/GNU time"])
    assert args.rust_bin == Path("custom release/jgrants.exe")
    assert args.time_bin == Path("/opt/tools/GNU time")
    assert args.samples == 30
    assert args.rss_samples == 3


def test_semantic_comparison_accepts_formatting_key_order_and_retrieval_time_changes():
    first = search_output()
    second = dict(reversed(list(first.items())))
    second["source"] = {**first["source"], "retrieved_at": "2026-01-02T00:00Z"}
    validator = benchmark.OutputValidator("search_local", 2, None)
    validator(encoded(first, indent=2))
    validator(encoded(second, separators=(",", ":")))
    assert validator.report()["checked_outputs"] == 2
    assert validator.report()["ignored_json_paths"] == ["source.retrieved_at"]
    assert first["source"]["retrieved_at"] == "2026-01-01T00:00Z"


@pytest.mark.parametrize("change", [
    "title", "amount", "order", "null", "removed_field", "added_field", "boolean", "api_url",
    "nested_retrieved_at",
])
def test_matching_counts_cannot_hide_semantic_differences(change):
    first = search_output()
    if change == "nested_retrieved_at":
        first["subsidies"][0]["retrieved_at"] = "original API data"
    second = copy.deepcopy(first)
    if change == "title":
        second["subsidies"][0]["title"] = "different"
    elif change == "amount":
        second["subsidies"][0]["amount"] += 1
    elif change == "order":
        second["subsidies"].reverse()
    elif change == "null":
        second["subsidies"][0]["region"] = 0
    elif change == "removed_field":
        del second["subsidies"][0]["title"]
    elif change == "added_field":
        second["metadata"]["unexpected"] = True
    elif change == "boolean":
        second["limited"] = 0  # Python's ordinary dict equality misses False == 0.
    elif change == "api_url":
        second["source"]["api_url"] = "http://127.0.0.1/different"
    else:
        second["subsidies"][0]["retrieved_at"] = "changed API data"
    validator = benchmark.OutputValidator("search_local", 2, None)
    validator(encoded(first))
    with pytest.raises(RuntimeError, match="Semantic JSON output mismatch"):
        validator(encoded(second))


def test_read_semantic_comparison_checks_metadata_as_well_as_document_text():
    first = {"schema_version": "1.0", "path": "/fixture.txt", "format": "text", "content": "本文"}
    validator = benchmark.OutputValidator("read_utf8", 0, "本文")
    validator(encoded(first))
    with pytest.raises(RuntimeError, match="Semantic JSON output mismatch"):
        validator(encoded({**first, "format": "different"}))


def test_help_remains_implementation_specific_text():
    validator = benchmark.OutputValidator("startup_help", 0, None)
    validator(b"Python CLI: search, detail")
    validator(b"Rust CLI: detail, search")
    assert validator.report()["status"] == "not_applicable"


@pytest.mark.parametrize("output", [
    b"[]", b'{"schema_version":"2.0"}', b"not-json",
    b'{"schema_version":"1.0","total_count":2,"subsidies":null}',
    b'{"schema_version":"1.0","total_count":2,"subsidies":{"a":1,"b":2}}',
])
def test_invalid_output_is_not_a_successful_comparison(output):
    validator = benchmark.OutputValidator("search_local", 2, None)
    with pytest.raises((ValueError, RuntimeError)):
        validator(output)


def test_explicit_gnu_time_path_is_used_without_shell_or_automatic_fallback(monkeypatch, tmp_path):
    requested = tmp_path / "GNU time"
    calls = []
    monkeypatch.setattr(benchmark.shutil, "which", lambda *args, **kwargs: None)

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, b"time (GNU Time) 1.9\n", b"")

    monkeypatch.setattr(benchmark.subprocess, "run", run)
    assert benchmark.gnu_time_command({"PATH": "test-path"}, requested) == str(requested)
    assert calls[0][0] == [str(requested), "--version"]
    assert len(calls) == 1
    assert not calls[0][1].get("shell", False)


def test_gnu_time_can_be_discovered_as_gtime_after_bsd_time(monkeypatch):
    monkeypatch.setattr(
        benchmark.shutil, "which",
        lambda name, **kwargs: "/opt/bin/gtime" if name == "gtime" else "/usr/bin/time",
    )

    def run(command, **kwargs):
        if command[0] == "/usr/bin/time":
            return subprocess.CompletedProcess(command, 1, b"", b"illegal option")
        return subprocess.CompletedProcess(command, 0, b"GNU time 1.9\n", b"")

    monkeypatch.setattr(benchmark.subprocess, "run", run)
    assert benchmark.gnu_time_command({}) == "/opt/bin/gtime"


def test_missing_gnu_time_and_disabled_rss_are_explicitly_unmeasured(monkeypatch, tmp_path):
    def unavailable(*args, **kwargs):
        raise FileNotFoundError("missing")

    monkeypatch.setattr(benchmark.subprocess, "run", unavailable)
    assert benchmark.gnu_time_command({}, tmp_path / "missing-time") is None
    missing = benchmark.peak_rss_samples([], 3, {}, tmp_path, 1, None, lambda _: None)
    disabled = benchmark.peak_rss_samples([], 0, {}, tmp_path, 1, "/time", lambda _: None)
    assert missing["available"] is disabled["available"] is False
    assert "not measured" in missing["reason"]
    assert "disabled" in disabled["reason"]
    assert "samples_kib" not in missing


def test_rss_sampling_uses_requested_tool_and_validates_every_output(monkeypatch, tmp_path):
    calls = []
    outputs = []

    def execute(command, environment, directory, timeout):
        calls.append(command)
        report = Path(command[command.index("-o") + 1])
        report.write_text(str(len(calls) * 100), encoding="utf-8")
        return 0.0, b"validated output"

    monkeypatch.setattr(benchmark, "execute", execute)
    result = benchmark.peak_rss_samples(
        ["/binary", "--help"], 2, {}, tmp_path, 1, "/custom GNU time", outputs.append,
    )
    assert all(command[:3] == ["/custom GNU time", "-f", "%M"] for command in calls)
    assert all(command[-2:] == ["/binary", "--help"] for command in calls)
    assert result["samples_kib"] == [100, 200]
    assert result["median_peak_rss_kib"] == 150
    assert len(outputs) == 2


def test_git_metadata_distinguishes_committed_tree_and_uncommitted_edits(tmp_path):
    if not shutil.which("git"):
        pytest.skip("Git is unavailable")

    def git(*arguments):
        return subprocess.run(
            ["git", *arguments], cwd=tmp_path, check=True, capture_output=True, timeout=5,
        ).stdout.decode().strip()

    git("init", "--quiet")
    source = tmp_path / "source.py"
    source.write_text("original\n", encoding="utf-8")
    git("add", "source.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--quiet", "-m", "Synthetic benchmark metadata fixture")
    clean = benchmark.git_information(os.environ.copy(), tmp_path)
    assert clean["available"]
    assert clean["head"] == git("rev-parse", "HEAD")
    assert clean["tree"] == git("rev-parse", "HEAD^{tree}")
    assert clean["dirty"] is False
    source.write_text("edited\n", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text("untracked\n", encoding="utf-8")
    dirty = benchmark.git_information(os.environ.copy(), tmp_path)
    assert dirty["dirty"] is True
    assert dirty["head"] == clean["head"]
    assert dirty["tree"] == clean["tree"]
    assert dirty["tracked_diff_sha256"] != clean["tracked_diff_sha256"]
    assert dirty["untracked_entries"] == 1


def test_missing_git_metadata_is_marked_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(
        benchmark.subprocess, "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError()),
    )
    assert benchmark.git_information({}, tmp_path)["available"] is False


def test_lock_metadata_records_version_sets_and_exact_file_hash(tmp_path):
    content = (
        'version = 4\n[[package]]\nname = "reqwest"\nversion = "0.12.28"\n'
        '[[package]]\nname = "reqwest"\nversion = "0.11.27"\n'
        '[[package]]\nname = "serde_json"\nversion = "1.0.154"\n'
    ).encode()
    (tmp_path / "Cargo.lock").write_bytes(content)
    info = benchmark.dependency_lock_information(tmp_path)
    assert info["sha256"] == hashlib.sha256(content).hexdigest()
    assert info["selected_versions"]["reqwest"] == ["0.11.27", "0.12.28"]
    assert info["selected_versions"]["serde_json"] == ["1.0.154"]


def test_version_probe_uses_measured_python_and_does_not_require_a_rust_toolchain(monkeypatch, tmp_path):
    python = Path(sys.executable)
    rust = tmp_path / "synthetic-rust-binary"
    rust.write_bytes(b"not executed")
    commands = {"python": [str(python), "-m", "jgrants_mcp_server.cli"], "rust": [str(rust)]}
    calls = []

    def execute(command, environment, directory, timeout):
        calls.append(command)
        if "-c" in command:
            process = subprocess.run(
                command, cwd=directory, env=environment, capture_output=True, check=True, timeout=5,
            )
            return 0.0, process.stdout
        return 0.0, b"synthetic version\n"

    # No Rust or Cargo process is started by this test.
    monkeypatch.setattr(benchmark, "execute", execute)
    monkeypatch.setattr(benchmark, "probe_version", lambda *args: {"available": False})
    info = benchmark.versions(commands, python, rust, os.environ.copy(), tmp_path, 5)
    assert info["python"]["dependency_versions"]["httpx"] == importlib.metadata.version("httpx")
    dependency_call = next(command for command in calls if "-c" in command)
    assert dependency_call[0] == str(python)
    assert info["rust"]["binary_sha256"] == hashlib.sha256(b"not executed").hexdigest()
    assert info["rust"]["toolchain"]["rustc"]["available"] is False
    assert info["rust"]["toolchain"]["cargo"]["available"] is False
