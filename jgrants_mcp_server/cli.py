"""Python support entry and migration launcher; API commands belong to Rust."""

from __future__ import annotations

import sys
from typing import Sequence

from . import __version__, bridge, converter
from ._stdio import (
    _handle_stdout_error,
    _prepare_stdio,
    _quiet_stream,
    _report_error,
    _write_stdout,
)
from .errors import JGrantsError

_HELP = """jgrants-support: Rust jgrants用の任意のPython補助

  jgrants-support read PATH [--text|--json]   PDF/Office/UTF-8変換
  jgrants-support doctor                    変換環境の診断
  jgrants-support --version

既存の search / detail / files 等の呼出しは、PATH上のRust版jgrantsへ委譲します。
実行先はJGRANTS_BINで指定できます。PythonだけではAPI検索できません。
通常の利用にはRustの `jgrants --help` を参照してください。
"""


def _local_arguments(arguments: list[str]) -> list[str] | None:
    """Keep only the historic converter alias, without mirroring API flags."""
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in {"--base-url", "--timeout", "--retries"}:
            index += 2
        elif token == "--json" or token.startswith(("--base-url=", "--timeout=", "--retries=")):
            index += 1
        else:
            break
    if index >= len(arguments):
        return None
    if arguments[index] not in {"read", "doctor"}:
        return None
    local = arguments[index:]
    # --json was historically a global flag. Preserve it before a possible
    # end-of-options marker; tokens after `--` are always literal filenames.
    result = [local[0]]
    if "--json" in arguments[:index]:
        result.append("--json")
    index = 1
    while index < len(local):
        token = local[index]
        if token == "--":
            result.extend(local[index:])
            break
        if token in {"--base-url", "--timeout", "--retries"}:
            if index + 1 >= len(local):
                return None
            index += 2
            continue
        if token.startswith(("--base-url=", "--timeout=", "--retries=")):
            index += 1
            continue
        result.append(token)
        index += 1
    return result


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        _prepare_stdio()
        try:
            for argument in arguments:
                argument.encode("utf-8")
                if "\x00" in argument:
                    raise ValueError
        except (AttributeError, UnicodeEncodeError, ValueError):
            raise JGrantsError("INVALID_ARGUMENT", "引数はNULを含まないUTF-8文字列で指定してください。", exit_code=2) from None
        if not arguments:
            raise JGrantsError("INVALID_ARGUMENT", "コマンドを指定してください。jgrants-support --helpで確認できます。", exit_code=2)
        # These diagnostics work even before the Rust CLI has been installed.
        if arguments in (["--version"], ["-V"]):
            _write_stdout(f"jgrants-support {__version__}")
            return 0
        if arguments in (["--help"], ["-h"]):
            _write_stdout(_HELP.rstrip())
            return 0
        local = _local_arguments(arguments)
        if local is not None:
            return converter.main(local)
        output = bridge.execute(arguments)
        try:
            if output.stdout:
                sys.stdout.write(output.stdout.decode("utf-8"))
                sys.stdout.flush()
        except UnicodeError:
            raise JGrantsError("INVALID_CLI_RESPONSE", "Rust CLIの出力がUTF-8ではありません。") from None
        except OSError as error:
            _handle_stdout_error(error)
        if output.stderr and sys.stderr is not None:
            try:
                sys.stderr.write(output.stderr.decode("utf-8"))
                sys.stderr.flush()
            except (OSError, UnicodeError):
                _quiet_stream(sys.stderr)
        return output.returncode if output.returncode >= 0 else 130 if output.returncode == -2 else 3
    except JGrantsError as error:
        return _report_error(error)
    except KeyboardInterrupt:
        return _report_error(JGrantsError("INTERRUPTED", "処理を中断しました。", exit_code=130))
    except BrokenPipeError:
        _quiet_stream(sys.stdout)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
