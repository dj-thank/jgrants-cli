"""Optional document conversion only. API and attachment storage are owned by Rust."""

from __future__ import annotations

import hashlib
import io
import mimetypes
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from .errors import JGrantsError

_MAX_FILE_BYTES = 25 * 1024 * 1024
_TEXT_SUFFIXES = {".txt", ".text", ".md", ".json", ".csv", ".tsv", ".log", ".yaml", ".yml"}
_OFFICE_SUFFIXES = {".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".html", ".htm", ".xml", ".rtf"}
_ARCHIVE_SUFFIXES = {".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar"}


def absolute_path(path: Path) -> Path:
    """Resolve a path that can be represented faithfully in the JSON output."""
    path = Path(path)
    try:
        str(path).encode("utf-8")
        absolute = Path(os.path.abspath(path.expanduser()))
        str(absolute).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise JGrantsError("INVALID_ARGUMENT", "パスは有効なUTF-8で指定してください。", exit_code=2) from exc
    except (RuntimeError, ValueError) as exc:
        raise JGrantsError("INVALID_ARGUMENT", "パスを解決できません。絶対パスを指定してください。", exit_code=2) from exc
    return absolute


def _is_link(metadata: os.stat_result) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )



def _read_local_bytes(path: Path) -> bytes:
    """Read one pinned regular file, bounding bytes even if it grows."""
    before = path.lstat()
    if _is_link(before) or not stat.S_ISREG(before.st_mode):
        raise JGrantsError("INVALID_FILE", "通常のローカルファイルを指定してください。", exit_code=4)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        # Comparing identities also detects replacement on platforms without
        # O_NOFOLLOW. Only this descriptor supplies the bytes to parsers.
        if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode) or not os.path.samestat(before, metadata):
            raise JGrantsError("INVALID_FILE", "通常のローカルファイルを指定してください。", exit_code=4)
        if metadata.st_size > _MAX_FILE_BYTES:
            raise JGrantsError("FILE_TOO_LARGE", "読み取るファイルが25 MiBの上限を超えています。", exit_code=4)
        data = stream.read(_MAX_FILE_BYTES + 1)
    if len(data) > _MAX_FILE_BYTES:
        raise JGrantsError("FILE_TOO_LARGE", "読み取るファイルが25 MiBの上限を超えています。", exit_code=4)
    return data


def read_document(path: Path) -> dict[str, Any]:
    """Read an explicitly selected local document without executing its content."""
    path = absolute_path(path)
    try:
        try:
            metadata = path.lstat()
        except FileNotFoundError as exc:
            raise JGrantsError("INVALID_FILE", "通常のローカルファイルを指定してください。", exit_code=4) from exc
        if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode):
            raise JGrantsError("INVALID_FILE", "通常のローカルファイルを指定してください。", exit_code=4)
        if metadata.st_size > _MAX_FILE_BYTES:
            raise JGrantsError("FILE_TOO_LARGE", "読み取るファイルが25 MiBの上限を超えています。", exit_code=4)
        suffix = path.suffix.lower()
        if suffix in _ARCHIVE_SUFFIXES:
            raise JGrantsError("UNSUPPORTED_FORMAT", "アーカイブの自動展開には対応していません。必要な文書を個別に指定してください。", exit_code=4)
        if suffix not in _TEXT_SUFFIXES | _OFFICE_SUFFIXES | {".pdf"}:
            raise JGrantsError("UNSUPPORTED_FORMAT", "このファイル形式の読み取りには対応していません。", exit_code=4)
        data = _read_local_bytes(path)
        result: dict[str, Any] = {
            "path": str(path), "name": path.name, "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "mime_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        }
        warnings: list[str] = []
        if suffix in _TEXT_SUFFIXES:
            try:
                content = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeDecodeError as exc:
                raise JGrantsError("UNSUPPORTED_ENCODING", "テキストファイルはUTF-8で指定してください。", exit_code=4) from exc
            result.update(content=content, format="text", extraction_method="utf-8")
        elif suffix == ".pdf":
            try:
                import pdfplumber
            except ImportError as exc:
                raise JGrantsError("MISSING_DEPENDENCY", "PDFの読み取りにはpdf追加依存関係（pdfplumber）が必要です。", exit_code=5) from exc
            try:
                with pdfplumber.open(io.BytesIO(data)) as document:
                    pages = [
                        {"page_number": number, "content": page.extract_text() or ""}
                        for number, page in enumerate(document.pages, start=1)
                    ]
                    # Preserve the historic plain content while also retaining
                    # physical PDF page positions, including empty pages.
                    content = "\n\n".join(page["content"] for page in pages)
            except Exception as exc:
                raise JGrantsError("DOCUMENT_READ_ERROR", "PDFを読み取れませんでした。形式や破損を確認してください。", exit_code=4) from exc
            missing = [page["page_number"] for page in pages if not page["content"].strip()]
            completeness = (
                "no_text" if not pages or len(missing) == len(pages)
                else "partial" if missing else "text_present_on_all_pages"
            )
            result.update(
                content=content, format="text", extraction_method="pdfplumber",
                pages=pages, page_count=len(pages), pages_without_text=missing,
                extraction_completeness=completeness,
            )
            warnings.append("抽出状態は各ページの文字の有無です。画像・表・読み順や内容の完全性は保証しません。")
            if not pages:
                warnings.append("PDFのページを確認できませんでした。原文を確認してください。")
            elif missing:
                warnings.append("テキストがないページがあります。白紙か画像かは未確認です。pages_without_textのページを原文で確認してください。")
        elif suffix in _OFFICE_SUFFIXES:
            try:
                from markitdown import MarkItDown
            except ImportError as exc:
                raise JGrantsError("MISSING_DEPENDENCY", "この文書の読み取りにはdocuments追加依存関係（markitdown）が必要です。", exit_code=5) from exc
            try:
                # Some converters reopen paths. Give them a private snapshot
                # instead of re-reading a file that another process can swap.
                with tempfile.TemporaryDirectory(prefix="jgrants-read-") as directory:
                    snapshot = Path(directory) / ("document" + suffix)
                    snapshot.write_bytes(data)
                    content = MarkItDown().convert(str(snapshot)).text_content
            except Exception as exc:
                raise JGrantsError("DOCUMENT_READ_ERROR", "文書を変換できませんでした。形式と追加依存関係を確認してください。", exit_code=4) from exc
            result.update(
                content=content, format="markdown", extraction_method="markitdown",
                extraction_completeness="unknown",
            )
            warnings.append("ページごとの抽出範囲は未確認です。画像・表・読み順や内容の完全性は保証しません。")
        if not result["content"].strip():
            warnings.append("テキストを抽出できませんでした。画像の文書では別途OCRが必要です。")
        if warnings:
            result["warnings"] = warnings
        return result
    except OSError as exc:
        raise JGrantsError("FILE_READ_ERROR", "ファイルを読み取れません。保存先と権限を確認してください。", exit_code=4) from exc
