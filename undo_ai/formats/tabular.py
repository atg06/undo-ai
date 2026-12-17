"""CSV / TSV explainer (OZ-015): cell-level diff with row insert/delete detection.

Rows are aligned with difflib.SequenceMatcher over row tuples, so inserting a
row in the middle does not make every following row look changed. Everything
is bounded (rows, bytes, matcher work); on any trouble the function returns
None and the generic text diff is used instead.
"""
from __future__ import annotations

import csv
import difflib
import io
from typing import List, Optional, Tuple

from ..explain import (Explanation, MAX_CELL_LINES, _looks_number, _short, decode_text,
                       register_format)

MAX_ROWS = 200_000            # OZ-015: bigger files fall back to the text diff
MAX_BYTES = 64 * 1024 * 1024
MAX_MATCH_WORK = 4_000_000    # len(a_mid) * len(b_mid) above this: positional pairing
SNIFF_BYTES = 64 * 1024
ROW_PREVIEW = 120

Row = Tuple[str, ...]


# OZ-015
def _delimiter(path: str, texts: List[str]) -> str:
    if path.lower().endswith(".tsv"):
        return "\t"
    for text in texts:
        if not text:
            continue
        try:
            return csv.Sniffer().sniff(text[:SNIFF_BYTES], delimiters=",;\t|").delimiter
        except csv.Error:
            continue
        except Exception:      # noqa: BLE001 - sniffer can misbehave on odd input
            continue
    return ","


# OZ-015
def _parse(text: str, delim: str) -> List[Row]:
    rows: List[Row] = []
    for row in csv.reader(io.StringIO(text, newline=""), delimiter=delim):
        if not row:                      # blank line
            continue
        rows.append(tuple(row))
        if len(rows) > MAX_ROWS:
            raise ValueError("too many rows")
    return rows


# OZ-015
def _looks_header(rows: List[Row]) -> bool:
    if len(rows) < 2:
        return False
    first = rows[0]
    if not first or any(not c.strip() for c in first):
        return False
    if any(_looks_number(c.strip()) for c in first):
        return False
    return len(set(first)) == len(first)


def _cell(v: Optional[str]) -> str:
    if v is None or v == "":
        return "(empty)"
    return _short(v)


def _preview(row: Row) -> str:
    s = ", ".join(c.replace("\n", "\\n") for c in row)
    return s if len(s) <= ROW_PREVIEW else s[:ROW_PREVIEW] + "..."


# OZ-015
def _align(a: List[Row], b: List[Row]):
    """Yield ('mod', i, j) / ('del', i, None) / ('add', None, j) with 0-based row indexes."""
    n, m = len(a), len(b)
    pre = 0
    while pre < n and pre < m and a[pre] == b[pre]:
        pre += 1
    suf = 0
    while suf < n - pre and suf < m - pre and a[n - 1 - suf] == b[m - 1 - suf]:
        suf += 1
    amid, bmid = a[pre:n - suf], b[pre:m - suf]
    if not amid and not bmid:
        return
    if len(amid) * len(bmid) > MAX_MATCH_WORK:
        # too big for an exact alignment: pair rows by position
        for k in range(max(len(amid), len(bmid))):
            i = pre + k if k < len(amid) else None
            j = pre + k if k < len(bmid) else None
            yield ("mod" if i is not None and j is not None else "del" if i is not None else "add", i, j)
        return
    sm = difflib.SequenceMatcher(None, amid, bmid, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        ci, cj = i2 - i1, j2 - j1
        for k in range(max(ci, cj)):
            i = pre + i1 + k if k < ci else None
            j = pre + j1 + k if k < cj else None
            yield ("mod" if i is not None and j is not None else "del" if i is not None else "add", i, j)


def _plural(n: int, word: str) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


# OZ-015
def explain_csv(path: str, old: Optional[bytes], new: Optional[bytes]) -> Optional[Explanation]:
    kind = "tsv" if path.lower().endswith(".tsv") else "csv"
    if (old and len(old) > MAX_BYTES) or (new and len(new) > MAX_BYTES):
        return None
    ta = decode_text(old) if old else ""
    tb = decode_text(new) if new else ""
    if "\x00" in ta[:4096] or "\x00" in tb[:4096]:
        return None
    delim = _delimiter(path, [tb, ta])
    try:
        a = _parse(ta, delim) if old else []
        b = _parse(tb, delim) if new else []
    except (csv.Error, ValueError, MemoryError):
        return None

    header: Optional[Row] = None
    if _looks_header(b if b else a):
        header = (b if b else a)[0]

    lines: List[str] = []
    state = {"cells": 0, "added": 0, "removed": 0, "total": 0}

    def emit(line: str) -> None:
        state["total"] += 1
        if len(lines) < MAX_CELL_LINES:
            lines.append(line)

    for tag, i, j in _align(a, b):
        if tag == "mod":
            ra, rb = a[i], b[j]
            is_head = header is not None and j == 0
            for c in range(max(len(ra), len(rb))):
                va = ra[c] if c < len(ra) else ""
                vb = rb[c] if c < len(rb) else ""
                if va == vb:
                    continue
                state["cells"] += 1
                if is_head:
                    where = "Header C%d" % (c + 1)
                elif header is not None:
                    name = header[c] if c < len(header) else "C%d" % (c + 1)
                    where = "Row %d, %s" % (j + 1, name)
                else:
                    where = "R%dC%d" % (j + 1, c + 1)
                emit("~ %s: %s -> %s" % (where, _cell(va), _cell(vb)))
        elif tag == "del":
            state["removed"] += 1
            emit("- Row %d: %s" % (i + 1, _preview(a[i])))
        else:
            state["added"] += 1
            emit("+ Row %d: %s" % (j + 1, _preview(b[j])))
    if state["total"] > len(lines):
        lines.append("... and %d more" % (state["total"] - len(lines)))

    parts = []
    if state["cells"]:
        parts.append(_plural(state["cells"], "cell") + " changed")
    if state["added"]:
        parts.append(_plural(state["added"], "row") + " added")
    if state["removed"]:
        parts.append(_plural(state["removed"], "row") + " removed")
    summary = ", ".join(parts) or "no cell changes"
    if old is None and new is not None:
        summary = "%s added (%s)" % (kind, _plural(len(b), "row"))
    elif new is None and old is not None:
        summary = "%s deleted (%s)" % (kind, _plural(len(a), "row"))
    return Explanation(kind, summary, lines, state["added"], state["removed"])


# OZ-015
register_format([".csv", ".tsv"], "csv", explain_csv)
