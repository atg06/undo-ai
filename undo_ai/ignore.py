"""Gitignore-compatible ignore rules (zero dependencies).

Supports: comments, blank lines, negation (``!``), directory-only patterns
(trailing ``/``), anchored patterns (leading or inner ``/``), ``*``, ``?``,
``[...]`` classes (incl. POSIX ``[:digit:]`` style), ``**`` and backslash
escapes. Nested ignore files apply to their own directory and deeper files
win, like git. On Windows and macOS matching is case-insensitive, matching
git's default ``core.ignorecase``.
"""
from __future__ import annotations

import os
import re
import sys
from typing import List, Optional

STORE_DIR = ".undo-ai"

# Things that are never worth snapshotting. Users can re-include with "!" in
# .undoaiignore (except the store itself, which is always excluded).
DEFAULT_PATTERNS = [
    ".git/",
    ".hg/",
    ".svn/",
    "node_modules/",
    "__pycache__/",
    ".venv/",
    "venv/",
    ".tox/",
    ".mypy_cache/",
    ".pytest_cache/",
    ".ruff_cache/",
    ".DS_Store",
    "Thumbs.db",
    "*.pyc",
    "~$*",          # Microsoft Office lock files
    ".~lock.*#",    # LibreOffice lock files
    "*.swp",
    "*.tmp.undo-ai",
]

IGNORE_FILES = (".gitignore", ".undoaiignore")
CASE_INSENSITIVE = sys.platform in ("win32", "darwin")

_POSIX_CLASSES = {
    "alnum": "a-zA-Z0-9", "alpha": "a-zA-Z", "blank": " \\t", "digit": "0-9", "lower": "a-z",
    "upper": "A-Z", "space": " \\t\\n\\r\\f\\v", "xdigit": "0-9a-fA-F", "punct": "!-/:-@\\[-`{-~",
    "cntrl": "\\x00-\\x1f\\x7f", "print": " -~", "graph": "!-~",
}


def _class(pat: str, i: int):
    """Parse a [...] class starting at pat[i] == '['. Returns (regex, next_index) or None."""
    j = i + 1
    neg = False
    if j < len(pat) and pat[j] in "!^":
        neg = True
        j += 1
    parts = []
    first = True
    while j < len(pat):
        ch = pat[j]
        if ch == "]" and not first:
            body = "".join(parts)
            return ("[" + ("^" if neg else "") + body + "]") if body else None, j + 1
        first = False
        if ch == "[" and pat.startswith("[:", j):
            k = pat.find(":]", j + 2)
            if k != -1 and pat[j + 2:k] in _POSIX_CLASSES:
                parts.append(_POSIX_CLASSES[pat[j + 2:k]])
                j = k + 2
                continue
        if ch == "\\" and j + 1 < len(pat):
            parts.append(re.escape(pat[j + 1]))
            j += 2
            continue
        if ch == "-" and parts and j + 1 < len(pat) and pat[j + 1] != "]":
            parts.append("-")
            j += 1
            continue
        parts.append(re.escape(ch) if ch not in "-" else "\\-")
        j += 1
    return None


def _translate(pat: str) -> str:
    i, n, out = 0, len(pat), []
    while i < n:
        c = pat[i]
        if c == "*":
            if pat.startswith("**", i):
                before_ok = i == 0 or pat[i - 1] == "/"
                after = pat[i + 2:i + 3]
                if before_ok and after == "/":
                    out.append("(?:.*/)?")
                    i += 3
                    continue
                if before_ok and after == "":
                    out.append(".*")
                    i += 2
                    continue
                out.append("[^/]*")      # '**' not bordered by '/' acts like '*'
                while i < n and pat[i] == "*":
                    i += 1
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            parsed = _class(pat, i)
            if parsed is None or parsed[0] is None:
                out.append(re.escape(c))
            else:
                out.append(parsed[0])
                i = parsed[1]
                continue
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pat[i + 1]))
            i += 2
            continue
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


class Rule:
    __slots__ = ("base", "negate", "dir_only", "regex", "source")

    def __init__(self, base: str, negate: bool, dir_only: bool, regex, source: str):
        self.base = base
        self.negate = negate
        self.dir_only = dir_only
        self.regex = regex
        self.source = source

    def matches(self, rel: str, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        if self.base:
            prefix = self.base + "/"
            if not (rel.startswith(prefix) or (CASE_INSENSITIVE and rel[:len(prefix)].casefold() == prefix.casefold())):
                return False
            rel = rel[len(self.base) + 1:]
        return self.regex.fullmatch(rel) is not None


# OZ-002
def parse_line(line: str, base: str = "") -> Optional[Rule]:
    raw = line.rstrip("\n").rstrip("\r").lstrip("\ufeff")
    # trailing spaces are ignored unless escaped
    stripped = raw
    while stripped.endswith(" ") and not stripped.endswith("\\ "):
        stripped = stripped[:-1]
    if not stripped or stripped.startswith("#"):
        return None
    pat = stripped
    negate = False
    if pat.startswith("!"):
        negate = True
        pat = pat[1:]
    elif pat.startswith("\\!") or pat.startswith("\\#"):
        pat = pat[1:]
    dir_only = pat.endswith("/")
    pat = pat.rstrip("/")
    if not pat:
        return None
    anchored = "/" in pat
    pat = pat.lstrip("/")
    body = _translate(pat)
    if not anchored:
        body = "(?:.*/)?" + body
    try:
        regex = re.compile(body, re.DOTALL | (re.IGNORECASE if CASE_INSENSITIVE else 0))
    except re.error:
        return None
    return Rule(base, negate, dir_only, regex, raw)


# OZ-002
class Ignorer:
    """Accumulates rules while walking; ``is_ignored`` uses last-match-wins."""

    def __init__(self, rules: Optional[List[Rule]] = None):
        self.rules: List[Rule] = list(rules or [])

    @classmethod
    def default(cls, extra: Optional[List[str]] = None) -> "Ignorer":
        ig = cls()
        for p in DEFAULT_PATTERNS + list(extra or []):
            r = parse_line(p)
            if r:
                ig.rules.append(r)
        return ig

    def add_text(self, text: str, base: str = "") -> int:
        added = 0
        for line in text.splitlines():
            r = parse_line(line, base)
            if r:
                self.rules.append(r)
                added += 1
        return added

    def load_dir(self, root: str, rel_dir: str, files=IGNORE_FILES) -> int:
        """Load ignore files found in ``rel_dir`` (relative to root)."""
        added = 0
        absdir = os.path.join(root, *rel_dir.split("/")) if rel_dir else root
        names = list(files)
        if not rel_dir and ".gitignore" in files:
            names.insert(0, os.path.join(".git", "info", "exclude"))
        for name in names:
            path = os.path.join(absdir, name)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
            except OSError:
                continue
            added += self.add_text("".join(lines), rel_dir)
        return added

    def is_ignored(self, rel: str, is_dir: bool) -> bool:
        if STORE_DIR in rel.split("/"):
            return True
        result = False
        for rule in self.rules:
            if rule.matches(rel, is_dir):
                result = not rule.negate
        return result
