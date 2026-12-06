"""Attachment contracts use synthetic bytes and never contact Jグランツ."""

from __future__ import annotations

import base64
import hashlib
import os
import stat
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from jgrants_mcp_server import files
from jgrants_mcp_server.client import JGrantsError
from jgrants_mcp_server.files import (
    attachment_metadata,
    iter_attachments,
    read_document,
    save_attachments,
    strip_attachment_data,
)


def attachment(name: str = "公募要領.pdf", data: bytes = b"sample") -> dict:
    return {"name": name, "data": base64.b64encode(data).decode("ascii")}


def test_normalizes_object_array_and_null_without_changing_source():
    detail = {
        "application_guidelines": attachment(),
        "outline_of_grant": [attachment("one.txt"), attachment("two.txt")],
        "application_form": None,
    }
    items = iter_attachments(detail)
    assert [(item["kind"], item["index"]) for item in items] == [
        ("application_guidelines", 1), ("outline_of_grant", 1), ("outline_of_grant", 2)
    ]
    assert isinstance(detail["application_guidelines"], dict)
    assert iter_attachments({}) == []


@pytest.mark.parametrize("value", ["encoded", 1, ["encoded"], [None]])
def test_invalid_attachment_shapes_are_not_treated_as_zero(value):
    with pytest.raises(JGrantsError) as error:
        iter_attachments({"application_guidelines": value})
    assert error.value.code == "INVALID_ATTACHMENT"


def test_strip_preserves_v2_workflow_and_original_and_removes_aliases():
    detail = {
        "id": "test",
        "workflow": [{"id": "round-1", "acceptance_end_datetime": "2030-01-01T00:00Z"}],
        "application_guidelines": attachment(),
        "application_form": [{"file_name": "form.txt", "file_data": "c2VjcmV0", "nested": {"base64": "c2VjcmV0"}}],
    }
    cleaned = strip_attachment_data(detail)
    assert cleaned["workflow"] == detail["workflow"]
    assert cleaned["application_guidelines"] == {"name": "公募要領.pdf"}
    assert cleaned["application_form"] == [{"file_name": "form.txt", "nested": {}}]
    assert "data" in detail["application_guidelines"]
    assert "file_data" in detail["application_form"][0]
    assert attachment_metadata(detail) == [
        {"kind": "application_guidelines", "index": 1, "name": "公募要領.pdf", "available": True},
        {"kind": "application_form", "index": 1, "name": "form.txt", "available": True},
    ]


def test_save_japanese_names_binary_and_checksum(tmp_path):
    data = b"\x00\xff\x11\x99"
    result = save_attachments({"application_guidelines": attachment(data=data)}, tmp_path / "new" / "files")
    assert len(result) == 1
    saved = result[0]
    assert saved["name"] == "公募要領.pdf"
    assert Path(saved["path"]).read_bytes() == data
    assert saved["size_bytes"] == len(data)
    assert saved["sha256"] == hashlib.sha256(data).hexdigest()
    assert "data" not in saved
    assert not list((tmp_path / "new" / "files").glob(".jgrants-*.tmp"))


def test_no_attachments_does_not_create_output(tmp_path):
    target = tmp_path / "not-created"
    assert save_attachments({}, target) == []
    assert not target.exists()


@pytest.mark.parametrize("name", ["../../outside.pdf", "..\\..\\outside.pdf", "/tmp/outside.pdf", "C:\\outside.pdf", "NUL", "CON.txt", ".", "\x00\nfile.pdf"])
def test_untrusted_names_stay_inside_output_and_are_portable(tmp_path, name):
    directory = tmp_path / "downloads"
    result = save_attachments({"application_guidelines": attachment(name=name)}, directory)
    path = Path(result[0]["path"])
    assert path.parent == directory
    assert path.is_file()
    assert not any(char in path.name for char in '<>:"/\\|?*\x00\n')
    assert path.name not in {".", "..", "NUL", "CON.txt"}


def test_long_and_duplicate_names_remain_distinct(tmp_path):
    name = "長" * 150 + ".pdf"
    detail = {"application_guidelines": [attachment(name), attachment(name), attachment("SAME.txt"), attachment("same.txt")]}
    saved = save_attachments(detail, tmp_path)
    assert len({item["name"].casefold() for item in saved}) == 4
    assert all(len(item["name"].encode("utf-8")) < 255 for item in saved)
    assert saved[1]["name"].endswith("_2.pdf")
    assert saved[3]["name"] == "same_2.txt"


def test_existing_file_requires_explicit_overwrite(tmp_path):
    path = tmp_path / "doc.txt"
    path.write_text("original")
    detail = {"application_guidelines": attachment("doc.txt", b"new")}
    with pytest.raises(JGrantsError) as error:
        save_attachments(detail, tmp_path)
    assert error.value.code == "FILE_EXISTS"
    assert path.read_text() == "original"
    save_attachments(detail, tmp_path, overwrite=True)
    assert path.read_text() == "new"


def test_racing_destination_does_not_get_overwritten(tmp_path, monkeypatch):
    original_link = os.link

    def create_target_then_link(*args, **kwargs):
        (tmp_path / "doc.txt").write_text("created after preflight")
        return original_link(*args, **kwargs)

    monkeypatch.setattr(os, "link", create_target_then_link)
    with pytest.raises(JGrantsError) as error:
        save_attachments({"application_guidelines": attachment("doc.txt")}, tmp_path)
    assert error.value.code == "FILE_EXISTS"
    assert (tmp_path / "doc.txt").read_text() == "created after preflight"
    assert not list(tmp_path.glob(".jgrants-*.tmp"))


def test_explicit_overwrite_does_not_modify_a_hardlink_target(tmp_path):
    original = tmp_path / "original.txt"
    original.write_text("keep")
    directory = tmp_path / "downloads"
    directory.mkdir()
    os.link(original, directory / "doc.txt")
    save_attachments({"application_guidelines": attachment("doc.txt", b"new")}, directory, overwrite=True)
    assert original.read_text() == "keep"
    assert (directory / "doc.txt").read_text() == "new"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
@pytest.mark.parametrize("overwrite", [False, True])
def test_existing_symlink_is_rejected_even_when_overwriting(tmp_path, overwrite):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    directory = tmp_path / "downloads"
    directory.mkdir()
    (directory / "doc.txt").symlink_to(outside)
    with pytest.raises(JGrantsError):
        save_attachments({"application_guidelines": attachment("doc.txt")}, directory, overwrite=overwrite)
    assert outside.read_text() == "keep"
    assert (directory / "doc.txt").is_symlink()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_output_symlink_ancestor_is_rejected(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    (tmp_path / "alias").symlink_to(actual, target_is_directory=True)
    with pytest.raises(JGrantsError):
        save_attachments({"application_guidelines": attachment()}, tmp_path / "alias" / "downloads")
    assert list(actual.iterdir()) == []


@pytest.mark.parametrize("encoded", ["not-base64!", "YWJj$", "", None, 123, "あいうえ"])
def test_invalid_bytes_fail_before_any_files_are_created(tmp_path, encoded):
    detail = {"application_guidelines": [attachment("good.txt"), {"name": "bad.txt", "data": encoded}]}
    with pytest.raises(JGrantsError):
        save_attachments(detail, tmp_path / "downloads")
    assert not (tmp_path / "downloads").exists()


def test_base64_allows_ascii_line_wrapping(tmp_path):
    result = save_attachments({"application_guidelines": {"name": "wrapped.txt", "data": "Y W\nJ\rj\tZA=="}}, tmp_path)
    assert Path(result[0]["path"]).read_bytes() == b"abcd"


def test_file_size_limit_checks_actual_decoded_bytes(tmp_path):
    with pytest.raises(JGrantsError) as error:
        save_attachments({"application_guidelines": attachment(data=b"123")}, tmp_path, max_file_bytes=1)
    assert error.value.code == "ATTACHMENT_TOO_LARGE"
    assert list(tmp_path.iterdir()) == []


def test_total_limit_is_checked_before_saving(tmp_path):
    with pytest.raises(JGrantsError) as error:
        save_attachments({"application_guidelines": [attachment(data=b"12"), attachment(data=b"34")]}, tmp_path, max_total_bytes=3)
    assert error.value.code == "ATTACHMENTS_TOO_LARGE"
    assert list(tmp_path.iterdir()) == []


def test_later_existing_target_does_not_save_earlier_file(tmp_path):
    (tmp_path / "existing.txt").write_text("keep")
    with pytest.raises(JGrantsError):
        save_attachments({"application_guidelines": [attachment("new.txt"), attachment("existing.txt")]}, tmp_path)
    assert not (tmp_path / "new.txt").exists()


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


@pytest.mark.parametrize("name", [
    "COM¹.txt", "LPT².docx", "LPT³", "CONIN$", "CONOUT$.txt", "CON .txt", "AUX   .pdf",
    "a" * 219 + " b", "a" * 219 + "." + "b" * 33, "CON" + " " * 217 + "x.txt",
])
def test_final_attachment_names_are_portable_after_truncation(name):
    safe = files._safe_filename(name, "fallback.bin")
    assert not PureWindowsPath(safe).is_reserved()
    assert not safe.endswith((" ", "."))
    assert len(safe.encode("utf-8")) < 255


def test_duplicate_allocation_preserves_existing_numbered_names(tmp_path):
    names = ["same.txt", "same_2.txt", "SAME.txt", "same_2.txt", "same.txt", "same_3.txt"]
    saved = save_attachments({
        "application_guidelines": [attachment(name, str(index).encode()) for index, name in enumerate(names)]
    }, tmp_path)
    assert [item["name"] for item in saved] == [
        "same.txt", "same_2.txt", "SAME_3.txt", "same_2_2.txt", "same_4.txt", "same_3_2.txt"
    ]
    assert [Path(item["path"]).read_text() for item in saved] == list(map(str, range(6)))


def test_attachment_count_limit_is_shared_across_kinds_and_precedes_writes(tmp_path):
    detail = {"application_guidelines": [attachment("same.txt", b"x")] * 1024}
    assert len(attachment_metadata(detail)) == 1024
    detail["application_form"] = attachment("extra.txt")
    with pytest.raises(JGrantsError) as error:
        save_attachments(detail, tmp_path / "not-created")
    assert error.value.code == "TOO_MANY_ATTACHMENTS"
    assert error.value.exit_code == 4
    assert not (tmp_path / "not-created").exists()
    with pytest.raises(JGrantsError, match="1024"):
        attachment_metadata(detail)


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


def test_portable_output_rejects_reparse_point_ancestors(tmp_path, monkeypatch):
    ancestor = tmp_path / "junction"
    ancestor.mkdir()
    original_lstat = Path.lstat

    def reparse_metadata(path, *args, **kwargs):
        if path == ancestor:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "supports_dir_fd", set())
    monkeypatch.setattr(Path, "lstat", reparse_metadata)
    with pytest.raises(JGrantsError) as error:
        save_attachments({"application_guidelines": attachment()}, ancestor / "downloads")
    assert error.value.code == "UNSAFE_OUTPUT_PATH"
    assert not (ancestor / "downloads").exists()


@pytest.mark.skipif(os.name != "posix", reason="Unix filenames may contain non-UTF8 bytes")
def test_non_utf8_paths_are_structured_errors_without_creating_output(tmp_path):
    path = tmp_path / os.fsdecode(b"invalid-\xff.txt")
    path.write_bytes(b"selected")
    with pytest.raises(JGrantsError) as error:
        read_document(path)
    assert error.value.code == "INVALID_ARGUMENT"
    assert error.value.exit_code == 2
    output = tmp_path / os.fsdecode(b"invalid-\xff-output")
    with pytest.raises(JGrantsError) as error:
        save_attachments({}, output)
    assert error.value.code == "INVALID_ARGUMENT"
    assert not output.exists()
