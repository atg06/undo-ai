import io
import os
import sys
import zipfile

import pytest

from undo_ai.cli import main
from undo_ai.store import Repo


def pytest_configure(config):
    config.addinivalue_line("markers", "oz(id, ...): ties a test to feature id(s) in ofis/ozellikler.md (e.g. OZ-004)")


def pytest_collection_modifyitems(config, items):
    """Traceability helper: with UNDO_AI_OZ_DUMP=<file>, write 'nodeid<TAB>OZ-ids' per test."""
    dump = os.environ.get("UNDO_AI_OZ_DUMP")
    if not dump:
        return
    with open(dump, "w", encoding="utf-8") as fh:
        for it in items:
            ids = [a for m in it.iter_markers("oz") for a in m.args]
            fh.write("%s\t%s\n" % (it.nodeid, ",".join(ids)))


@pytest.fixture
def proj(tmp_path, monkeypatch):
    """An initialized project folder; cwd is set to it."""
    root = tmp_path / "proj"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("NO_COLOR", "1")
    return root


@pytest.fixture
def repo(proj):
    r = Repo(str(proj))
    r.init()
    return r


def write(root, rel, data):
    p = os.path.join(str(root), *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    kw = {} if isinstance(data, bytes) else {"encoding": "utf-8", "newline": ""}
    with open(p, mode, **kw) as fh:
        fh.write(data)
    return p


def read(root, rel):
    with open(os.path.join(str(root), *rel.split("/")), "rb") as fh:
        return fh.read()


def run_cli(capsys, *args):
    code = main(list(args))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def tree(root):
    """{relpath: bytes} of everything except the store."""
    out = {}
    for dp, dn, fn in os.walk(str(root)):
        dn[:] = [d for d in dn if d != ".undo-ai"]
        for n in fn:
            p = os.path.join(dp, n)
            rel = os.path.relpath(p, str(root)).replace(os.sep, "/")
            with open(p, "rb") as fh:
                out[rel] = fh.read()
    return out


def make_xlsx(sheets):
    """Minimal hand-written xlsx: {name: {ref: value}} (strings via sharedStrings, numbers inline)."""
    shared = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        wb = ['<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
              'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
        rels = ['<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
        for i, (name, cells) in enumerate(sheets.items(), 1):
            wb.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (name, i, i))
            rels.append('<Relationship Id="rId%d" Type="x" Target="worksheets/sheet%d.xml"/>' % (i, i))
            rows = {}
            for ref, val in cells.items():
                rown = int("".join(ch for ch in ref if ch.isdigit()))
                rows.setdefault(rown, []).append((ref, val))
            xml = ['<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
            for rn in sorted(rows):
                xml.append('<row r="%d">' % rn)
                for ref, val in rows[rn]:
                    if isinstance(val, str) and val.startswith("="):
                        xml.append('<c r="%s"><f>%s</f></c>' % (ref, val[1:]))
                    elif isinstance(val, str):
                        shared.append(val)
                        xml.append('<c r="%s" t="s"><v>%d</v></c>' % (ref, len(shared) - 1))
                    else:
                        xml.append('<c r="%s"><v>%s</v></c>' % (ref, val))
                xml.append("</row>")
            xml.append("</sheetData></worksheet>")
            z.writestr("xl/worksheets/sheet%d.xml" % i, "".join(xml))
        wb.append("</sheets></workbook>")
        rels.append("</Relationships>")
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        z.writestr("xl/sharedStrings.xml", '<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/'
                   'spreadsheetml/2006/main">' + "".join("<si><t>%s</t></si>" % s for s in shared) + "</sst>")
    return buf.getvalue()


requires_symlinks = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin on Windows")
