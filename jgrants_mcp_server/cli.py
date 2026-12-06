"""One-shot JGrants commands. No MCP process, port, or daemon is started."""

from __future__ import annotations

import argparse
import errno
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, NoReturn, Sequence

from . import __version__
from .client import API_ROOT, JGrantsClient, JGrantsError
from .files import read_document
from .service import SCHEMA_VERSION, detail_result, files_result, search_result


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise JGrantsError("INVALID_ARGUMENT", message, exit_code=2)


def _common(parser: argparse.ArgumentParser) -> None:
    # SUPPRESS lets a flag appear either before or after the subcommand without
    # a subparser default overwriting the parent's explicit setting.
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="JSONで出力（既定）。ログとエラーはstderrに出力")
    parser.add_argument("--base-url", default=argparse.SUPPRESS,
                        help="APIルート。既定は公式 /exp。JGRANTS_API_BASE_URL でも指定可能")
    parser.add_argument("--timeout", type=float, default=argparse.SUPPRESS,
                        help="接続・各読取等の待ち時間上限秒（既定: 30）。Python版は通信全体の総期限ではない")
    parser.add_argument("--retries", type=int, default=argparse.SUPPRESS,
                        help="一時的な失敗への追加試行数 0〜5（既定: 2）")


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="jgrants",
        description="Jグランツ公開APIを直接使うCLI。MCPサーバー不要。",
        epilog="例: jgrants search --keyword 研究開発 --area 東京都 --acceptance 1 --json",
    )
    _common(parser)
    parser.add_argument("--version", action="version", version=f"jgrants {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=ArgumentParser)

    search = commands.add_parser("search", help="補助金を検索する（既定: 受付期間で絞り込む）")
    search.epilog = (
        "検索条件の正式名称: https://github.com/dj-thank/jgrants-cli/blob/main/"
        "skills/jgrants/references/api-filters.md"
    )
    _common(search)
    search.add_argument("--keyword", required=True, help="検索語、2〜255文字")
    search.add_argument("--area", dest="target_area_search", help="例: 東京都、全国、海外")
    search.add_argument("--industry", help="業種。正式名称は公式APIの選択肢を参照")
    search.add_argument("--purpose", dest="use_purpose", help="利用目的の正式名称")
    search.add_argument("--employees", dest="target_number_of_employees", help="例: 20名以下")
    search.add_argument("--institution", dest="institution_name", help="制度名で絞り込む")
    search.add_argument("--acceptance", type=int, choices=[0, 1], default=1,
                        help="1:受付期間で絞り込む、0:期間で絞り込まない（既定:1）")
    search.add_argument("--sort", default="acceptance_end_datetime",
                        choices=["created_date", "acceptance_start_datetime", "acceptance_end_datetime"])
    search.add_argument("--order", type=str.upper, choices=["ASC", "DESC"], default="ASC")
    search.add_argument("--limit", type=int,
                        help="表示する最大件数。ローカル出力だけを制限し、API通信量は減らさない")

    detail = commands.add_parser("detail", help="補助金の詳細と募集回を取得。添付本文は出力しない")
    _common(detail)
    detail.add_argument("subsidy_id", help="search結果のid")
    detail.add_argument("--api-version", type=int, choices=[1, 2], default=2,
                        help="詳細APIの版（既定:2）。エラー時の自動切替は行わない")

    files = commands.add_parser("files", help="公募要領などを保存し、保存先・サイズ・ハッシュを返す")
    _common(files)
    files.add_argument("subsidy_id", help="search結果のid")
    files.add_argument("--api-version", type=int, choices=[1, 2], default=2)
    files.add_argument("--output", type=Path, default=Path("jgrants-files"),
                       help="保存先の親ディレクトリ。配下に補助金IDのフォルダを作る")
    files.add_argument("--overwrite", action="store_true", help="既存ファイルの置換を明示的に許可")

    read = commands.add_parser("read", help="保存済み資料を読む。PDF/Officeは追加依存が必要")
    read.epilog = (
        "追加変換環境の導入: https://github.com/dj-thank/jgrants-cli/blob/main/"
        "skills/jgrants/references/setup.md"
    )
    _common(read)
    read.add_argument("path", type=Path)
    read.add_argument("--text", action="store_true", help="JSONで包まず抽出本文だけを出力する")
    return parser


def _client(args: argparse.Namespace) -> JGrantsClient:
    return JGrantsClient(
        base_url=getattr(args, "base_url", os.environ.get("JGRANTS_API_BASE_URL", API_ROOT)),
        timeout=getattr(args, "timeout", 30),
        retries=getattr(args, "retries", 2),
    )


def run(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "read":
        return {"schema_version": SCHEMA_VERSION, **read_document(args.path)}
    with _client(args) as client:
        if args.command == "search":
            return search_result(
                client, args.keyword, limit=args.limit,
                acceptance=args.acceptance, sort=args.sort, order=args.order,
                target_area_search=args.target_area_search, industry=args.industry,
                use_purpose=args.use_purpose,
                target_number_of_employees=args.target_number_of_employees,
                institution_name=args.institution_name,
            )
        if args.command == "detail":
            return detail_result(client, args.subsidy_id, version=args.api_version)
        if args.command == "files":
            return files_result(client, args.subsidy_id, args.output,
                                version=args.api_version, overwrite=args.overwrite)
    raise JGrantsError("INVALID_ARGUMENT", "不明なコマンドです。", exit_code=2)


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


def _parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        for argument in arguments:
            argument.encode("utf-8")
    except UnicodeEncodeError:
        raise JGrantsError("INVALID_ARGUMENT", "引数はUTF-8で指定してください。", exit_code=2) from None
    try:
        try:
            return build_parser().parse_args(arguments)
        finally:
            # --help and --version exit from inside argparse. Flush while the
            # CLI's error handlers can still handle a closed/failed pipe.
            sys.stdout.flush()
    except OSError as error:
        _handle_stdout_error(error)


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


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _prepare_stdio()
        args = _parse_arguments(argv)
        if args.command == "read" and args.text and getattr(args, "json", False):
            raise JGrantsError("INVALID_ARGUMENT", "--text と --json は同時に指定できません。", exit_code=2)
        result = run(args)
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
        # A downstream consumer such as `head` can close stdout normally.
        _quiet_stream(sys.stdout)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
