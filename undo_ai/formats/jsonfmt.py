"""JSON explainer (OZ-015): structural diff with JSONPath-like paths.

    ~ $.dependencies.react: "18.2.0" -> "19.0.0"
    + $.scripts.test: "pytest"
    - $.a[2]

Invalid JSON, absurd nesting or huge input make the function return None, so the
generic text diff is used.
"""
from __future__ import annotations

import json
import re
from typing import Any, List, Optional

from ..explain import Explanation, MAX_CELL_LINES, decode_text, register_format

MAX_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 40            # deeper subtrees are compared as one value
MAX_CHANGES = 100_000     # stop collecting after this many (the count stays honest)
VALUE_PREVIEW = 80

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class _Done(Exception):
    pass


# OZ-015
def _key(path: str, k: str) -> str:
    return "%s.%s" % (path, k) if _IDENT.match(k) else "%s[%s]" % (path, json.dumps(k, ensure_ascii=False))


# OZ-015
def _show(v: Any) -> str:
    try:
        s = json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        s = repr(type(v).__name__)
    return s if len(s) <= VALUE_PREVIEW else s[:VALUE_PREVIEW] + "..."


def _same_scalar(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


# OZ-015
class _Differ:
    def __init__(self) -> None:
        self.lines: List[str] = []
        self.changed = self.added = self.removed = 0
        self.total = 0

    def _emit(self, line: str) -> None:
        self.total += 1
        if len(self.lines) < MAX_CELL_LINES:
            self.lines.append(line)
        if self.total >= MAX_CHANGES:
            raise _Done()

    def add(self, path: str, v: Any) -> None:
        self.added += 1
        self._emit("+ %s: %s" % (path, _show(v)))

    def rem(self, path: str, v: Any = None, short: bool = False) -> None:
        self.removed += 1
        self._emit("- %s" % path if short else "- %s: %s" % (path, _show(v)))

    def chg(self, path: str, a: Any, b: Any) -> None:
        self.changed += 1
        self._emit("~ %s: %s -> %s" % (path, _show(a), _show(b)))

    def walk(self, path: str, a: Any, b: Any, depth: int) -> None:
        if isinstance(a, dict) and isinstance(b, dict):
            if depth >= MAX_DEPTH:
                if a != b:
                    self.chg(path, "{...}", "{...}")
                return
            for k, va in a.items():
                p = _key(path, k)
                if k in b:
                    self.walk(p, va, b[k], depth + 1)
                else:
                    self.rem(p, va)
            for k, vb in b.items():
                if k not in a:
                    self.add(_key(path, k), vb)
        elif isinstance(a, list) and isinstance(b, list):
            if depth >= MAX_DEPTH:
                if a != b:
                    self.chg(path, "[...]", "[...]")
                return
            common = min(len(a), len(b))
            for i in range(common):
                self.walk("%s[%d]" % (path, i), a[i], b[i], depth + 1)
            for i in range(common, len(a)):
                self.rem("%s[%d]" % (path, i), a[i], short=True)
            for i in range(common, len(b)):
                self.add("%s[%d]" % (path, i), b[i])
        elif isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
            self.chg(path, a, b)
        elif not _same_scalar(a, b):
            self.chg(path, a, b)


def _load(data: bytes) -> Any:
    return json.loads(decode_text(data))


# OZ-015
def explain_json(path: str, old: Optional[bytes], new: Optional[bytes]) -> Optional[Explanation]:
    if (old and len(old) > MAX_BYTES) or (new and len(new) > MAX_BYTES):
        return None
    try:
        a = _load(old) if old else None
        b = _load(new) if new else None
    except (ValueError, RecursionError, MemoryError):      # JSONDecodeError is a ValueError
        return None
    d = _Differ()
    try:
        if old is None and new is not None:
            d.add("$", b)
        elif new is None and old is not None:
            d.rem("$", a)
        elif old is not None and new is not None:
            d.walk("$", a, b, 0)
    except _Done:
        pass
    except RecursionError:
        return None
    lines = d.lines
    if d.total > len(lines):
        lines.append("... and %d more" % (d.total - len(lines)))
    parts = []
    if d.changed:
        parts.append("%d value%s changed" % (d.changed, "" if d.changed == 1 else "s"))
    if d.added:
        parts.append("%d added" % d.added)
    if d.removed:
        parts.append("%d removed" % d.removed)
    summary = ", ".join(parts) or "no structural change"
    return Explanation("json", summary, lines, d.added, d.removed)


# OZ-015
register_format([".json"], "json", explain_json)
