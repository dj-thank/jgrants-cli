"""Exercise real optional Office libraries with small, generated documents."""
from __future__ import annotations

import hashlib
from zipfile import ZipFile

import pytest

from jgrants_mcp_server.files import read_document

TEXT = "対象経費は設備費。補助上限は100万円。"


def make_docx(path):
    # A minimal Office Open XML document; no python-docx dependency is needed.
    with ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", '''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>''')
        archive.writestr("_rels/.rels", '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>''')
        archive.writestr("word/document.xml", f'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body><w:p><w:r><w:t>{TEXT}</w:t></w:r></w:p><w:sectPr/></w:body></w:document>''')


def make_xlsx(path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.append(["公募要件", TEXT])
    book.active.append(["補助上限（円）", 1000000])
    book.save(path)
    book.close()


def make_pptx(path):
    pptx = pytest.importorskip("pptx")
    slides = pptx.Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[1])
    slide.shapes.title.text = "合成資料の公募条件"
    slide.placeholders[1].text = TEXT
    slides.save(path)


@pytest.mark.parametrize("suffix,create", [("docx", make_docx), ("xlsx", make_xlsx), ("pptx", make_pptx)])
def test_real_office_conversion_preserves_japanese_and_reports_unknown_coverage(tmp_path, suffix, create):
    pytest.importorskip("markitdown")
    path = tmp_path / f"合成募集要領.{suffix}"
    create(path)
    original = path.read_bytes()
    result = read_document(path)
    assert TEXT in result["content"]
    assert result["extraction_method"] == "markitdown"
    assert result["format"] == "markdown"
    assert result["sha256"] == hashlib.sha256(original).hexdigest()
    assert result["size_bytes"] == len(original)
    assert result["path"] == str(path)
    assert result["extraction_completeness"] == "unknown"
    assert result["warnings"]
    assert path.read_bytes() == original
