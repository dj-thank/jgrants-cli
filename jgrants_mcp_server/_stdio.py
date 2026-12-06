"""UTF-8 output/error handling shared by the converter and compatibility launcher."""
from __future__ import annotations

import errno
import json
import os
import stat
import sys
from typing import Any, NoReturn

from .errors import SCHEMA_VERSION, JGrantsError


def _output_error() -> JGrantsError:
    return JGrantsError("OUTPUT_ERROR", "標準出力へ書き込めませんでした。", exit_code=4)


def _prepare_stdio() -> None:
    # JSON and extracted text have the same UTF-8 contract on redirected
    # Windows streams and on Unix, regardless of the caller's code page.
    # Prepare stderr first so even a missing stdout is reported in UTF-8.
    for name, stream in (("stderr", sys.stderr), ("stdout", sys.stdout)):
        if stream is None or getattr(stream, "closed", False):
            if name == "stdout":
                raise _output_error()
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="strict")
            except OSError as error:
                if name == "stdout":
                    _handle_stdout_error(error)
                _quiet_stream(stream)
                raise _output_error() from None


def _quiet_stream(stream: Any) -> None:
    # A buffered write can fail again during interpreter shutdown and replace
    # our chosen exit code with 120. Redirect the failed real FD before exit.
    try:
        descriptor = stream.fileno()
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), descriptor)
    except (AttributeError, OSError, ValueError):
        pass  # In-memory streams used by embedding applications have no FD.


def _is_closed_pipe(error: OSError, stream: Any) -> bool:
    if isinstance(error, BrokenPipeError) or error.errno == errno.EPIPE:
        return True
    # The Windows C runtime can report a closed pipe as EINVAL (CPython
    # bpo-19612/bpo-30418). Check the destination as well: an invalid regular
    # file write, full disk, or other I/O error must remain a failure.
    if os.name == "nt" and error.errno == errno.EINVAL:
        try:
            return stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode)
        except (AttributeError, OSError, ValueError):
            pass
    return False


def _handle_stdout_error(error: OSError) -> NoReturn:
    if _is_closed_pipe(error, sys.stdout):
        raise BrokenPipeError from None
    _quiet_stream(sys.stdout)
    raise _output_error() from None


def _write_stdout(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError as error:
        _handle_stdout_error(error)


def _report_error(error: JGrantsError) -> int:
    if sys.stderr is None or getattr(sys.stderr, "closed", False):
        return error.exit_code
    try:
        print(json.dumps({"schema_version": SCHEMA_VERSION, "error": error.as_dict()},
                         ensure_ascii=False), file=sys.stderr, flush=True)
    except OSError:
        _quiet_stream(sys.stderr)
    return error.exit_code

