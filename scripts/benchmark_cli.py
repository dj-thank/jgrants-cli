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
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]


def absolute_repository_path(value: Path) -> Path:
    return value if value.is_absolute() else (REPOSITORY / value).absolute()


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
    data = json.loads(output)
    if data.get("schema_version") != "1.0":
        raise RuntimeError("Unexpected CLI output schema")
    if scenario == "read_utf8":
        if data.get("content") != read_content:
            raise RuntimeError("UTF-8 document output differs from the benchmark input")
    elif data.get("total_count") != rows or len(data.get("subsidies", [])) != rows:
        raise RuntimeError("Search did not process and return all synthetic rows")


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


def gnu_time_command(environment: dict[str, str]) -> str | None:
    executable = Path("/usr/bin/time")
    if not executable.is_file():
        return None
    try:
        result = subprocess.run(
            [str(executable), "--version"], env=environment,
            capture_output=True, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or b"GNU" not in result.stdout + result.stderr:
        return None
    return str(executable)


def peak_rss_samples(command, count, environment, directory, timeout, gnu_time, validate):
    if not gnu_time or count == 0:
        return {"available": False, "reason": "GNU /usr/bin/time unavailable or RSS sampling disabled"}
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


def versions(commands, python, rust, environment, directory, timeout):
    output = {}
    for name, command in commands.items():
        _, content = execute([*command, "--version"], environment, directory, timeout)
        output[name] = {"command": command, "cli_version": content.decode().strip()}
    _, interpreter = execute([str(python), "--version"], environment, directory, timeout)
    output["python"]["interpreter_version"] = interpreter.decode().strip()
    output["python"]["interpreter_executable_bytes"] = python.stat().st_size
    output["python"]["size_note"] = "Interpreter size only; excludes Python libraries and installed dependencies"
    output["rust"]["binary_bytes"] = rust.stat().st_size
    digest = hashlib.sha256()
    with rust.open("rb") as binary:
        for chunk in iter(lambda: binary.read(1024 * 1024), b""):
            digest.update(chunk)
    output["rust"]["binary_sha256"] = digest.hexdigest()
    output["rust"]["size_note"] = "Executable file size; dynamically linked system libraries are excluded"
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_python = REPOSITORY / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    parser.add_argument("--python", type=Path, default=default_python,
                        help="Python CLI interpreter; defaults to the repository .venv")
    parser.add_argument("--rust-bin", type=Path, default=Path(os.environ.get(
        "JGRANTS_RUST_BIN", str(REPOSITORY / "target/release/jgrants")
    )), help="Release binary; alternatively set JGRANTS_RUST_BIN")
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--warmups", type=int, default=5)
    parser.add_argument("--rows", type=int, default=1000)
    parser.add_argument("--rss-samples", type=int, default=3)
    parser.add_argument("--include-read", action="store_true")
    parser.add_argument("--timeout-seconds", type=float, default=15)
    parser.add_argument("--output", type=Path, help="Also write the complete JSON report to this path")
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
        document.write_text(read_content, encoding="utf-8")
        environment_info = versions(commands, python, rust, environment, directory, args.timeout_seconds)
        time_program = gnu_time_command(environment)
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

                def validate(output, name=scenario):
                    validate_output(name, output, args.rows, read_content)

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
        "implementations": environment_info,
        "configuration": {
            "samples_per_implementation_per_scenario": args.samples,
            "warmups_per_implementation_per_scenario": args.warmups,
            "synthetic_rows": args.rows,
            "synthetic_response_bytes": len(payload),
            "rss_samples_separate_from_timing": args.rss_samples,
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
