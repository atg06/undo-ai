import io
import json
import struct
import time
import tracemalloc
import zipfile
import zlib

import pytest

from conftest import write
from undo_ai.explain import explain
from undo_ai.formats.images import read_dimensions
from undo_ai.formats.odf import MAX_CELLS, read_ods

NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
      'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
      'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"')


# ------------------------------------------------------------- fixtures
def odf(body_xml, kind, extra_head=""):
    mime = "application/vnd.oasis.opendocument." + kind
    xml = ('<?xml version="1.0" encoding="UTF-8"?><office:document-content %s>%s'
           '<office:body>%s</office:body></office:document-content>') % (NS, extra_head, body_xml)
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", mime, compress_type=zipfile.ZIP_STORED)
        z.writestr("content.xml", xml)
    return bio.getvalue()


def odt(paras):
    out = []
    for p in paras:
        if p.startswith("# "):
            out.append('<text:h text:outline-level="1">%s</text:h>' % p[2:])
        else:
            out.append("<text:p>%s</text:p>" % p)
    return odf("<office:text>%s</office:text>" % "".join(out), "text")


def ods_cell(v, formula=None, rep=None):
    a = ' table:number-columns-repeated="%d"' % rep if rep else ""
    if v is None:
        return "<table:table-cell%s/>" % a
    f = ' table:formula="%s"' % formula if formula else ""
    if isinstance(v, str):
        return ('<table:table-cell office:value-type="string"%s%s><text:p>%s</text:p></table:table-cell>'
                % (f, a, v))
    return '<table:table-cell office:value-type="float" office:value="%s"%s%s/>' % (v, f, a)


def ods(sheets):
    """sheets: {name: [row_xml_string, ...]} or {name: [[cell, ...], ...]}"""
    tabs = []
    for name, rows in sheets.items():
        rx = "".join(r if isinstance(r, str) else "<table:table-row>%s</table:table-row>"
                     % "".join(ods_cell(c) for c in r) for r in rows)
        tabs.append('<table:table table:name="%s">%s</table:table>' % (name, rx))
    return odf("<office:spreadsheet>%s</office:spreadsheet>" % "".join(tabs), "spreadsheet")


def odp(slides):
    pages = []
    for i, texts in enumerate(slides, 1):
        pages.append('<draw:page draw:name="page%d">%s</draw:page>' % (
            i, "".join("<draw:frame><draw:text-box><text:p>%s</text:p></draw:text-box></draw:frame>" % t
                       for t in texts)))
    return odf("<office:presentation>%s</office:presentation>" % "".join(pages), "presentation")


def png(w, h, extra=b""):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x00" * (w * 3) for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"") + extra)


def jpeg(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xda\x00\x02\xff\xd9"


def gif(w, h):
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\x00\x00\x00;"


def webp_vp8x(w, h):
    body = b"WEBP" + b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" \
        + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def webp_vp8(w, h):
    chunk = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", w, h)
    body = b"WEBP" + b"VP8 " + struct.pack("<I", len(chunk)) + chunk
    return b"RIFF" + struct.pack("<I", len(body)) + body


def webp_vp8l(w, h):
    bits = (w - 1) | ((h - 1) << 14)
    chunk = b"\x2f" + struct.pack("<I", bits)
    body = b"WEBP" + b"VP8L" + struct.pack("<I", len(chunk)) + chunk
    return b"RIFF" + struct.pack("<I", len(body)) + body


def bmp(w, h):
    hdr = struct.pack("<2sIHHI", b"BM", 54, 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, 0, 0, 0, 0, 0)
    return hdr


# ------------------------------------------------------------------ CSV
@pytest.mark.oz("OZ-015")
def test_csv_header_cells():
    old = b"Name,Price\napple,10\npear,5\n"
    new = b"Name,Price\napple,12\npear,5\n"
    x = explain("p.csv", old, new)
    assert x.kind == "csv" and x.summary == "1 cell changed"
    assert x.lines == ["~ Row 2, Price: 10 -> 12"]


@pytest.mark.oz("OZ-015")
def test_csv_without_header_uses_coordinates():
    x = explain("n.csv", b"1,2\n3,4\n", b"1,2\n3,9\n")
    assert x.lines == ["~ R2C2: 4 -> 9"]
    assert x.summary == "1 cell changed"


@pytest.mark.oz("OZ-015")
def test_csv_row_inserted_in_the_middle():
    rows = ["id,name,qty"] + ["%d,item%d,%d" % (i, i, i * 2) for i in range(1, 51)]
    new = list(rows)
    new.insert(26, "99,brandnew,1")
    new[40] = new[40].replace("item", "ITEM", 1)        # plus one real edit
    x = explain("t.csv", "\n".join(rows).encode(), "\n".join(new).encode())
    assert x.summary == "1 cell changed, 1 row added", x.summary
    assert any(l.startswith("+ Row 27:") and "brandnew" in l for l in x.lines)
    assert len(x.lines) == 2 and x.added == 1


@pytest.mark.oz("OZ-015")
def test_csv_row_removed_and_summary():
    x = explain("t.csv", b"a,b\n1,2\n3,4\n5,6\n", b"a,b\n1,2\n5,6\n")
    assert x.summary == "1 row removed" and x.removed == 1
    assert x.lines[0].startswith("- Row 3:")


@pytest.mark.oz("OZ-015")
def test_csv_tsv_and_semicolon():
    x = explain("t.tsv", b"a\tb\n1,5\tx\n", b"a\tb\n1,5\ty\n")
    assert x.kind == "tsv" and x.lines == ["~ Row 2, b: 'x' -> 'y'"]
    y = explain("t.csv", b"a;b\n1;2\n3;4\n", b"a;b\n1;2\n3;5\n")
    assert y.lines == ["~ Row 3, b: 4 -> 5"]


@pytest.mark.oz("OZ-015")
def test_csv_quoted_newlines_and_bom():
    old = "\ufeffname,note\nx,\"a\nb\"\n".encode("utf-8")
    new = "\ufeffname,note\nx,\"a\nc\"\n".encode("utf-8")
    x = explain("q.csv", old, new)
    assert x.summary == "1 cell changed"


@pytest.mark.oz("OZ-015")
def test_csv_line_cap_and_more():
    old = "\n".join("%d,%d" % (i, i) for i in range(2000)).encode()
    new = "\n".join("%d,%d" % (i, i + 1) for i in range(2000)).encode()
    x = explain("big.csv", old, new)
    assert x.summary == "2000 cells changed"
    assert len(x.lines) == 501 and x.lines[-1] == "... and 1500 more"


@pytest.mark.oz("OZ-015")
def test_csv_too_many_rows_falls_back_to_text(monkeypatch):
    import undo_ai.formats.tabular as t
    monkeypatch.setattr(t, "MAX_ROWS", 3)
    x = explain("big.csv", b"a\nb\nc\nd\ne\n", b"a\nb\nc\nd\nf\n")
    assert x.kind == "text" and x.added == 1


@pytest.mark.oz("OZ-015")
def test_csv_added_deleted_and_identical_rows_bounded():
    assert explain("a.csv", None, b"a,b\n1,2\n").summary == "csv added (2 rows)"
    assert explain("a.csv", b"a,b\n1,2\n", None).summary == "csv deleted (2 rows)"
    t0 = time.time()
    same = ("x,y\n" * 3000).encode()
    other = ("x,z\n" * 3000).encode()
    explain("same.csv", same, other)
    assert time.time() - t0 < 10


# ----------------------------------------------------------------- JSON
@pytest.mark.oz("OZ-015")
def test_json_paths():
    old = json.dumps({"dependencies": {"react": "18.2.0"}, "scripts": {}, "a": [1, 2, 3], "gone": True})
    new = json.dumps({"dependencies": {"react": "19.0.0"}, "scripts": {"test": "pytest"}, "a": [1, 2, 3]})
    x = explain("package.json", old.encode(), new.encode())
    assert x.kind == "json"
    assert '~ $.dependencies.react: "18.2.0" -> "19.0.0"' in x.lines
    assert '+ $.scripts.test: "pytest"' in x.lines
    assert "- $.gone: true" in x.lines
    assert x.summary == "1 value changed, 1 added, 1 removed"


@pytest.mark.oz("OZ-015")
def test_json_array_growth_and_shrink():
    x = explain("a.json", b'{"a":[1,2]}', b'{"a":[1,2,3,4]}')
    assert x.lines == ["+ $.a[2]: 3", "+ $.a[3]: 4"] and x.summary == "2 added"
    y = explain("a.json", b'{"a":[1,2,3]}', b'{"a":[1,9]}')
    assert y.lines == ["~ $.a[1]: 2 -> 9", "- $.a[2]"]


@pytest.mark.oz("OZ-015")
def test_json_type_change_and_bool_vs_int():
    x = explain("a.json", b'{"a":1,"b":true,"c":{"x":1}}', b'{"a":"1","b":1,"c":[1]}')
    assert '~ $.a: 1 -> "1"' in x.lines and "~ $.b: true -> 1" in x.lines
    assert "~ $.c: {\"x\": 1} -> [1]" in x.lines


@pytest.mark.oz("OZ-015")
def test_json_formatting_only_and_odd_keys():
    x = explain("a.json", b'{"a":1,"b":2}', b'{\n "b": 2,\n "a": 1\n}')
    assert x.summary == "no structural change" and x.lines == []
    y = explain("a.json", b'{"a b":1}', b'{"a b":2}')
    assert y.lines == ['~ $["a b"]: 1 -> 2']


@pytest.mark.oz("OZ-015")
def test_json_invalid_falls_back_to_text():
    x = explain("a.json", b'{"a": 1}\n', b'{"a": 1,}\n')
    assert x.kind == "text" and x.added == 1


@pytest.mark.oz("OZ-015")
def test_json_deep_nesting_is_safe():
    deep = b"[" * 5000 + b"]" * 5000
    x = explain("d.json", deep, deep.replace(b"[]", b"[1]"))
    assert x.summary            # text fallback or bounded structural diff; no crash
    n = 100
    a = "[" * n + "1" + "]" * n
    b = "[" * n + "2" + "]" * n
    y = explain("d.json", a.encode(), b.encode())
    assert y.kind == "json" and "changed" in y.summary


@pytest.mark.oz("OZ-015")
def test_json_change_cap():
    a = json.dumps(list(range(3000))).encode()
    b = json.dumps([i + 1 for i in range(3000)]).encode()
    x = explain("a.json", a, b)
    assert x.summary == "3000 values changed" and x.lines[-1] == "... and 2500 more"


# ------------------------------------------------------------------ ODF
@pytest.mark.oz("OZ-015")
def test_odt_paragraphs():
    x = explain("d.odt", odt(["# Title", "hello", "tail"]), odt(["# Title", "hello world", "tail", "new"]))
    assert x.kind == "odt" and x.summary == "+2 -1 paragraphs"
    assert "-hello" in x.lines and "+hello world" in x.lines and "+new" in x.lines


@pytest.mark.oz("OZ-015")
def test_odt_spans_and_spaces():
    body = '<text:p>a<text:span>b</text:span><text:s text:c="3"/>c<text:tab/>d</text:p>'
    data = odf("<office:text>%s</office:text>" % body, "text")
    x = explain("d.odt", None, data)
    assert "+ab   c\td" in x.lines


@pytest.mark.oz("OZ-015")
def test_ods_cells_and_formula():
    old = ods({"Sheet1": [["a", 1], [None, 2]]})
    new = ods({"Sheet1": [["a", 5], [None, 2]]})
    x = explain("s.ods", old, new)
    assert x.kind == "ods" and x.summary == "1 cell changed"
    assert x.lines == ["~ Sheet1!B1: 1 -> 5"]
    fx = ods({"S": ['<table:table-row>%s</table:table-row>' % ods_cell(3, formula="of:=SUM([.A1:.A2])")]})
    cells = read_ods(fx)
    assert cells["S"]["A1"] == "=SUM([.A1:.A2]) (3)"


@pytest.mark.oz("OZ-015")
def test_ods_repeats_expand_and_empty_skipped():
    row = ('<table:table-row table:number-rows-repeated="3">%s%s</table:table-row>'
           % (ods_cell("x", rep=2), ods_cell(None, rep=1000000)))
    gap = '<table:table-row table:number-rows-repeated="1048000"><table:table-cell table:number-columns-repeated="16000"/></table:table-row>'
    after = "<table:table-row>%s</table:table-row>" % ods_cell("end")
    sheets = read_ods(ods({"S": [row, gap, after]}))
    c = sheets["S"]
    assert set(c) == {"A1", "B1", "A2", "B2", "A3", "B3", "A1048004"}
    assert c["A1048004"] == "end"
    assert c["A1"] == "x" and c["B3"] == "x" and "C1" not in c


@pytest.mark.oz("OZ-015")
def test_ods_huge_repeat_is_bounded():
    huge = ('<table:table-row table:number-rows-repeated="999999999">'
            '<table:table-cell office:value-type="float" office:value="1" '
            'table:number-columns-repeated="999999999"/></table:table-row>')
    t0 = time.time()
    data = ods({"S": [huge]})
    try:
        cells = read_ods(data)["S"]
        assert len(cells) <= 1_000_001
    except ValueError:
        pass
    x = explain("h.ods", data, ods({"S": [huge, "<table:table-row>%s</table:table-row>" % ods_cell("z")]}))
    assert x.summary
    assert time.time() - t0 < 30


@pytest.mark.oz("OZ-015")
def test_ods_repeat_bomb_is_fast_small_and_truncated():
    row = ('<table:table-row table:number-rows-repeated="1000">%s</table:table-row>'
           % ods_cell(1, rep=1000))
    data = ods({"S": [row]})
    assert len(data) < 1000
    tracemalloc.start()
    t0 = time.time()
    try:
        sheets = read_ods(data)
        x = explain("b.ods", None, data)
        elapsed = time.time() - t0
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert elapsed < 3.0                       # was ~5 s; real cost is now well under 0.5 s
    assert peak < 100 * 1024 * 1024            # was ~464 MB
    assert len(sheets["S"]) <= MAX_CELLS and sheets["S"].truncated
    assert any("truncated" in ln for ln in x.lines)


@pytest.mark.oz("OZ-015")
def test_ods_below_limit_not_truncated():
    row = '<table:table-row table:number-rows-repeated="10">%s</table:table-row>' % ods_cell(1, rep=10)
    sheet = read_ods(ods({"S": [row]}))["S"]
    assert len(sheet) == 100 and not sheet.truncated


@pytest.mark.oz("OZ-015")
def test_ods_sheet_added():
    x = explain("s.ods", ods({"A": [[1]]}), ods({"A": [[1]], "B": [[2]]}))
    assert "+ sheet added: B (1 cells)" in x.lines and "1 sheet added/removed" in x.summary


@pytest.mark.oz("OZ-015")
def test_odp_slides():
    x = explain("p.odp", odp([["Intro"], ["Body"]]), odp([["Intro"], ["Body v2"], ["Extra"]]))
    assert x.kind == "odp" and x.summary == "+3 -1 paragraphs"
    assert "+Body v2" in x.lines and "+## Slide 3: page3" in x.lines


@pytest.mark.oz("OZ-015")
def test_odf_dtd_rejected_falls_back():
    evil = ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><office:document-content %s>'
            '<office:body><office:text><text:p>&a;</text:p></office:text></office:body>'
            '</office:document-content>' % NS)
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        z.writestr("content.xml", evil)
    x = explain("e.odt", None, bio.getvalue())
    assert x.kind == "binary"


# --------------------------------------------------------------- images
@pytest.mark.oz("OZ-015")
def test_image_headers_all_formats():
    assert read_dimensions(png(3, 2)) == ("PNG", 3, 2)
    assert read_dimensions(jpeg(40, 30)) == ("JPEG", 40, 30)
    assert read_dimensions(gif(7, 9)) == ("GIF", 7, 9)
    assert read_dimensions(webp_vp8x(100, 50)) == ("WebP", 100, 50)
    assert read_dimensions(webp_vp8(64, 32)) == ("WebP", 64, 32)
    assert read_dimensions(webp_vp8l(21, 13)) == ("WebP", 21, 13)
    assert read_dimensions(bmp(5, 6)) == ("BMP", 5, 6)
    assert read_dimensions(b"garbage") is None


@pytest.mark.oz("OZ-015")
def test_image_size_change_summary():
    x = explain("a.png", png(8, 6), png(16, 12))
    assert x.kind == "image"
    assert x.summary.startswith("image changed: 8x6 -> 16x12 (PNG, ")
    assert " B -> " in x.summary


@pytest.mark.oz("OZ-015")
def test_image_exact_summary_format():
    old = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 800, 600) + b"\x00" * (120 * 1024 - 24)
    new = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 1024, 768) + b"\x00" * (int(98.2 * 1024) - 24)
    assert explain("a.png", old, new).summary == \
        "image changed: 800x600 -> 1024x768 (PNG, 120.0 KB -> 98.2 KB)"


@pytest.mark.oz("OZ-015")
def test_image_same_size_pixels_changed():
    a, b = png(4, 4), png(4, 4, extra=b"x")
    x = explain("a.png", a, b)
    assert "pixels changed (same size)" in x.summary and "4x4" in x.summary


@pytest.mark.oz("OZ-015")
def test_image_added_deleted_and_other_formats():
    assert explain("a.gif", None, gif(2, 3)).summary.startswith("image added: 2x3 (GIF")
    assert explain("a.jpg", jpeg(9, 9), None).summary.startswith("image deleted: 9x9 (JPEG")
    x = explain("a.jpeg", jpeg(10, 10), jpeg(20, 10))
    assert "10x10 -> 20x10 (JPEG" in x.summary
    assert "(WebP" in explain("a.webp", webp_vp8x(1, 1), webp_vp8x(2, 2)).summary
    assert "(BMP" in explain("a.bmp", bmp(1, 1), bmp(2, 2)).summary


@pytest.mark.oz("OZ-015")
def test_image_unreadable_header_is_binary_summary():
    x = explain("a.png", b"\x89PNG\x00\x01", b"\x89PNG\x00\x02\x03")
    assert x.kind == "binary" and "6 B -> 7 B" in x.summary


# ------------------------------------------------------- hostile input
def _truncs(data):
    return [data[:n] for n in (0, 1, 5, 12, 20, 33, len(data) // 2, len(data) - 1) if 0 <= n < len(data)]


HOSTILE = [
    ("x.csv", b"\x00\x01\x02,\xff\xfe\n\"unterminated,1\n"),
    ("x.csv", b"a," * 100000 + b"\n"),
    ("x.csv", b'"' * 5000),
    ("x.tsv", b"\t\t\t\n\t\n"),
    ("x.json", b"{"),
    ("x.json", b'{"a": NaN, "b": Infinity}'),
    ("x.json", b'{"a": ' + b"9" * 6000 + b"}"),
    ("x.json", b"[" * 100000),
    ("x.json", b"\xff\xfe\x00"),
    ("x.odt", b"not a zip"),
    ("x.odt", b"PK\x03\x04" + b"\x00" * 30),
    ("x.ods", odf("<office:spreadsheet><table:table><table:table-row/></office:spreadsheet>", "spreadsheet")),
    ("x.odp", odf("<office:presentation><draw:page/></office:presentation>", "presentation")),
    ("x.ods", odf("", "spreadsheet")),
    ("x.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 3),
    ("x.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 8),
    ("x.jpg", b"\xff\xd8" + b"\xff\xe0\x00\x01" * 1000),
    ("x.jpg", b"\xff\xd8\xff\xc0\x00"),
    ("x.gif", b"GIF89a\x01"),
    ("x.webp", b"RIFF\x00\x00\x00\x00WEBPVP8X"),
    ("x.bmp", b"BM" + b"\x00" * 12 + b"\xff\xff\xff\xff"),
]
HOSTILE += [("x.odt", z) for z in _truncs(odt(["a", "b"]))]
HOSTILE += [("x.png", z) for z in _truncs(png(5, 5))]
HOSTILE += [("x.jpg", z) for z in _truncs(jpeg(5, 5))]
HOSTILE += [("x.json", z) for z in _truncs(b'{"a": [1, 2, {"b": null}]}')]


@pytest.mark.oz("OZ-015")
@pytest.mark.parametrize("name,data", HOSTILE)
def test_hostile_input_never_crashes(name, data):
    t0 = time.time()
    for old, new in ((None, data), (data, None), (data, data + b"x"), (b"seed\n", data)):
        x = explain(name, old, new)
        assert x.summary and isinstance(x.lines, list)
    assert time.time() - t0 < 20


# ------------------------------------------------------------------ CLI
@pytest.mark.oz("OZ-015")
def test_cli_status_shows_csv_cell_summary(proj, capsys):
    from conftest import run_cli
    write(proj, "prices.csv", "Name,Price\napple,10\npear,5\n")
    write(proj, "pkg.json", '{"v": 1}')
    assert run_cli(capsys, "init")[0] == 0
    write(proj, "prices.csv", "Name,Price\napple,12\npear,5\nplum,7\n")
    write(proj, "pkg.json", '{"v": 2}')
    code, out, _ = run_cli(capsys, "status")
    assert code == 0
    assert "1 cell changed, 1 row added" in out
    assert "1 value changed" in out
