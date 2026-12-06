"""Local attachment handling; importing this module never starts a server.

Attachment bytes are supplied by the public detail API, not downloaded from an
untrusted file URL. Document parsers are optional and loaded only when used.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import io
import mimetypes
import os
import re
import stat
import tempfile
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .client import JGrantsError

ATTACHMENT_KINDS = ("application_guidelines", "outline_of_grant", "application_form")
_DATA_KEYS = frozenset({"data", "file_data", "base64", "content_base64"})
_MAX_FILE_BYTES = 25 * 1024 * 1024
_MAX_TOTAL_BYTES = 100 * 1024 * 1024
_MAX_ATTACHMENTS = 1024
_TEXT_SUFFIXES = {".txt", ".text", ".md", ".json", ".csv", ".tsv", ".log", ".yaml", ".yml"}
_OFFICE_SUFFIXES = {".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".html", ".htm", ".xml", ".rtf"}
_ARCHIVE_SUFFIXES = {".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar"}


def iter_attachments(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize object/list/null attachment fields, with one-based indices.

    The returned dictionaries intentionally contain encoded bytes. Call
    ``attachment_metadata`` or ``strip_attachment_data`` for model-facing data.
    """
    if not isinstance(detail, dict):
        raise JGrantsError("INVALID_RESPONSE", "補助金詳細がオブジェクトではありません。")
    attachments: list[dict[str, Any]] = []
    for kind in ATTACHMENT_KINDS:
        value = detail.get(kind)
        if value is None:
            continue
        items = [value] if isinstance(value, dict) else value
        if not isinstance(items, list):
            raise JGrantsError("INVALID_ATTACHMENT", f"{kind} の形式が不正です。")
        if len(attachments) + len(items) > _MAX_ATTACHMENTS:
            raise JGrantsError("TOO_MANY_ATTACHMENTS", "添付資料は1回に1024件まで扱えます。", exit_code=4)
        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                raise JGrantsError("INVALID_ATTACHMENT", f"{kind} の添付情報が不正です。")
            name = item.get("name") or item.get("file_name") or f"{kind}_{index}.bin"
            if not isinstance(name, str):
                raise JGrantsError("INVALID_ATTACHMENT", f"{kind} のファイル名が文字列ではありません。")
            data = item.get("data")
            if data is None:
                data = item.get("file_data")
            attachments.append({"kind": kind, "index": index, "name": name, "data": data})
    return attachments


def attachment_metadata(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """Describe attachments without exposing any encoded file contents."""
    return [
        {
            "kind": item["kind"],
            "index": item["index"],
            "name": item["name"],
            "available": isinstance(item["data"], str) and bool(item["data"].strip()),
        }
        for item in iter_attachments(detail)
    ]


def strip_attachment_data(detail: dict[str, Any]) -> dict[str, Any]:
    """Copy a detail record, preserving workflows and removing attachment bytes."""
    iter_attachments(detail)  # Reject malformed fields instead of hiding them.
    result = copy.deepcopy(detail)

    def strip(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items() if key not in _DATA_KEYS}
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value

    for kind in ATTACHMENT_KINDS:
        if kind in result:
            result[kind] = strip(result[kind])
    return result


def _safe_filename(name: str, fallback: str) -> str:
    # Preserve Japanese names while making them portable between Unix/Windows.
    name = unicodedata.normalize("NFC", name)
    name = "".join("_" if unicodedata.category(char).startswith("C") else char for char in name)
    name = re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .")
    if not name:
        name = fallback
    # Leave room for duplicate suffixes and avoid common 255-byte name limits.
    suffix = Path(name).suffix
    if len(suffix.encode("utf-8")) > 32:
        suffix = ""
    stem = name[:-len(suffix)] if suffix else name
    budget = 220 - len(suffix.encode("utf-8"))
    stem = stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    name = ((stem or "attachment") + suffix).rstrip(" .") or "attachment"
    # Truncation can create a device name or trailing dot/space, so validate
    # the completed name. Windows also reserves superscript 1, 2 and 3.
    base = name.split(".")[0].rstrip(" ")
    if re.fullmatch(r"(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", base):
        name = "_" + name
    return name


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


def _decode_attachment(item: dict[str, Any], max_file_bytes: int) -> bytes:
    value = item["data"]
    if not isinstance(value, str) or not value.strip():
        raise JGrantsError("MISSING_ATTACHMENT_DATA", "添付資料に保存可能なデータがありません。")
    max_encoded_length = 4 * ((max_file_bytes + 2) // 3)
    # Bound excessive whitespace as well as decoded data before allocating it.
    if len(value) > max_encoded_length * 2 + 4096:
        raise JGrantsError("ATTACHMENT_TOO_LARGE", "添付資料が保存サイズの上限を超えています。", exit_code=4)
    encoded = re.sub(r"[ \t\r\n\f\v]", "", value)
    if len(encoded) > max_encoded_length:
        raise JGrantsError("ATTACHMENT_TOO_LARGE", "添付資料が保存サイズの上限を超えています。", exit_code=4)
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise JGrantsError("INVALID_ATTACHMENT_DATA", "添付資料のBase64データが不正です。") from exc
    if not data:
        raise JGrantsError("MISSING_ATTACHMENT_DATA", "添付資料のデータが空です。")
    if len(data) > max_file_bytes:
        raise JGrantsError("ATTACHMENT_TOO_LARGE", "添付資料が保存サイズの上限を超えています。", exit_code=4)
    return data


@contextmanager
def _output_directory(path: Path) -> Iterator[tuple[Path, int | None]]:
    """Pin directories with no-follow descriptors where the OS supports it."""
    absolute = absolute_path(path)
    use_dir_fd = os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
    descriptor: int | None = None
    try:
        if use_dir_fd:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            descriptor = os.open(absolute.anchor, flags)
            for part in absolute.parts[1:]:
                try:
                    following = os.open(part, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                    following = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = following
        else:
            current = Path(absolute.anchor)
            for part in absolute.parts[1:]:
                current /= part
                try:
                    metadata = current.lstat()
                except FileNotFoundError:
                    current.mkdir(exist_ok=True)
                    metadata = current.lstat()
                if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
                    raise JGrantsError("UNSAFE_OUTPUT_PATH", "保存先がディレクトリではありません。", exit_code=4)
        yield absolute, descriptor
    except OSError as exc:
        raise JGrantsError("FILE_WRITE_ERROR", "添付資料を保存できません。保存先と権限を確認してください。", exit_code=4) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _target_status(directory: Path, descriptor: int | None, name: str) -> os.stat_result | None:
    try:
        if descriptor is not None:
            return os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        return (directory / name).lstat()
    except FileNotFoundError:
        return None


def _write_file(directory: Path, descriptor: int | None, name: str, data: bytes, overwrite: bool) -> None:
    temporary = f".jgrants-{uuid.uuid4().hex}.tmp"
    temporary_path = directory / temporary
    target = directory / name
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(temporary if descriptor is not None else temporary_path, flags, 0o600, dir_fd=descriptor)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
        if overwrite:
            if descriptor is not None:
                os.replace(temporary, name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
            else:
                os.replace(temporary_path, target)
        else:
            # Hard linking publishes the completed file atomically and refuses
            # to replace a path created after the preflight check.
            if descriptor is not None:
                os.link(temporary, name, src_dir_fd=descriptor, dst_dir_fd=descriptor, follow_symlinks=False)
            else:
                os.link(temporary_path, target)
    except FileExistsError as exc:
        raise JGrantsError("FILE_EXISTS", "同名の保存済みファイルがあります。上書きする場合は --overwrite を指定してください。", exit_code=4) from exc
    finally:
        try:
            if descriptor is not None:
                os.unlink(temporary, dir_fd=descriptor)
            else:
                temporary_path.unlink()
        except FileNotFoundError:
            pass


def save_attachments(
    detail: dict[str, Any],
    output_dir: Path,
    *,
    overwrite: bool = False,
    max_file_bytes: int = _MAX_FILE_BYTES,
    max_total_bytes: int = _MAX_TOTAL_BYTES,
) -> list[dict[str, Any]]:
    """Validate and save attachments, refusing overwrites by default.

    All data and target names are checked before writing any attachment. An OS
    error during publication can still leave earlier files in the destination;
    such an error is reported as failure, never as an empty successful result.
    """
    for limit in (max_file_bytes, max_total_bytes):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise JGrantsError("INVALID_ARGUMENT", "ファイルサイズ上限は正の整数で指定してください。", exit_code=2)
    output_dir = absolute_path(output_dir)
    plan: list[tuple[dict[str, Any], str, bytes]] = []
    used: set[str] = set()
    next_duplicate: dict[str, int] = {}
    total = 0
    for item in iter_attachments(detail):
        data = _decode_attachment(item, max_file_bytes)
        total += len(data)
        if total > max_total_bytes:
            raise JGrantsError("ATTACHMENTS_TOO_LARGE", "添付資料の合計が保存サイズの上限を超えています。", exit_code=4)
        name = _safe_filename(item["name"], f"{item['kind']}_{item['index']}.bin")
        candidate = name
        key = name.casefold()
        duplicate = next_duplicate.get(key, 2)
        path = Path(name)
        while candidate.casefold() in used:
            candidate = f"{path.stem}_{duplicate}{path.suffix}"
            duplicate += 1
        next_duplicate[key] = duplicate
        used.add(candidate.casefold())
        plan.append((item, candidate, data))
    if not plan:
        return []
    saved: list[dict[str, Any]] = []
    with _output_directory(Path(output_dir)) as (directory, descriptor):
        for _, name, _ in plan:
            existing = _target_status(directory, descriptor, name)
            if existing is None:
                continue
            if _is_link(existing) or not stat.S_ISREG(existing.st_mode):
                raise JGrantsError("UNSAFE_OUTPUT_PATH", "保存先に同名のリンクまたは通常ファイル以外の項目があります。", exit_code=4)
            if not overwrite:
                raise JGrantsError("FILE_EXISTS", "同名の保存済みファイルがあります。上書きする場合は --overwrite を指定してください。", exit_code=4)
        for item, name, data in plan:
            _write_file(directory, descriptor, name, data, overwrite)
            saved.append({
                "kind": item["kind"], "index": item["index"], "name": name,
                "original_name": item["name"], "path": str(directory / name),
                "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            })
    return saved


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
            "mime_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        }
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
                    content = "\n\n".join(page.extract_text() or "" for page in document.pages)
            except Exception as exc:
                raise JGrantsError("DOCUMENT_READ_ERROR", "PDFを読み取れませんでした。形式や破損を確認してください。", exit_code=4) from exc
            result.update(content=content, format="text", extraction_method="pdfplumber")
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
            result.update(content=content, format="markdown", extraction_method="markitdown")
        if not result["content"].strip():
            result["warnings"] = ["テキストを抽出できませんでした。画像の文書では別途OCRが必要です。"]
        return result
    except OSError as exc:
        raise JGrantsError("FILE_READ_ERROR", "ファイルを読み取れません。保存先と権限を確認してください。", exit_code=4) from exc
