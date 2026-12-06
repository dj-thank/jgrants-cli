"""Local Python document-converter contracts; attachment/API coverage lives in Rust."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jgrants_mcp_server import files
from jgrants_mcp_server.errors import JGrantsError
from jgrants_mcp_server.files import read_document


def test_utf8_read_works_without_optional_document_packages(tmp_path, monkeypatch):
    path = tmp_path / "説明.txt"
    path.write_text("補助金の案内", encoding="utf-8-sig")
    monkeypatch.setitem(sys.modules, "pdfplumber", None)
    monkeypatch.setitem(sys.modules, "markitdown", None)
    result = read_document(path)
    assert result["content"] == "補助金の案内"
    assert result["extraction_method"] == "utf-8"


def test_missing_pdf_dependency_has_actionable_error(tmp_path, monkeypatch):
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"%PDF-1.4")
    monkeypatch.setitem(sys.modules, "pdfplumber", None)
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "MISSING_DEPENDENCY"
    assert error.value.exit_code == 5
    assert "pdf追加依存関係" in error.value.message
    assert "documents" not in error.value.message


def test_archive_is_not_expanded_or_passed_to_converter(tmp_path, monkeypatch):
    path = tmp_path / "archive.zip"
    path.write_bytes(b"PK\x03\x04")
    monkeypatch.setitem(sys.modules, "markitdown", None)
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "UNSUPPORTED_FORMAT"


def test_non_utf8_text_reports_encoding_error(tmp_path):
    path = tmp_path / "doc.csv"
    path.write_bytes("補助金".encode("cp932"))
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "UNSUPPORTED_ENCODING"


def test_file_growth_after_descriptor_stat_is_bounded(tmp_path, monkeypatch):
    path = tmp_path / "grow.txt"
    path.write_bytes(b"x")
    original_fstat = os.fstat

    def grow_after_stat(descriptor):
        metadata = original_fstat(descriptor)
        path.write_bytes(b"x" * 33)
        return metadata

    monkeypatch.setattr(files, "_MAX_FILE_BYTES", 32)
    monkeypatch.setattr(os, "fstat", grow_after_stat)
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "FILE_TOO_LARGE"


@pytest.mark.skipif(os.name != "posix", reason="requires unprivileged Unix symlinks")
def test_symlink_replacement_before_open_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "selected.txt"
    outside = tmp_path / "outside.txt"
    path.write_text("selected")
    outside.write_text("outside")
    original_open = os.open

    def replace_then_open(candidate, *args, **kwargs):
        if Path(candidate) == path:
            path.unlink()
            path.symlink_to(outside)
        return original_open(candidate, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_then_open)
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code in {"FILE_READ_ERROR", "INVALID_FILE"}


@pytest.mark.skipif(os.name != "posix", reason="requires Unix replacement semantics")
def test_open_descriptor_keeps_selected_content_after_path_replacement(tmp_path, monkeypatch):
    path = tmp_path / "selected.txt"
    outside = tmp_path / "outside.txt"
    path.write_text("selected")
    outside.write_text("outside")
    original_fstat = os.fstat

    def replace_after_stat(descriptor):
        metadata = original_fstat(descriptor)
        path.unlink()
        path.symlink_to(outside)
        return metadata

    monkeypatch.setattr(os, "fstat", replace_after_stat)
    result = read_document(path)
    assert path.is_symlink()
    assert result["content"] == "selected"
    assert result["size_bytes"] == len(b"selected")


def test_pdf_parser_reads_bounded_snapshot_and_preserves_original_metadata(tmp_path, monkeypatch):
    path = tmp_path / "original.pdf"
    path.write_bytes(b"selected PDF")

    class Document:
        def __init__(self, stream):
            path.write_bytes(b"replacement")
            self.pages = [SimpleNamespace(extract_text=lambda: stream.read().decode())]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(sys.modules, "pdfplumber", SimpleNamespace(open=Document))
    result = read_document(path)
    assert result["content"] == "selected PDF"
    assert result["path"] == str(path)
    assert result["name"] == path.name
    assert result["size_bytes"] == len(b"selected PDF")


def test_office_parser_uses_private_snapshot_and_cleans_it_up(tmp_path, monkeypatch):
    path = tmp_path / "original.docx"
    path.write_bytes(b"selected Office")
    snapshots = []

    class Converter:
        def convert(self, name):
            snapshot = Path(name)
            snapshots.append(snapshot)
            assert snapshot != path
            assert snapshot.suffix == path.suffix
            path.write_bytes(b"replacement")
            return SimpleNamespace(text_content=snapshot.read_text())

    monkeypatch.setitem(sys.modules, "markitdown", SimpleNamespace(MarkItDown=Converter))
    result = read_document(path)
    assert result["content"] == "selected Office"
    assert result["path"] == str(path)
    assert result["name"] == path.name
    assert result["size_bytes"] == len(b"selected Office")
    assert not snapshots[0].parent.exists()


@pytest.mark.skipif(os.name != "posix", reason="Unix filenames may contain non-UTF8 bytes")
def test_non_utf8_paths_are_structured_errors_without_creating_output(tmp_path):
    path = tmp_path / os.fsdecode(b"invalid-\xff.txt")
    path.write_bytes(b"selected")
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "INVALID_ARGUMENT"
    assert error.value.exit_code == 2
