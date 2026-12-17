"""OpenDocument explainer (OZ-015): .odt paragraphs, .ods cells, .odp slides.

Only content.xml is read, through the same hardened helpers as the Office
formats (zip size budget, no DTDs). Repeat counts in spreadsheets are clamped
and empty cells are skipped, so a file declaring a million repeated columns
costs nothing.
"""
from __future__ import annotations

import io
import posixpath
import zipfile
from typing import Dict, Iterator, List, Optional, Tuple

from ..explain import (Explanation, MAX_CELL_LINES, _Budget, _cell_sort_key, _col_name, _local,
                       _short, _unified, _xml, _zip_read, register_format)

MAX_COLS = 16384          # OZ-015: clamp for table:number-columns-repeated
MAX_ROWS = 1_048_576      # ... and number-rows-repeated
MAX_COPIES = 1000         # non-empty repeated cell/row is expanded at most this many times
MAX_CELLS = 50_000        # non-empty cells kept per sheet; more -> sheet is truncated (and says so)
MAX_NODES_DEPTH = 50

_ROW_WRAPPERS = {"table-row-group", "table-header-rows", "table-rows"}


class _Sheet(dict):
    """Cells of one sheet (``"A1" -> value``); ``truncated`` is set when MAX_CELLS cut the sheet short."""
    truncated = False


def _attr(el, name: str) -> Optional[str]:
    for k, v in el.attrib.items():
        if _local(k) == name:
            return v
    return None


def _count(el, name: str, cap: int) -> int:
    v = _attr(el, name)
    try:
        n = int(v) if v else 1
    except ValueError:
        n = 1
    return max(1, min(n, cap))


# OZ-015
def _collect(el, buf: List[str], depth: int) -> None:
    if el.text:
        buf.append(el.text)
    for ch in el:
        t = _local(ch.tag)
        if t == "s":
            buf.append(" " * _count(ch, "c", 1000))
        elif t == "tab":
            buf.append("\t")
        elif t == "line-break":
            buf.append("\n")
        elif depth < MAX_NODES_DEPTH:
            _collect(ch, buf, depth + 1)
        if ch.tail:
            buf.append(ch.tail)


def _ptext(el) -> str:
    buf: List[str] = []
    _collect(el, buf, 0)
    return "".join(buf)


def _walk_paras(root) -> Iterator[Tuple[object, bool]]:
    """Paragraphs/headings in document order, with a flag for 'inside presentation notes'."""
    stack = [(root, False)]
    while stack:
        el, notes = stack.pop()
        t = _local(el.tag)
        if t in ("p", "h"):
            yield el, notes
            continue
        n = notes or t == "notes"
        for ch in reversed(list(el)):
            stack.append((ch, n))


def _body(root, name: str):
    for el in root.iter():
        if _local(el.tag) == name:
            return el
    return root


def _open(data: bytes, budget: _Budget):
    zf = zipfile.ZipFile(io.BytesIO(data))
    root = _xml(_zip_read(zf, "content.xml", budget))
    if root is None:
        raise ValueError("no content.xml")
    return root


# ---------------------------------------------------------------- odt / odp
# OZ-015
def read_odt(data: bytes) -> List[str]:
    root = _open(data, _Budget())
    out: List[str] = []
    for p, _ in _walk_paras(_body(root, "text")):
        text = _ptext(p)
        if not text.strip():
            continue
        if _local(p.tag) == "h":
            text = "#" * _count(p, "outline-level", 6) + " " + text
        out.append(text)
    return out


# OZ-015
def read_odp(data: bytes) -> List[str]:
    root = _open(data, _Budget())
    out: List[str] = []
    n = 0
    for page in _body(root, "presentation").iter():
        if _local(page.tag) != "page":
            continue
        n += 1
        name = _attr(page, "name")
        out.append("## Slide %d%s" % (n, (": " + name) if name else ""))
        for p, notes in _walk_paras(page):
            text = _ptext(p)
            if text.strip():
                out.append(("[notes] " if notes else "") + text)
    return out


# --------------------------------------------------------------------- ods
def _cell_value(c) -> str:
    vt = _attr(c, "value-type")
    v: Optional[str] = None
    if vt in ("float", "percentage", "currency"):
        v = _attr(c, "value")
    elif vt == "date":
        v = _attr(c, "date-value")
    elif vt == "time":
        v = _attr(c, "time-value")
    elif vt == "boolean":
        b = _attr(c, "boolean-value")
        v = None if b is None else ("TRUE" if b.strip().lower() == "true" else "FALSE")
    elif vt == "string":
        v = _attr(c, "string-value")
    if v is None:
        paras = [_ptext(p) for p, _ in _walk_paras(c)]
        v = "\n".join(paras) if any(paras) else ""
    f = _attr(c, "formula")
    if f:
        if ":" in f[:6]:
            f = f.split(":", 1)[1]
        f = f.lstrip("=")
        return "=" + f + ((" (" + v + ")") if v else "")
    return v


def _rows(table) -> Iterator:
    stack = [iter(table)]
    while stack:
        try:
            el = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        t = _local(el.tag)
        if t == "table-row":
            yield el
        elif t in _ROW_WRAPPERS and len(stack) < MAX_NODES_DEPTH:
            stack.append(iter(el))


# OZ-015
def read_ods(data: bytes) -> Dict[str, Dict[str, str]]:
    root = _open(data, _Budget())
    out: Dict[str, Dict[str, str]] = {}
    for table in _body(root, "spreadsheet").iter():
        if _local(table.tag) != "table":
            continue
        name = _attr(table, "name") or "Sheet%d" % (len(out) + 1)
        while name in out:
            name += "#2"
        cells = _Sheet()
        row_no = 0
        for row in _rows(table):
            rrep = _count(row, "number-rows-repeated", MAX_ROWS)
            col_no = 0
            vals: List[Tuple[int, str, int]] = []      # (col, value, repeat)
            for c in row:
                t = _local(c.tag)
                if t not in ("table-cell", "covered-table-cell"):
                    continue
                crep = _count(c, "number-columns-repeated", MAX_COLS)
                v = _cell_value(c)
                if v:
                    vals.append((col_no + 1, v, crep))
                col_no = min(col_no + crep, MAX_COLS)
            if vals:
                # work is counted BEFORE expanding: rows x columns that would be written
                per_row = sum(min(crep, MAX_COPIES, MAX_COLS - col + 1) for col, _, crep in vals)
                reps = min(rrep, MAX_COPIES, max(0, MAX_ROWS - row_no))
                room = MAX_CELLS - len(cells)
                if per_row and reps * per_row > room:
                    cells.truncated = True
                    reps = room // per_row
                for k in range(reps):
                    r = row_no + k + 1
                    for col, v, crep in vals:
                        for x in range(min(crep, MAX_COPIES)):
                            if col + x > MAX_COLS:
                                break
                            cells["%s%d" % (_col_name(col + x), r)] = v
                if cells.truncated:
                    break
            row_no = min(row_no + rrep, MAX_ROWS)
        out[name] = cells
    return out


# OZ-015
def _explain_ods(old: Optional[bytes], new: Optional[bytes]) -> Explanation:
    a = read_ods(old) if old else {}
    b = read_ods(new) if new else {}
    lines: List[str] = []
    changed = 0
    for sheet in [s for s in a if s not in b]:
        lines.append("- sheet removed: %s (%d cells)" % (sheet, len(a[sheet])))
        if a[sheet].truncated:
            lines.append("! sheet %s truncated at %d cells" % (sheet, MAX_CELLS))
    for sheet in [s for s in b if s not in a]:
        lines.append("+ sheet added: %s (%d cells)" % (sheet, len(b[sheet])))
        if b[sheet].truncated:
            lines.append("! sheet %s truncated at %d cells" % (sheet, MAX_CELLS))
    for sheet in [s for s in a if s in b]:
        ca, cb = a[sheet], b[sheet]
        if getattr(ca, "truncated", False) or getattr(cb, "truncated", False):
            lines.append("! sheet %s truncated at %d cells; later cells were not compared" % (sheet, MAX_CELLS))
        for ref in sorted(set(ca) | set(cb), key=_cell_sort_key):
            va, vb = ca.get(ref), cb.get(ref)
            if va == vb:
                continue
            changed += 1
            if len(lines) < MAX_CELL_LINES:
                lines.append("~ %s!%s: %s -> %s" % (sheet, ref, _short(va), _short(vb)))
    if changed > MAX_CELL_LINES:
        lines.append("... and %d more cell changes" % (changed - MAX_CELL_LINES))
    delta = len(set(a) ^ set(b))
    parts = []
    if changed:
        parts.append("%d cell%s changed" % (changed, "" if changed == 1 else "s"))
    if delta:
        parts.append("%d sheet%s added/removed" % (delta, "" if delta == 1 else "s"))
    return Explanation("ods", ", ".join(parts) or "formatting/metadata only", lines, changed, 0)


# OZ-015
def explain_odf(path: str, old: Optional[bytes], new: Optional[bytes]) -> Optional[Explanation]:
    ext = posixpath.splitext(path.lower())[1]
    if ext == ".ods":
        return _explain_ods(old, new)
    reader = read_odp if ext == ".odp" else read_odt
    kind = "odp" if ext == ".odp" else "odt"
    a = reader(old) if old else []
    b = reader(new) if new else []
    lines, add, rem = _unified(a, b, "a/" + path, "b/" + path)
    summ = "+%d -%d paragraphs" % (add, rem) if lines else "formatting/metadata only"
    return Explanation(kind, summ, lines, add, rem)


# OZ-015
register_format([".odt", ".ods", ".odp"], "odf", explain_odf)
