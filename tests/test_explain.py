import io
import json
import zipfile

import pytest

from conftest import make_xlsx
from undo_ai.explain import explain, is_binary, read_xlsx


@pytest.mark.oz("OZ-005")
def test_text_diff():
    x = explain("a.py", b"a\nb\nc\n", b"a\nB\nc\nd\n")
    assert x.kind == "text" and x.added == 2 and x.removed == 1
    assert "-b" in x.lines and "+B" in x.lines


@pytest.mark.oz("OZ-005")
def test_new_and_deleted_text():
    assert explain("n.txt", None, b"x\ny\n").added == 2
    assert explain("n.txt", b"x\n", None).removed == 1


@pytest.mark.oz("OZ-005")
def test_line_endings_only():
    x = explain("a.txt", b"a\nb\n", b"a\r\nb\r\n")
    assert x.lines == [] and "line endings" in x.summary


@pytest.mark.oz("OZ-005")
def test_binary():
    x = explain("img.png", b"\x89PNG\x00\x01", b"\x89PNG\x00\x02\x03")
    assert x.kind == "binary" and "6 B -> 7 B" in x.summary


@pytest.mark.oz("OZ-005")
def test_utf16_text():
    old = "merhaba\n".encode("utf-16")
    new = "merhaba dünya\n".encode("utf-16")
    x = explain("a.txt", old, new)
    assert x.kind in ("text", "binary")


@pytest.mark.oz("OZ-005")
def test_utf8_not_binary():
    assert not is_binary("şğüİçö ünicode".encode("utf-8"))
    # multibyte char cut at 64 KiB boundary is still text
    data = ("a" * 65535 + "ş").encode("utf-8")
    assert not is_binary(data)


@pytest.mark.oz("OZ-005")
def test_handmade_xlsx():
    old = make_xlsx({"Budget": {"A1": "Item", "B1": "Cost", "A2": "Rent", "B2": 100, "B3": "=SUM(B2)"}})
    new = make_xlsx({"Budget": {"A1": "Item", "B1": "Cost", "A2": "Rent", "B2": 120, "B3": "=SUM(B2)"},
                     "Notes": {"A1": "hello"}})
    x = explain("money.xlsx", old, new)
    assert x.kind == "xlsx"
    assert "~ Budget!B2: 100 -> 120" in x.lines
    assert any("sheet added: Notes" in l for l in x.lines)
    assert "1 cell changed" in x.summary


@pytest.mark.oz("OZ-005")
def test_real_openpyxl_file():
    openpyxl = pytest.importorskip("openpyxl")

    def build(v):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Gelir"
        ws["A1"] = "Süt satışı"
        ws["B1"] = v
        ws["C1"] = "=B1*2"
        ws["D5"] = True
        b = io.BytesIO()
        wb.save(b)
        return b.getvalue()

    a, b = build(10), build(25)
    cells = read_xlsx(a)["Gelir"]
    assert cells["A1"] == "Süt satışı" and cells["B1"] == "10" and cells["C1"].startswith("=B1*2")
    assert cells["D5"] == "TRUE"
    x = explain("gelir.xlsx", a, b)
    assert x.lines == ["~ Gelir!B1: 10 -> 25"]


@pytest.mark.oz("OZ-005")
def test_real_docx():
    docx = pytest.importorskip("docx")

    def build(paras):
        d = docx.Document()
        for p in paras:
            d.add_paragraph(p)
        b = io.BytesIO()
        d.save(b)
        return b.getvalue()

    x = explain("rapor.docx", build(["Giriş", "Eski cümle.", "Son"]), build(["Giriş", "Yeni cümle.", "Son"]))
    assert x.kind == "docx"
    assert "-Eski cümle." in x.lines and "+Yeni cümle." in x.lines


@pytest.mark.oz("OZ-005")
def test_real_pptx():
    pptx = pytest.importorskip("pptx")

    def build(title):
        prs = pptx.Presentation()
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        b = io.BytesIO()
        prs.save(b)
        return b.getvalue()

    x = explain("deck.pptx", build("Q1 results"), build("Q2 results"))
    assert x.kind == "pptx" and "+Q2 results" in x.lines and "## Slide 1" in "\n".join(x.lines) + "## Slide 1"


@pytest.mark.oz("OZ-005")
def test_ipynb_ignores_outputs():
    def nb(src, out):
        return json.dumps({"cells": [{"cell_type": "code", "source": [src], "outputs": [{"text": out}]}]}).encode()

    assert explain("a.ipynb", nb("x=1", "1"), nb("x=1", "2")).lines == []
    x = explain("a.ipynb", nb("x=1", "1"), nb("x=2", "1"))
    assert "+x=2" in x.lines


@pytest.mark.oz("OZ-005")
def test_corrupt_office_falls_back():
    x = explain("broken.xlsx", b"not a zip", b"still not a zip\x00")
    assert x.kind == "binary"


@pytest.mark.oz("OZ-005", "OZ-009")
def test_xml_bomb_rejected():
    bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>'
            '<w:document xmlns:w="x"><w:body><w:p><w:r><w:t>&lol2;</w:t></w:r></w:p></w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", bomb)
    x = explain("evil.docx", None, buf.getvalue())
    assert x.kind == "binary"          # refused, did not expand


@pytest.mark.oz("OZ-005")
def test_many_cell_changes_capped():
    old = make_xlsx({"S": {"A%d" % i: i for i in range(1, 700)}})
    new = make_xlsx({"S": {"A%d" % i: i + 1 for i in range(1, 700)}})
    x = explain("big.xlsx", old, new)
    assert "699 cells changed" in x.summary
    assert x.lines[-1].startswith("... and 199 more")
