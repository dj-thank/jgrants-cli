#!/usr/bin/env python3
"""Benchmark Python and release Rust CLIs using only the Python standard library.

The only HTTP server is an in-process loopback fixture. All measured invocations
are fresh subprocesses; warmups warm filesystem/runtime caches, not API caches.
No government API request is made. Peak RSS uses separate GNU time invocations
and is not included in the wall-time samples.

Example:
    python scripts/benchmark_cli.py --samples 30 --include-read --output report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]


def absolute_repository_path(value: Path) -> Path:
    return value if value.is_absolute() else (REPOSITORY / value).absolute()


def default_rust_binary(platform_name: str | None = None) -> Path:
    name = "jgrants.exe" if (platform_name or os.name) == "nt" else "jgrants"
    return REPOSITORY / "target" / "release" / name


def clean_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for key in list(environment):
        if key.lower().endswith("_proxy") or key in {"SSL_CERT_FILE", "SSL_CERT_DIR"}:
            environment.pop(key)
    environment.update({
        "PYTHONPATH": str(REPOSITORY),
        "PYTHONIOENCODING": "utf-8",
        "NO_PROXY": "127.0.0.1,localhost",
        "JGRANTS_API_BASE_URL": "http://127.0.0.1:1/exp",
    })
    return environment


def synthetic_rows(count: int) -> list[dict]:
    return [{
        "id": f"bench{index:010d}",
        "name": f"S-{index:08d}",
        "title": f"合成ベンチマーク用の設備導入・研究開発支援 {index}",
        "institution_name": "合成試験制度（実在の補助金ではありません）",
        "target_area_search": "東京都 / 全国",
        "subsidy_max_limit": 1_000_000 + index,
        "acceptance_start_datetime": "2000-01-01T00:00:00.000Z",
        "acceptance_end_datetime": "2999-12-31T23:59:00.000Z",
        "target_number_of_employees": "20名以下",
    } for index in range(count)]


class FixtureServer:
    def __init__(self, body: bytes):
        self.body = body
        self.requests = 0
        self.lock = threading.Lock()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?", 1)[0]
                valid = path in {
                    "/fast/v1/public/subsidies", "/latency100ms/v1/public/subsidies"
                }
                with fixture.lock:
                    fixture.requests += 1
                if path.startswith("/latency100ms/"):
                    time.sleep(0.1)
                body = fixture.body if valid else b'{"error":"unexpected benchmark route"}'
                try:
                    self.send_response(200 if valid else 404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *_arguments):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True
        )

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_arguments):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def base_url(self, mode: str) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/{mode}"


def execute(command, environment, directory, timeout):
    start = time.perf_counter_ns()
    process = subprocess.run(
        command, cwd=directory, env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    milliseconds = (time.perf_counter_ns() - start) / 1_000_000
    if process.returncode:
        raise RuntimeError(
            f"Command failed (exit {process.returncode}): {command!r}\n"
            + process.stderr.decode("utf-8", errors="replace")[:3000]
        )
    if process.stderr:
        raise RuntimeError(
            "Successful CLI emitted unexpected stderr: "
            + process.stderr.decode("utf-8", errors="replace")[:3000]
        )
    return milliseconds, process.stdout


def validate_output(scenario: str, output: bytes, rows: int, read_content: str | None):
    # Validation runs after the clock has stopped, outside measured wall time.
    if scenario == "startup_help":
        if b"search" not in output or b"detail" not in output:
            raise RuntimeError("Help output did not advertise expected commands")
        return
    data = json.loads(output.decode("utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != "1.0":
        raise RuntimeError("Unexpected CLI output schema")
    if scenario == "read_utf8":
        if data.get("content") != read_content:
            raise RuntimeError("UTF-8 document output differs from the benchmark input")
    elif (
        data.get("total_count") != rows
        or not isinstance(data.get("subsidies"), list)
        or len(data["subsidies"]) != rows
    ):
        raise RuntimeError("Search did not process and return all synthetic rows")
    return data


def semantic_output(data: dict) -> str:
    """Canonical parsed JSON, excluding only the generated retrieval timestamp."""
    normalized = dict(data)
    if isinstance(normalized.get("source"), dict):
        normalized["source"] = {
            key: value for key, value in normalized["source"].items()
            if key != "retrieved_at"
        }
    # Canonical JSON ignores key ordering and whitespace, while keeping array
    # order and distinguishing booleans from numbers (unlike Python's ==).
    return json.dumps(normalized, sort_keys=True, ensure_ascii=True, allow_nan=False)


class OutputValidator:
    def __init__(self, scenario: str, rows: int, read_content: str | None):
        self.scenario = scenario
        self.rows = rows
        self.read_content = read_content
        self.reference: str | None = None
        self.checked_outputs = 0

    def __call__(self, output: bytes):
        data = validate_output(self.scenario, output, self.rows, self.read_content)
        if data is None:  # Help is deliberately implementation-specific text.
            return
        normalized = semantic_output(data)
        if self.reference is None:
            self.reference = normalized
        elif normalized != self.reference:
            raise RuntimeError(
                f"Semantic JSON output mismatch in {self.scenario}; "
                "only source.retrieved_at is excluded"
            )
        self.checked_outputs += 1

    def report(self) -> dict:
        if self.scenario == "startup_help":
            return {"status": "not_applicable", "reason": "Implementation-specific help text"}
        return {
            "status": "passed", "checked_outputs": self.checked_outputs,
            "reference": "First Python warmup output",
            "ignored_json_paths": ["source.retrieved_at"],
            "timing": "After each subprocess timer stops, including warmups and separate RSS runs",
        }


def summarize(samples: list[float]) -> dict:
    ordered = sorted(samples)
    return {
        "sample_count": len(samples),
        "median_ms": statistics.median(samples),
        "p95_ms": ordered[math.ceil(len(ordered) * 0.95) - 1],
        "minimum_ms": ordered[0],
        "maximum_ms": ordered[-1],
        "durations_ms": samples,
    }


def gnu_time_command(environment: dict[str, str], requested: Path | None = None) -> str | None:
    if requested is not None:
        # A bare executable name can be found on PATH (e.g. macOS gtime); paths
        # follow the same repository-relative convention as --rust-bin.
        found = shutil.which(str(requested), path=environment.get("PATH"))
        candidates = [found or str(absolute_repository_path(requested))]
    else:
        candidates = [
            "/usr/bin/time",
            shutil.which("gtime", path=environment.get("PATH")),
            shutil.which("time", path=environment.get("PATH")),
        ]
    for executable in dict.fromkeys(value for value in candidates if value):
        try:
            result = subprocess.run(
                [executable, "--version"], env=environment,
                capture_output=True, timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if not result.returncode and b"GNU" in result.stdout + result.stderr:
            return executable
    return None


def peak_rss_samples(command, count, environment, directory, timeout, gnu_time, validate):
    if count == 0:
        return {"available": False, "reason": "RSS sampling disabled (--rss-samples 0)"}
    if not gnu_time:
        return {"available": False, "reason": "GNU time unavailable; RSS was not measured"}
    samples = []
    for index in range(count):
        report = directory / f"rss-{index}.txt"
        _ignored_time, output = execute(
            [gnu_time, "-f", "%M", "-o", str(report), *command],
            environment, directory, timeout,
        )
        validate(output)
        samples.append(int(report.read_text(encoding="utf-8").strip()))
    return {
        "available": True,
        "unit": "KiB",
        "sample_count": count,
        "median_peak_rss_kib": statistics.median(samples),
        "maximum_peak_rss_kib": max(samples),
        "samples_kib": samples,
        "method": "Separate GNU time -f %M runs; not wall-time samples",
    }


def probe_version(command, environment, directory) -> dict:
    """Observe an optional host tool without making its presence a requirement."""
    try:
        result = subprocess.run(
            command, cwd=directory, env=environment, capture_output=True, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "command": command, "reason": "Tool unavailable or timed out"}
    if result.returncode:
        return {"available": False, "command": command, "reason": "Version command failed"}
    return {
        "available": True, "command": command,
        "version": (result.stdout + result.stderr).decode("utf-8", errors="replace").strip(),
    }


def git_information(environment, repository: Path = REPOSITORY) -> dict:
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD", "HEAD^{tree}"], cwd=repository,
            env=environment, capture_output=True, timeout=3, check=True,
        ).stdout.decode("ascii").splitlines()
        status = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=normal"],
            cwd=repository, env=environment, capture_output=True, timeout=3, check=True,
        ).stdout
        difference = subprocess.run(
            ["git", "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--binary", "HEAD", "--"],
            cwd=repository,
            env=environment, capture_output=True, timeout=3, check=True,
        ).stdout
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return {"available": False, "reason": "Git checkout metadata unavailable"}
    if len(revision) != 2:
        return {"available": False, "reason": "Git revision could not be identified"}
    return {
        "available": True, "head": revision[0], "tree": revision[1],
        "tree_scope": "HEAD commit tree; uncommitted edits are indicated separately",
        "dirty": bool(status), "tracked_diff_sha256": hashlib.sha256(difference).hexdigest(),
        "untracked_entries": sum(entry.startswith(b"?? ") for entry in status.split(b"\0")),
    }


def dependency_lock_information(repository: Path = REPOSITORY) -> dict:
    path = repository / "Cargo.lock"
    if not path.is_file():
        return {"available": False, "reason": "Cargo.lock unavailable"}
    content = path.read_bytes()
    packages = tomllib.loads(content.decode("utf-8")).get("package", [])
    selected = {"chrono", "clap", "reqwest", "rustls", "serde_json"}
    return {
        "available": True, "sha256": hashlib.sha256(content).hexdigest(),
        "selected_versions": {
            name: sorted({item["version"] for item in packages if item["name"] == name})
            for name in sorted(selected)
        },
        "scope": "Current Cargo.lock; the measured binary must be built from this checkout",
    }


def versions(commands, python, rust, environment, directory, timeout):
    output = {}
    for name, command in commands.items():
        _, content = execute([*command, "--version"], environment, directory, timeout)
        output[name] = {"command": command, "cli_version": content.decode().strip()}
    _, interpreter = execute([str(python), "--version"], environment, directory, timeout)
    output["python"]["interpreter_version"] = interpreter.decode().strip()
    output["python"]["interpreter_executable_bytes"] = python.stat().st_size
    output["python"]["size_note"] = "Interpreter size only; excludes Python libraries and installed dependencies"
    # Query the measured interpreter, not the harness's Python environment.
    dependency_probe = """
import importlib.metadata
import json
import re
pending = ['httpx']
seen = set()
versions = {}
while pending:
    name = re.sub(r'[-_.]+', '-', pending.pop()).lower()
    if name in seen:
        continue
    seen.add(name)
    try:
        distribution = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        continue
    versions[name] = distribution.version
    for requirement in distribution.requires or []:
        match = re.match(r'[A-Za-z0-9][A-Za-z0-9._-]*', requirement)
        if match:
            pending.append(match.group())
print(json.dumps(versions, sort_keys=True))
"""
    _, dependencies = execute(
        [str(python), "-c", dependency_probe], environment, directory, timeout,
    )
    output["python"]["dependency_versions"] = json.loads(dependencies)
    output["python"]["dependency_scope"] = (
        "Installed distributions in the HTTPX dependency closure, including installed optional dependencies"
    )
    output["rust"]["binary_bytes"] = rust.stat().st_size
    digest = hashlib.sha256()
    with rust.open("rb") as binary:
        for chunk in iter(lambda: binary.read(1024 * 1024), b""):
            digest.update(chunk)
    output["rust"]["binary_sha256"] = digest.hexdigest()
    output["rust"]["size_note"] = "Executable file size; dynamically linked system libraries are excluded"
    output["rust"]["dependency_lock"] = dependency_lock_information()
    output["rust"]["toolchain"] = {
        "rustc": probe_version(["rustc", "--version", "--verbose"], environment, REPOSITORY),
        "cargo": probe_version(["cargo", "--version"], environment, REPOSITORY),
        "scope": "Tools in the benchmark environment; the binary does not embed its build toolchain",
    }
    return output


def host_information() -> dict:
    model = platform.processor()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(errors="replace").splitlines():
            if line.startswith("model name"):
                model = line.partition(":")[2].strip()
                break
    result = {
        "platform": platform.platform(), "machine": platform.machine(),
        "cpu_model": model, "logical_cpu_count": os.cpu_count(),
        "harness_python": platform.python_version(),
    }
    if hasattr(os, "sched_getaffinity"):
        result["cpu_affinity_count"] = len(os.sched_getaffinity(0))
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    default_python = REPOSITORY / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    parser.add_argument("--python", type=Path, default=default_python,
                        help="Python CLI interpreter; defaults to the repository .venv")
    parser.add_argument("--rust-bin", type=Path, default=Path(os.environ.get(
        "JGRANTS_RUST_BIN", str(default_rust_binary())
    )), help="Release binary; alternatively set JGRANTS_RUST_BIN")
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=5)
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--rss-samples", type=int, default=3)
    parser.add_argument("--time-bin", type=Path,
                        help="GNU time executable for separate RSS samples; otherwise auto-detected")
    parser.add_argument("--include-read", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=15)
    parser.add_argument("--output", type=Path, help="Also write the complete JSON report to this path")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.samples < 30:
        parser.error("--samples must be at least 30")
    if args.warmups < 1 or args.rows < 1 or args.rss_samples < 0:
        parser.error("warmups and rows must be positive; rss-samples must be non-negative")
    if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be a positive finite number")
    python = absolute_repository_path(args.python)
    rust = absolute_repository_path(args.rust_bin)
    if not python.is_file() or not rust.is_file():
        parser.error("Python interpreter and Rust release binary must both exist")
    commands = {
        "python": [str(python), "-m", "jgrants_mcp_server.cli"],
        "rust": [str(rust)],
    }
    environment = clean_environment()
    source_info = git_information(environment)
    started = datetime.now(timezone.utc)
    payload = json.dumps({
        "metadata": {"resultset": {"count": args.rows}},
        "result": synthetic_rows(args.rows),
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    results = {}
    with tempfile.TemporaryDirectory(prefix="jgrants-benchmark-") as temporary:
        directory = Path(temporary)
        read_content = "合成公募要領の本文。対象者・募集期間・補助率を確認する。\n" * 1000
        document = directory / "fixture.txt"
        document.write_text(read_content, encoding="utf-8", newline="\n")
        environment_info = versions(commands, python, rust, environment, directory, args.timeout_seconds)
        time_program = gnu_time_command(environment, args.time_bin)
        time_info = (
            probe_version([time_program, "--version"], environment, directory)
            if time_program else {"available": False, "reason": "GNU time unavailable"}
        )
        with FixtureServer(payload) as fixture:
            scenarios = {
                "startup_help": ["--help"],
                "search_local": ["--base-url", fixture.base_url("fast"), "--retries", "0",
                                 "search", "--keyword", "合成試験", "--acceptance", "0", "--json"],
                "search_with_100ms_latency": ["--base-url", fixture.base_url("latency100ms"), "--retries", "0",
                                             "search", "--keyword", "合成試験", "--acceptance", "0", "--json"],
            }
            if args.include_read:
                scenarios["read_utf8"] = ["read", str(document), "--json"]
            for scenario, arguments in scenarios.items():
                request_count_before = fixture.requests
                samples = {"python": [], "rust": []}
                output_sizes = {}

                validate = OutputValidator(scenario, args.rows, read_content)

                for _ in range(args.warmups):
                    for name in commands:
                        _, output = execute([*commands[name], *arguments], environment, directory, args.timeout_seconds)
                        validate(output)
                for index in range(args.samples):
                    # Alternating order avoids giving one implementation all
                    # the earlier or later samples as host conditions change.
                    order = ("python", "rust") if index % 2 == 0 else ("rust", "python")
                    for name in order:
                        elapsed, output = execute([*commands[name], *arguments], environment, directory, args.timeout_seconds)
                        validate(output)
                        samples[name].append(elapsed)
                        output_sizes[name] = len(output)
                result = {name: summarize(values) for name, values in samples.items()}
                for name in commands:
                    result[name]["last_output_bytes"] = output_sizes[name]
                    result[name]["peak_rss"] = peak_rss_samples(
                        [*commands[name], *arguments], args.rss_samples,
                        environment, directory, args.timeout_seconds, time_program, validate,
                    )
                result["python_over_rust_median_ratio"] = result["python"]["median_ms"] / result["rust"]["median_ms"]
                result["python_over_rust_p95_ratio"] = result["python"]["p95_ms"] / result["rust"]["p95_ms"]
                result["median_difference_ms"] = result["python"]["median_ms"] - result["rust"]["median_ms"]
                result["synthetic_server_delay_ms"] = 100 if scenario == "search_with_100ms_latency" else 0
                result["local_http_requests"] = fixture.requests - request_count_before
                result["semantic_validation"] = validate.report()
                expected_requests = 0 if scenario in {"startup_help", "read_utf8"} else 2 * (
                    args.warmups + args.samples + (args.rss_samples if time_program else 0)
                )
                if result["local_http_requests"] != expected_requests:
                    raise RuntimeError("Unexpected HTTP count; a cache, retry, or fixture mismatch affected the benchmark")
                results[scenario] = result
    completed = datetime.now(timezone.utc)
    report = {
        "benchmark_schema_version": "1.0",
        "started_at_utc": started.isoformat(),
        "started_at_jst": started.astimezone(timezone(timedelta(hours=9))).isoformat(),
        "completed_at_utc": completed.isoformat(),
        "environment": host_information(),
        "source": source_info,
        "implementations": environment_info,
        "configuration": {
            "samples_per_implementation_per_scenario": args.samples,
            "warmups_per_implementation_per_scenario": args.warmups,
            "synthetic_rows": args.rows,
            "synthetic_response_bytes": len(payload),
            "rss_samples_separate_from_timing": args.rss_samples,
            "requested_time_binary": str(args.time_bin) if args.time_bin else None,
            "gnu_time": time_info,
            "p95_method": "nearest-rank: sorted samples[ceil(0.95*n)-1]",
            "timing": "perf_counter_ns around subprocess launch, execution and captured output",
            "sample_order": "Python then Rust on even samples; Rust then Python on odd samples",
        },
        "scenarios": results,
        "limitations": [
            "No live government API calls; this does not measure or establish production network speed.",
            "Fresh CLI subprocesses with warmed filesystem/runtime caches; not a cold-machine measurement.",
            "The 100 ms delay is synthetic and identical for both implementations; server payloads are not cached by the clients.",
            "Captured JSON serialization and pipe output are included; validation and RSS instrumentation are outside timing samples.",
            "Git state and installed toolchain describe the benchmark checkout and environment; they do not prove how a prebuilt Rust binary was compiled.",
            "Results describe this machine, binaries and test workload; they are not universal speed guarantees.",
        ],
    }
    serialized = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized, encoding="utf-8")
    sys.stdout.write(serialized)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Benchmark failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
