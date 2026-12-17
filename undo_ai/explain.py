"""Turn two versions of a file into a human-readable explanation.

* text files            -> unified diff
* .xlsx / .xlsm         -> cell-by-cell changes ("Budget!B3: 100 -> 120")
* .docx                 -> paragraph diff of the document text
* .pptx                 -> per-slide text diff
* .ipynb                -> diff of cell sources (outputs and metadata ignored)
* other binaries        -> size / hash change

Office files are parsed with the standard library only, defensively: any
XML with a DTD is rejected (no entity expansion / XML bombs), and the total
amount of XML read from one archive is capped (zip bombs). Anything
unexpected falls back to a plain "binary file changed" summary; explaining a
file can never crash the tool.
"""
from __future__ import annotations

import difflib
import io
import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple
from xml.etree import ElementTree as ET

MAX_MEMBER_BYTES = 16 * 1024 * 1024      # one XML part
MAX_ARCHIVE_BYTES = 48 * 1024 * 1024     # all XML parts read from one file
MAX_CELL_LINES = 500
CONTEXT = 3


@dataclass
class Explanation:
    kind: str                       # text | xlsx | docx | pptx | ipynb | binary
    summary: str                    # one line, e.g. "+12 -3 lines" / "4 cells changed"
    lines: List[str] = field(default_factory=list)   # unified diff lines or change lines
    added: int = 0
    removed: int = 0
    note: str = ""


# ----------------------------------------------------------------- helpers
def _ext(path: str) -> str:
    return posixpath.splitext(path.lower())[1]


_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")


def is_binary(data: bytes) -> bool:
    head = data[:8192]
    if head.startswith(_BOMS):
        return False
    if b"\x00" in head:
        return True
    try:
        data[:65536].decode("utf-8")
        return False
    except UnicodeDecodeError as exc:
        if exc.start >= len(data[:65536]) - 4:      # multibyte char cut at the boundary
            return False
    # legacy 8-bit text (cp1254, latin-1...): few control characters
    ctrl = sum(1 for b in head if b < 9 or 13 < b < 32)
    return ctrl > len(head) // 100


# OZ-005
def decode_text(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    import locale
    enc = locale.getpreferredencoding(False) or "latin-1"
    try:
        return data.decode(enc)
    except (UnicodeDecodeError, LookupError):
        return data.decode("latin-1")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _Budget:
    def __init__(self):
        self.left = MAX_ARCHIVE_BYTES


# OZ-005 OZ-009
def _zip_read(zf: zipfile.ZipFile, name: str, budget: "_Budget") -> Optional[bytes]:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    limit = min(MAX_MEMBER_BYTES, budget.left)
    if info.file_size > limit:
        raise ValueError("member %s too large to explain" % name)
    with zf.open(info) as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ValueError("member %s too large to explain" % name)
    budget.left -= len(data)
    return data


class _NoDTD(ET.TreeBuilder):
    def doctype(self, *args):          # called by expat for <!DOCTYPE ...>
        raise ValueError("DTDs are not allowed in Office XML")


# OZ-005 OZ-009
def _xml(data: Optional[bytes]):
    if data is None:
        return None
    parser = ET.XMLParser(target=_NoDTD())
    parser.feed(data)
    return parser.close()


def _unified(a: List[str], b: List[str], a_name: str, b_name: str) -> Tuple[List[str], int, int]:
    lines = list(difflib.unified_diff(a, b, a_name, b_name, n=CONTEXT, lineterm=""))
    add = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    rem = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    return lines, add, rem


# ------------------------------------------------------------------- xlsx
_CELL_RE = re.compile(r"([A-Z]+)(\d+)")


def _col_name(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _col_num(s: str) -> int:
    n = 0
    for ch in s:
        n = n * 26 + ord(ch) - 64
    return n


def _text_of(el) -> str:
    return "".join(t.text or "" for t in el.iter() if _local(t.tag) == "t")


# OZ-005
def read_xlsx(data: bytes) -> Dict[str, Dict[str, str]]:
    """Return {sheet_name: {cell_ref: display_value}}."""
    b = _Budget()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        shared: List[str] = []
        sst = _xml(_zip_read(zf, "xl/sharedStrings.xml", b))
        if sst is not None:
            shared = [_text_of(si) for si in sst if _local(si.tag) == "si"]
        wb = _xml(_zip_read(zf, "xl/workbook.xml", b))
        rels = _xml(_zip_read(zf, "xl/_rels/workbook.xml.rels", b))
        targets = {}
        if rels is not None:
            for r in rels:
                targets[r.get("Id")] = r.get("Target", "")
        sheets: List[Tuple[str, str]] = []
        if wb is not None:
            for el in wb.iter():
                if _local(el.tag) == "sheet":
                    rid = next((v for k, v in el.attrib.items() if _local(k) == "id"), None)
                    tgt = targets.get(rid, "")
                    if not tgt:
                        continue
                    path = tgt.lstrip("/") if tgt.startswith("/") else posixpath.normpath(posixpath.join("xl", tgt))
                    sheets.append((el.get("name", "Sheet"), path))
        out: Dict[str, Dict[str, str]] = {}
        for name, path in sheets:
            root = _xml(_zip_read(zf, path, b))
            cells: Dict[str, str] = {}
            if root is not None:
                row_no = 0
                for row in root.iter():
                    if _local(row.tag) != "row":
                        continue
                    row_no = int(row.get("r") or row_no + 1)
                    col_no = 0
                    for c in row:
                        if _local(c.tag) != "c":
                            continue
                        ref = c.get("r")
                        if ref:
                            m = _CELL_RE.fullmatch(ref)
                            if m:
                                col_no = _col_num(m.group(1))
                        else:
                            col_no += 1
                            ref = "%s%d" % (_col_name(col_no), row_no)
                        t = c.get("t", "n")
                        v = f = None
                        inline = None
                        for ch in c:
                            tag = _local(ch.tag)
                            if tag == "v":
                                v = ch.text or ""
                            elif tag == "f":
                                f = ch.text
                            elif tag == "is":
                                inline = _text_of(ch)
                        if t == "s" and v is not None:
                            try:
                                v = shared[int(v)]
                            except (ValueError, IndexError):
                                pass
                        elif t == "inlineStr":
                            v = inline if inline is not None else v
                        elif t == "b" and v is not None:
                            v = "TRUE" if v.strip() == "1" else "FALSE"
                        shown = ""
                        if f:
                            shown = "=" + f + ((" (" + v + ")") if v not in (None, "") else "")
                        elif v not in (None, ""):
                            shown = v
                        if shown:
                            cells[ref] = shown
            out[name] = cells
        return out


def _cell_sort_key(ref: str):
    m = _CELL_RE.fullmatch(ref)
    return (int(m.group(2)), _col_num(m.group(1))) if m else (0, 0)


def explain_xlsx(old: Optional[bytes], new: Optional[bytes]) -> Explanation:
    a = read_xlsx(old) if old else {}
    b = read_xlsx(new) if new else {}
    lines: List[str] = []
    changed = 0
    for sheet in [s for s in a if s not in b]:
        lines.append("- sheet removed: %s (%d cells)" % (sheet, len(a[sheet])))
    for sheet in [s for s in b if s not in a]:
        lines.append("+ sheet added: %s (%d cells)" % (sheet, len(b[sheet])))
    for sheet in [s for s in a if s in b]:
        ca, cb = a[sheet], b[sheet]
        for ref in sorted(set(ca) | set(cb), key=_cell_sort_key):
            va, vb = ca.get(ref), cb.get(ref)
            if va == vb:
                continue
            changed += 1
            if len(lines) < MAX_CELL_LINES:
                lines.append("~ %s!%s: %s -> %s" % (sheet, ref, _short(va), _short(vb)))
    if changed > MAX_CELL_LINES:
        lines.append("... and %d more cell changes" % (changed - MAX_CELL_LINES))
    sheets_delta = len(set(a) ^ set(b))
    parts = []
    if changed:
        parts.append("%d cell%s changed" % (changed, "" if changed == 1 else "s"))
    if sheets_delta:
        parts.append("%d sheet%s added/removed" % (sheets_delta, "" if sheets_delta == 1 else "s"))
    return Explanation("xlsx", ", ".join(parts) or "formatting/metadata only", lines, changed, 0)


def _short(v: Optional[str], n: int = 60) -> str:
    if v is None:
        return "(empty)"
    v = v.replace("\n", "\\n")
    return repr(v[:n] + ("..." if len(v) > n else "")) if not _looks_number(v) else v


def _looks_number(v: str) -> bool:
    try:
        float(v)
        return True
    except ValueError:
        return False


# ------------------------------------------------------------- docx / pptx
def _paragraphs(root) -> List[str]:
    out = []
    for p in root.iter():
        if _local(p.tag) != "p":
            continue
        buf = []
        for el in p.iter():
            tag = _local(el.tag)
            if tag == "t":
                buf.append(el.text or "")
            elif tag == "tab":
                buf.append("\t")
            elif tag in ("br", "cr"):
                buf.append("\n")
        text = "".join(buf)
        if text.strip():
            out.append(text)
    return out


def _part_num(name: str) -> int:
    m = re.search(r"(\d+)\.xml$", name)
    return int(m.group(1)) if m else 0


# OZ-005
def read_docx(data: bytes) -> List[str]:
    b = _Budget()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        out: List[str] = []
        root = _xml(_zip_read(zf, "word/document.xml", b))
        if root is not None:
            out.extend(_paragraphs(root))
        extras = [("Header", r"word/header\d*\.xml"), ("Footer", r"word/footer\d*\.xml"),
                  ("Footnotes", r"word/footnotes\.xml"), ("Endnotes", r"word/endnotes\.xml"),
                  ("Comments", r"word/comments\.xml")]
        for title, pat in extras:
            for n in sorted((n for n in names if re.fullmatch(pat, n)), key=_part_num):
                paras = _paragraphs(_xml(_zip_read(zf, n, b)))
                if paras:
                    out.append("## %s%s" % (title, (" " + str(_part_num(n))) if _part_num(n) else ""))
                    out.extend(paras)
        return out


def _rels(zf, path: str, b: _Budget) -> Dict[str, Tuple[str, str]]:
    """{rId: (type_suffix, absolute_target)} for a part."""
    d, f = posixpath.split(path)
    root = _xml(_zip_read(zf, posixpath.join(d, "_rels", f + ".rels"), b))
    out = {}
    if root is not None:
        for r in root:
            tgt = r.get("Target", "")
            full = tgt.lstrip("/") if tgt.startswith("/") else posixpath.normpath(posixpath.join(d, tgt))
            out[r.get("Id")] = (r.get("Type", "").rsplit("/", 1)[-1], full)
    return out


# OZ-005
def read_pptx(data: bytes) -> List[str]:
    b = _Budget()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        slides: List[str] = []
        pres = _xml(_zip_read(zf, "ppt/presentation.xml", b))
        if pres is not None:
            rels = _rels(zf, "ppt/presentation.xml", b)
            for el in pres.iter():
                if _local(el.tag) == "sldId":
                    rid = next((v for k, v in el.attrib.items() if _local(k) == "id" and k != "id"), None)
                    if rid in rels:
                        slides.append(rels[rid][1])
        if not slides:
            slides = sorted((n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                            key=_part_num)
        out = []
        for i, n in enumerate(slides, 1):
            out.append("## Slide %d" % i)
            root = _xml(_zip_read(zf, n, b))
            if root is not None:
                out.extend(_paragraphs(root))
            for typ, target in _rels(zf, n, b).values():
                if typ == "notesSlide":
                    notes = _xml(_zip_read(zf, target, b))
                    if notes is not None:
                        out.extend("[notes] " + p for p in _paragraphs(notes))
        return out


# OZ-005
def read_ipynb(data: bytes) -> List[str]:
    nb = json.loads(decode_text(data))
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list):
        raise ValueError("not a notebook")
    out = []
    for i, cell in enumerate(cells, 1):
        if not isinstance(cell, dict):
            continue
        src = cell.get("source", "")
        if isinstance(src, list):
            src = "".join(x for x in src if isinstance(x, str))
        elif not isinstance(src, str):
            src = ""
        out.append("# [%s cell %d]" % (cell.get("cell_type", "?"), i))
        out.extend(src.splitlines())
    return out


# --------------------------------------------------------------------- main
STRUCTURED = {
    ".xlsx": "xlsx", ".xlsm": "xlsx",
    ".docx": "docx", ".docm": "docx",
    ".pptx": "pptx", ".pptm": "pptx",
    ".ipynb": "ipynb",
}


# OZ-011
FormatFn = Callable[[str, Optional[bytes], Optional[bytes]], Explanation]
_FORMATS: Dict[str, Tuple[str, FormatFn]] = {}
_formats_loaded = False


# OZ-011
def register_format(exts: Iterable[str], kind: str, fn: FormatFn) -> None:
    """Register ``fn(path, old, new) -> Explanation`` for file extensions (e.g. ``".csv"``).

    Registered formats are tried before the built-in ones; if ``fn`` raises,
    the generic summary is used. A later registration for the same extension wins.
    """
    if isinstance(exts, str):
        exts = [exts]
    for e in exts:
        e = str(e).lower()
        if e and not e.startswith("."):
            e = "." + e
        if e:
            _FORMATS[e] = (kind, fn)


# OZ-011
def _load_formats() -> None:
    global _formats_loaded
    if _formats_loaded:
        return
    _formats_loaded = True
    try:
        import importlib
        importlib.import_module(__package__ + ".formats")      # importing registers the formats
    except Exception:      # noqa: BLE001 - a broken plugin package must not break explain
        pass


# OZ-005 OZ-011
def explain(path: str, old: Optional[bytes], new: Optional[bytes]) -> Explanation:
    _load_formats()
    reg = _FORMATS.get(_ext(path))
    if reg is not None:
        try:
            res = reg[1](path, old, new)
            if isinstance(res, Explanation):
                return res
        except Exception:      # noqa: BLE001 - plugin failure: fall back to the generic summary
            pass
    return _explain_builtin(path, old, new)


def _explain_builtin(path: str, old: Optional[bytes], new: Optional[bytes]) -> Explanation:
    kind = STRUCTURED.get(_ext(path))
    if kind:
        try:
            if kind == "xlsx":
                return explain_xlsx(old, new)
            reader = {"docx": read_docx, "pptx": read_pptx, "ipynb": read_ipynb}[kind]
            a = reader(old) if old else []
            b = reader(new) if new else []
            lines, add, rem = _unified(a, b, "a/" + path, "b/" + path)
            unit = "paragraph" if kind != "ipynb" else "line"
            summ = "+%d -%d %ss" % (add, rem, unit) if lines else "formatting/metadata only"
            return Explanation(kind, summ, lines, add, rem)
        except Exception:      # noqa: BLE001 - malformed/hostile file: fall back to generic summary
            pass
    if (old is not None and is_binary(old)) or (new is not None and is_binary(new)):
        osz = len(old) if old is not None else 0
        nsz = len(new) if new is not None else 0
        if old is None:
            s = "binary file added (%s)" % human_size(nsz)
        elif new is None:
            s = "binary file deleted (%s)" % human_size(osz)
        else:
            s = "binary file changed (%s -> %s)" % (human_size(osz), human_size(nsz))
        return Explanation("binary", s)
    a = decode_text(old).splitlines() if old else []
    b = decode_text(new).splitlines() if new else []
    if len(a) + len(b) > 400_000:
        return Explanation("text", "large text file changed (%d -> %d lines)" % (len(a), len(b)))
    lines, add, rem = _unified(a, b, "a/" + path, "b/" + path)
    note = ""
    if old and new and not lines:
        note = "only line endings / encoding changed"
    return Explanation("text", "+%d -%d lines" % (add, rem) if lines else (note or "no text change"), lines, add, rem, note)


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024
    return "%d B" % n
