"""Bounded, shell-free adapter to the canonical Rust CLI.

There is no HTTP client or JGrants API normalization here. The installed Rust
binary owns those contracts, including retries, limits and file publication.
"""

from __future__ import annotations

import contextvars
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from .errors import SCHEMA_VERSION, JGrantsError

MAX_STDOUT_BYTES = 64 * 1024 * 1024
MAX_STDERR_BYTES = 1024 * 1024
DEFAULT_BRIDGE_TIMEOUT = 300.0
_GUARD = "JGRANTS_BRIDGE_ACTIVE"
_VERIFIED: set[tuple[Any, ...]] = set()
_VERIFY_LOCK = threading.Lock()
CANCELLATION: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("jgrants_cancellation", default=None)


@dataclass(frozen=True)
class Output:
    returncode: int
    stdout: bytes
    stderr: bytes


def _invalid_protocol() -> JGrantsError:
    return JGrantsError(
        "INVALID_CLI_RESPONSE", "Rust CLIから有効なJSONを取得できませんでした。JGRANTS_BINの実行先と版を確認してください。"
    )


def _executable() -> str:
    if os.environ.get(_GUARD) == "1":
        raise JGrantsError(
            "INVALID_RUST_EXECUTABLE", "Rust CLIの代わりにPython互換入口が指定されています。JGRANTS_BINにRust版jgrantsの実行ファイルを指定してください。", exit_code=5
        )
    configured = os.environ.get("JGRANTS_BIN")
    if configured is not None:
        if not configured.strip() or "\x00" in configured:
            raise JGrantsError("INVALID_ARGUMENT", "JGRANTS_BINには実行ファイルを1つ指定してください。", exit_code=2)
        candidate = str(Path(configured).expanduser())
    else:
        candidate = "jgrants"
    executable = shutil.which(candidate)
    if not executable:
        raise JGrantsError(
            "MISSING_RUST_CLI", "Rust版jgrantsが見つかりません。GitHub Releasesから導入し、PATHまたはJGRANTS_BINに実行ファイルを設定してください。https://github.com/dj-thank/jgrants-cli/releases", exit_code=5
        )
    return str(Path(executable).resolve())


def _timeout() -> float:
    value = os.environ.get("JGRANTS_BRIDGE_TIMEOUT", str(DEFAULT_BRIDGE_TIMEOUT))
    try:
        timeout = float(value)
        if not math.isfinite(timeout) or not 1 <= timeout <= 3600:
            raise ValueError
    except ValueError:
        raise JGrantsError("INVALID_ARGUMENT", "JGRANTS_BRIDGE_TIMEOUTは1〜3600秒で指定してください。", exit_code=2) from None
    return timeout


def _verify_rust(executable: str) -> None:
    try:
        metadata = os.stat(executable)
        identity = (executable, metadata.st_dev, metadata.st_ino, metadata.st_size,
                    metadata.st_mtime_ns, metadata.st_ctime_ns)
    except OSError:
        raise JGrantsError("RUST_EXECUTION_ERROR", "Rust CLIの実行ファイルを確認できません。", exit_code=5) from None
    with _VERIFY_LOCK:
        if identity in _VERIFIED:
            return
        result = _run_process(executable, ["--version"], timeout=5, stdout_limit=4096, stderr_limit=4096)
        matched = re.fullmatch(rb"jgrants (\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)? \(Rust\)\r?\n?", result.stdout)
        if (result.returncode != 0 or result.stderr or matched is None
                or tuple(map(int, matched.groups())) < (0, 4, 0)):
            raise JGrantsError(
                "INCOMPATIBLE_RUST_CLI", "Rust版jgrants 0.4.0以上が必要です。旧Python版がPATHで優先されていないか確認し、JGRANTS_BINにRust実行ファイルを指定してください。", exit_code=5
            )
        if len(_VERIFIED) >= 8:
            _VERIFIED.clear()
        _VERIFIED.add(identity)


def execute(arguments: Sequence[str], *, timeout: float | None = None) -> Output:
    """Execute one Rust command and bound its runtime and both output pipes."""
    arguments = list(arguments)
    try:
        for argument in arguments:
            argument.encode("utf-8")
            if "\x00" in argument:
                raise ValueError
    except (AttributeError, UnicodeEncodeError, ValueError):
        raise JGrantsError("INVALID_ARGUMENT", "引数はNULを含まないUTF-8文字列で指定してください。", exit_code=2) from None
    executable = _executable()
    timeout = _timeout() if timeout is None else timeout
    if not math.isfinite(timeout) or timeout <= 0:
        raise JGrantsError("INVALID_ARGUMENT", "実行時間の上限が不正です。", exit_code=2)
    _verify_rust(executable)
    return _run_process(executable, arguments, timeout=timeout)


def _run_process(
    executable: str, arguments: Sequence[str], *, timeout: float,
    stdout_limit: int | None = None, stderr_limit: int | None = None,
) -> Output:
    stdout_limit = MAX_STDOUT_BYTES if stdout_limit is None else stdout_limit
    stderr_limit = MAX_STDERR_BYTES if stderr_limit is None else stderr_limit
    environment = os.environ.copy()
    environment[_GUARD] = "1"
    try:
        process = subprocess.Popen(
            [executable, *arguments], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=environment, shell=False,
        )
    except (OSError, ValueError):
        raise JGrantsError("RUST_EXECUTION_ERROR", "Rust CLIを起動できません。実行権限・OS・JGRANTS_BINを確認してください。", exit_code=5) from None

    buffers = [bytearray(), bytearray()]
    failed = threading.Event()
    exceeded = threading.Event()

    def consume(stream: Any, index: int, limit: int) -> None:
        try:
            with stream:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        return
                    if len(buffers[index]) + len(chunk) > limit:
                        exceeded.set()
                        return
                    buffers[index].extend(chunk)
        except OSError:
            failed.set()

    threads = [
        threading.Thread(target=consume, args=(process.stdout, 0, stdout_limit), daemon=True),
        threading.Thread(target=consume, args=(process.stderr, 1, stderr_limit), daemon=True),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    cancelled = CANCELLATION.get()
    error = None
    try:
        while True:
            if cancelled is not None and cancelled.is_set():
                error = JGrantsError("INTERRUPTED", "処理を中断しました。", exit_code=130)
                break
            if exceeded.is_set():
                error = JGrantsError("CLI_OUTPUT_TOO_LARGE", "Rust CLIの出力が上限を超えました。", exit_code=4)
                break
            if failed.is_set():
                error = _invalid_protocol()
                break
            if process.poll() is not None and not any(thread.is_alive() for thread in threads):
                break
            if time.monotonic() >= deadline:
                error = JGrantsError("CLI_TIMEOUT", "Rust CLIの実行時間が上限を超えました。", retryable=True)
                break
            time.sleep(0.01)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for thread in threads:
            thread.join(timeout=1)
    if error is not None:
        raise error
    return Output(process.returncode, bytes(buffers[0]), bytes(buffers[1]))


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def _reject_constant(value: str) -> None:
    raise ValueError


def _json_object(content: bytes) -> dict[str, Any]:
    try:
        value = json.loads(content.decode("utf-8"), parse_float=_finite_float, parse_constant=_reject_constant)
        if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
            raise ValueError
        # Check Unicode and depth without recursively walking untrusted output.
        stack = [(iter([value]), 0)]
        while stack:
            iterator, depth = stack[-1]
            try:
                item = next(iterator)
            except StopIteration:
                stack.pop()
                continue
            if isinstance(item, (list, dict)):
                if depth >= 128:
                    raise ValueError
                if isinstance(item, dict):
                    for key in item:
                        key.encode("utf-8")
                    stack.append((iter(item.values()), depth + 1))
                else:
                    stack.append((iter(item), depth + 1))
            elif isinstance(item, str):
                item.encode("utf-8")
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise _invalid_protocol() from None


def invoke(arguments: Sequence[str]) -> dict[str, Any]:
    """Return schema 1.0 JSON or the Rust CLI's structured, redacted error."""
    output = execute(arguments)
    if output.returncode == 0:
        if output.stderr:
            raise _invalid_protocol()
        result = _json_object(output.stdout)
        if "error" in result:
            raise _invalid_protocol()
        return result
    if output.stdout or output.returncode not in {2, 3, 4, 5, 130}:
        raise _invalid_protocol()
    envelope = _json_object(output.stderr)
    error = envelope.get("error")
    if (
        not isinstance(error, dict)
        or not isinstance(error.get("code"), str)
        or re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", error["code"]) is None
        or not isinstance(error.get("message"), str)
        or not isinstance(error.get("retryable"), bool)
        or (error.get("status_code") is not None and (
            isinstance(error["status_code"], bool) or not isinstance(error["status_code"], int)
            or not 100 <= error["status_code"] <= 599
        ))
    ):
        raise _invalid_protocol()
    raise JGrantsError(
        error["code"], error["message"], exit_code=output.returncode,
        status_code=error.get("status_code"), retryable=error["retryable"],
    )
