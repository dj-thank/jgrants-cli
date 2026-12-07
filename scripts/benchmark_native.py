#!/usr/bin/env python3
"""Bounded native CLI regression check using only synthetic loopback responses.

This measures complete subprocess calls, not isolated parser CPU time or public
API latency. Both executables receive the same body from one loopback server.
"""
from __future__ import annotations

import argparse
import hashlib
import http.server
import io
import json
import os
import platform
import random
import statistics
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

ROW_COUNT = 1000
PROCESS_TIMEOUT_SECONDS = 10


def digest(data):
    return hashlib.sha256(data).hexdigest()


def synthetic_body():
    return json.dumps({"result": [{
        "id": f"BENCH{index:010d}",
        "title": f"【合成テスト】設備導入・生産性向上支援 {index:04d}",
        "target_area_search": "試験県・試験市",
        "industry": "製造業、情報通信業",
        "target_number_of_employees": "20名以下",
        "use_purpose": "新たな設備導入・業務改善",
        "subsidy_max_limit": 1000000 + index,
        "subsidy_rate": "対象経費の2分の1以内",
        "acceptance_start_datetime": "2020-01-01T00:00:00Z",
        "acceptance_end_datetime": "2100-12-31T23:59:59Z",
        "detail": "実在の制度ではありません。検索処理の性能検証だけに使う日本語の合成本文です。",
        "workflow": [{"id": f"FLOW{index:010d}", "name": "合成・第1回新規公募",
                      "acceptance_start_datetime": "2020-01-01T00:00:00Z",
                      "acceptance_end_datetime": "2100-12-31T23:59:59Z"}],
    } for index in range(ROW_COUNT)], "metadata": {"test_fixture": True, "count": ROW_COUNT}},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def clean_environment():
    environment = dict(os.environ)
    removed = []
    for name in list(environment):
        if name.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"} or name in {
                "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                "JGRANTS_API_BASE_URL"}:
            removed.append(name)
            del environment[name]
    environment["NO_PROXY"] = "127.0.0.1,localhost"
    return environment, sorted(removed)


def measured_call(binary, arguments, environment):
    started = time.perf_counter_ns()
    completed = subprocess.run([str(binary), *arguments], env=environment,
                               capture_output=True, timeout=PROCESS_TIMEOUT_SECONDS)
    elapsed = (time.perf_counter_ns() - started) / 1_000_000
    if completed.returncode or completed.stderr:
        raise ValueError(f"Command failed or wrote stderr: {binary.name} {arguments[0]}")
    return elapsed, completed.stdout


def normalized_search(output):
    document = json.loads(output)
    datetime.fromisoformat(document["source"].pop("retrieved_at"))
    if document.get("total_count") != ROW_COUNT or document.get("returned_count") != ROW_COUNT:
        raise ValueError("Search did not return every synthetic row")
    return document


def summary(samples):
    return {"sample_count": len(samples), "median_ms": statistics.median(samples),
            "min_ms": min(samples), "max_ms": max(samples)}


def write_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, prefix=".native-benchmark-",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def benchmark(binaries, base_url, environment, sample_count, warmup_count, seed):
    randomizer = random.Random(seed)
    records, summaries = [], {}
    outputs = {}
    for workload, arguments in [
        ("help", ["--help"]),
        ("search_1000_rows", ["--base-url", base_url, "--timeout", "5", "--retries", "0",
                              "search", "--keyword", "設備導入", "--acceptance", "0"]),
    ]:
        reference = None
        samples = {name: [] for name in binaries}
        first = randomizer.choice(list(binaries))
        for index in range(-warmup_count, sample_count):
            order = [first] + [name for name in binaries if name != first]
            if index % 2:
                order.reverse()
            for position, name in enumerate(order, 1):
                elapsed, stdout = measured_call(binaries[name], arguments, environment)
                value = stdout if workload == "help" else normalized_search(stdout)
                if reference is None:
                    reference = value
                elif value != reference:
                    raise ValueError(f"Semantic output mismatch: {workload}, {name}, sample {index}")
                if index >= 0:
                    samples[name].append(elapsed)
                    records.append({"workload": workload, "sample_index": index + 1,
                                    "order_within_pair": position, "binary": name,
                                    "elapsed_ms": elapsed, "stdout_bytes": len(stdout),
                                    "exit_code": 0, "semantic_equivalence": True})
        canonical = reference if workload == "help" else json.dumps(
            reference, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        outputs[workload] = {"equivalent": True, "canonical_output_sha256": digest(canonical),
                             "ignored_fields": [] if workload == "help" else ["source.retrieved_at"]}
        summaries[workload] = {name: summary(values) for name, values in samples.items()}
        old = summaries[workload]["baseline"]["median_ms"]
        new = summaries[workload]["candidate"]["median_ms"]
        summaries[workload]["candidate_to_baseline_median_ratio"] = new / old
        summaries[workload]["median_delta_ms"] = new - old
    return records, summaries, outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-archive", type=Path, required=True)
    parser.add_argument("--baseline-sha256", required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--candidate-source", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20261207)
    args = parser.parse_args()
    if not 2 <= args.samples <= 100 or not 0 <= args.warmup <= 10:
        parser.error("Require 2..100 samples and 0..10 warmup calls per binary and workload")
    for source in (args.baseline_archive, args.candidate):
        if args.output.resolve() == source.resolve() or (
                args.output.exists() and source.exists() and args.output.samefile(source)):
            parser.error("--output must not overwrite the baseline archive or candidate executable")
    started = datetime.now(timezone.utc).isoformat()
    archive_bytes = args.baseline_archive.read_bytes()
    if digest(archive_bytes) != args.baseline_sha256.lower():
        raise ValueError("Baseline archive checksum mismatch")
    candidate = args.candidate.resolve(strict=True)
    candidate_digest = digest(candidate.read_bytes())
    environment, removed_variables = clean_environment()
    body = synthetic_body()

    class Handler(http.server.BaseHTTPRequestHandler):
        request_count = 0

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != "/exp/v1/public/subsidies":
                self.send_error(404)
                return
            type(self).request_count += 1
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_arguments):
            pass

    with tempfile.TemporaryDirectory(prefix="jgrants-benchmark-") as directory:
        extracted = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            archive.extractall(extracted, filter="data")
        matches = list(extracted.glob("*/jgrants"))
        if len(matches) != 1:
            raise ValueError("Expected exactly one baseline executable")
        baseline = matches[0]
        metadata = json.loads((baseline.parent / "BUILD.json").read_text(encoding="utf-8"))
        binaries = {"baseline": baseline, "candidate": candidate}
        identities = {name: {"version": measured_call(path, ["--version"], environment)[1]
                             .decode("utf-8").strip(), "executable_sha256": digest(path.read_bytes())}
                      for name, path in binaries.items()}
        identities["baseline"].update(archive_sha256=digest(archive_bytes), build_metadata=metadata)
        identities["candidate"]["reported_source_commit"] = args.candidate_source
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}/exp"
        try:
            records, summaries, equivalence = benchmark(
                binaries, base_url, environment, args.samples, args.warmup, args.seed)
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
    if candidate_digest != digest(candidate.read_bytes()):
        raise ValueError("Candidate executable changed during measurement")
    expected_requests = 2 * (args.samples + args.warmup)
    if Handler.request_count != expected_requests:
        raise ValueError("Unexpected number of loopback requests")
    report = {
        "started_at": started, "finished_at": datetime.now(timezone.utc).isoformat(),
        "result": "completed", "scope": "Warm-cache end-to-end subprocess regression observation; no speed guarantee or public API/model inference measurement.",
        "performance_gate": {"enforced": False,
                             "reason": "Descriptive paired observations; no statistical speedup or latency guarantee is inferred."},
        "platform": {"system": platform.system(), "release": platform.release(),
                     "machine": platform.machine(), "python": platform.python_version(),
                     "logical_cpu_count": os.cpu_count(),
                     "process_affinity_cpu_count": len(os.sched_getaffinity(0))
                     if hasattr(os, "sched_getaffinity") else None},
        "binaries": identities,
        "method": {"clock": "time.perf_counter_ns", "sample_count_per_binary_and_workload": args.samples,
                   "warmup_per_binary_and_workload": args.warmup, "seed": args.seed,
                   "order": "Seeded first executable, alternating order within consecutive paired samples",
                   "measurement_includes": ["process creation", "native CLI startup", "loopback HTTP for search",
                                            "JSON parsing and result transformation for search", "stdout pipe capture"],
                   "measurement_excludes": ["Python output comparison", "public internet", "model inference"],
                   "command_timeout_seconds": PROCESS_TIMEOUT_SECONDS, "http_timeout_seconds": 5,
                   "retries": 0, "environment_variables_removed": removed_variables},
        "fixture": {"test_fixture": True, "row_count": ROW_COUNT, "utf8_body_bytes": len(body),
                    "body_sha256": digest(body), "loopback_request_count": Handler.request_count,
                    "external_api_calls": 0},
        "equivalence": equivalence, "summary": summaries, "samples": records,
        "limitations": ["One shared Linux host; scheduler and co-running work can affect timings.",
                        "Warmups warm the executable, filesystem and server; this is not a cold-start test.",
                        "Baseline is the published Linux build; candidate is a local release build, so compiler/build differences are not isolated.",
                        "The complete CLI command is measured, not parser CPU time alone.",
                        "Reported min/max are observed ranges, not confidence intervals or service guarantees."],
    }
    write_report(args.output, report)
    print(json.dumps({"result": report["result"], "summary": summaries, "equivalence": equivalence},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
