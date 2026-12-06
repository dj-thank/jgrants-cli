"""Stable, optional document-converter protocol called by the Rust executable.

This module never invokes the Rust CLI or makes an API request. Importing it
loads only the standard library and the local document handling functions.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from ._stdio import (
    _handle_stdout_error,
    _prepare_stdio,
    _quiet_stream,
    _report_error,
    _write_stdout,
)
from .errors import SCHEMA_VERSION, JGrantsError
from .files import read_document

CONVERTER_PROTOCOL = "1.0"


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise JGrantsError("INVALID_ARGUMENT", message, exit_code=2)


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(prog="jgrants-support", description="Rust jgrants用のPDF/Office変換補助。API通信はRust CLIが担当します。")
    parser.add_argument("--version", action="version", version=f"jgrants-support {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=ArgumentParser)
    read = commands.add_parser("read", help="選択したローカル文書を変換")
    read.add_argument("path", type=Path)
    read.add_argument("--text", action="store_true")
    read.add_argument("--json", action="store_true")
    doctor_parser = commands.add_parser("doctor", help="Pythonと任意の文書変換依存を診断。インストールは行わない")
    doctor_parser.add_argument("--json", action="store_true")
    return parser


def doctor() -> dict[str, Any]:
    def available(module: str) -> bool:
        try:
            # Dependencies may emit warnings on import. Keep the protocol pure
            # and do not reflect exception messages containing local paths.
            with open(os.devnull, "w", encoding="utf-8") as sink:
                with redirect_stdout(sink), redirect_stderr(sink):
                    importlib.import_module(module)
            return True
        except Exception:
            return False

    groups = {
        "pdf": ("pdfplumber",),
        "office": ("markitdown", "mammoth", "pandas", "openpyxl", "xlrd", "pptx"),
    }
    capabilities = {}
    for name, modules in groups.items():
        missing = [module for module in modules if not available(module)]
        capabilities[name] = {"available": not missing, "missing": missing}
    return {
        "schema_version": SCHEMA_VERSION,
        "converter_protocol": CONVERTER_PROTOCOL,
        "helper_version": __version__,
        "python_version": platform.python_version(),
        "capabilities": capabilities,
    }


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _prepare_stdio()
        arguments = list(sys.argv[1:] if argv is None else argv)
        try:
            for argument in arguments:
                argument.encode("utf-8")
                if "\x00" in argument:
                    raise ValueError
        except (UnicodeEncodeError, ValueError):
            raise JGrantsError("INVALID_ARGUMENT", "引数はNULを含まないUTF-8で指定してください。", exit_code=2) from None
        try:
            try:
                args = build_parser().parse_args(arguments)
            finally:
                sys.stdout.flush()
        except OSError as error:
            _handle_stdout_error(error)
        if args.command == "doctor":
            result = doctor()
        else:
            if args.text and args.json:
                raise JGrantsError("INVALID_ARGUMENT", "--textと--jsonは同時に指定できません。", exit_code=2)
            result = {"schema_version": SCHEMA_VERSION, **read_document(args.path)}
        if args.command == "read" and args.text:
            _write_stdout(result["content"])
        else:
            _write_stdout(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except JGrantsError as error:
        return _report_error(error)
    except KeyboardInterrupt:
        return _report_error(JGrantsError("INTERRUPTED", "処理を中断しました。", exit_code=130))
    except BrokenPipeError:
        _quiet_stream(sys.stdout)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
