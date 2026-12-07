"""Local Python document-converter contracts; attachment/API coverage lives in Rust."""
from __future__ import annotations

import hashlib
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
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_input_hash_precedes_bom_and_newline_normalization(tmp_path):
    original = b"\xef\xbb\xbfFirst\r\nSecond\rThird"
    path = tmp_path / "evidence.txt"
    path.write_bytes(original)
    result = read_document(path)
    assert result["content"] == "First\nSecond\nThird"
    assert result["sha256"] == hashlib.sha256(original).hexdigest()
    assert result["size_bytes"] == len(original)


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
    assert result["sha256"] == hashlib.sha256(b"selected PDF").hexdigest()
    assert result["page_count"] == 1
    assert result["pages"] == [{"page_number": 1, "content": "selected PDF"}]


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
    assert result["sha256"] == hashlib.sha256(b"selected Office").hexdigest()
    assert result["extraction_completeness"] == "unknown"
    assert result["warnings"]
    assert not snapshots[0].parent.exists()


@pytest.mark.parametrize("page_texts,expected,missing", [
    (["Eligibility", "Costs"], "text_present_on_all_pages", []),
    (["Cover", None], "partial", [2]),
    ([None, "Conditions"], "partial", [1]),
    ([None, ""], "no_text", [1, 2]),
    ([" \t\n", "Text"], "partial", [1]),
    ([" \t\n"], "no_text", [1]),
    ([], "no_text", []),
])
def test_pdf_page_coverage_preserves_missing_pages_and_original_content(
    tmp_path, monkeypatch, page_texts, expected, missing,
):
    path = tmp_path / "coverage.pdf"
    path.write_bytes(b"synthetic bounded PDF input")

    class Document:
        def __enter__(self):
            self.pages = [SimpleNamespace(extract_text=lambda value=value: value) for value in page_texts]
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(sys.modules, "pdfplumber", SimpleNamespace(open=lambda _stream: Document()))
    result = read_document(path)
    assert result["content"] == "\n\n".join(value or "" for value in page_texts)
    assert result["page_count"] == len(page_texts)
    assert result["pages"] == [
        {"page_number": number, "content": value or ""}
        for number, value in enumerate(page_texts, start=1)
    ]
    assert result["pages_without_text"] == missing
    assert result["extraction_completeness"] == expected
    # Even every-page text presence cannot confirm tables, images or reading order.
    assert any("完全性は保証しません" in warning for warning in result["warnings"])
    if missing:
        assert any("白紙か画像かは未確認" in warning for warning in result["warnings"])


def two_page_pdf() -> bytes:
    """A real PDF fixture: text on page one, only a raster image on page two."""
    text = b"BT /F1 12 Tf 20 100 Td (Synthetic grant rules) Tj ET"
    image = b"\x00\x00\x00"
    paint = b"q 40 0 0 40 20 20 cm /Im1 Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /XObject << /Im1 7 0 R >> >> /Contents 8 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(text)).encode() + b" >>\nstream\n" + text + b"\nendstream",
        b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
        b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length 3 >>\nstream\n" + image + b"\nendstream",
        b"<< /Length " + str(len(paint)).encode() + b" >>\nstream\n" + paint + b"\nendstream",
    ]
    body = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(body)
    body.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        body.extend(f"{offset:010d} 00000 n \n".encode())
    body.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(body)


def test_real_pdf_parser_identifies_image_only_page_without_ocr(tmp_path):
    pdfplumber = pytest.importorskip("pdfplumber")
    path = tmp_path / "real-mixed.pdf"
    payload = two_page_pdf()
    path.write_bytes(payload)
    with pdfplumber.open(path) as document:
        assert len(document.pages[1].images) == 1
    result = read_document(path)
    assert result["page_count"] == 2
    assert result["pages"][0] == {"page_number": 1, "content": "Synthetic grant rules"}
    assert result["pages"][1] == {"page_number": 2, "content": ""}
    assert result["content"] == "Synthetic grant rules\n\n"
    assert result["pages_without_text"] == [2]
    assert result["extraction_completeness"] == "partial"
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()


@pytest.mark.skipif(os.name != "posix", reason="Unix filenames may contain non-UTF8 bytes")
def test_non_utf8_paths_are_structured_errors_without_creating_output(tmp_path):
    path = tmp_path / os.fsdecode(b"invalid-\xff.txt")
    path.write_bytes(b"selected")
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "INVALID_ARGUMENT"
    assert error.value.exit_code == 2
