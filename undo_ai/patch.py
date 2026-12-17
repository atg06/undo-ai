"""Patch export and apply (pure logic + one safe writer).

* ``export_patch``  : git-compatible unified diff between two states (bytes, byte-exact).
* ``parse_patch``   : strict unified/git diff parser (no renames, no binary payloads).
* ``apply_hunks``   : strict applier: every context and removed line must match exactly,
                      at the stated line or at one unique offset. No fuzz.
* ``plan_apply``    : computes every resulting file in memory first.
* ``apply_ops``     : safety checkpoint, then writes, then "landed" checkpoint."""
from __future__ import annotations

import bisect
import difflib
import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from .explain import is_binary
from .partial import split_lines
from .store import Change, Repo, Snapshot, UndoAIError

CONTEXT = 3
NO_NL = "\\ No newline at end of file"
MODES = ("100644", "100755")


# ------------------------------------------------------------------ export
def _quote(path: str) -> str:
    """git-style path (latin-1 'byte string'): C-quoted when it has quotes, backslashes or control chars."""
    raw = path.encode("utf-8", "surrogateescape")
    if not any(b in (0x22, 0x5C) or b < 0x20 or b == 0x7F for b in raw):
        return raw.decode("latin-1")
    esc = {0x22: '\\"', 0x5C: "\\\\", 0x09: "\\t", 0x0A: "\\n", 0x0D: "\\r"}
    out = []
    for b in raw:
        out.append(esc.get(b) or (chr(b) if 0x20 <= b < 0x7F else "\\%03o" % b))
    return '"' + "".join(out) + '"'


def _name(prefix: str, path: str) -> str:
    return _quote(prefix + path)


def _rng(start: int, end: int) -> str:
    n = end - start
    if n == 1:
        return "%d" % (start + 1)
    return "%d,%d" % (start if n == 0 else start + 1, n)


def _mode(entry: Optional[dict]) -> str:
    return "100755" if entry and entry.get("x") else "100644"


# OZ-017
def diff_file(path: str, old: Optional[bytes], new: Optional[bytes], old_entry: Optional[dict] = None,
              new_entry: Optional[dict] = None, force_binary: bool = False) -> bytes:
    """One ``diff --git`` block (empty bytes if nothing differs)."""
    a_name = _name("a/", path)
    b_name = _name("b/", path)
    head = ["diff --git %s %s" % (a_name, b_name)]
    om, nm = _mode(old_entry), _mode(new_entry)
    if old is None:
        head.append("new file mode %s" % nm)
    elif new is None:
        head.append("deleted file mode %s" % om)
    elif om != nm:
        head += ["old mode %s" % om, "new mode %s" % nm]
    a_file = "/dev/null" if old is None else a_name
    b_file = "/dev/null" if new is None else b_name
    binary = force_binary or is_binary(old or b"") or is_binary(new or b"")
    if binary:
        if old == new:
            return ("\n".join(head) + "\n").encode("latin-1")
        head.append("Binary files %s and %s differ" % (a_file, b_file))
        return ("\n".join(head) + "\n").encode("latin-1")
    a = split_lines((old or b"").decode("latin-1"))
    b = split_lines((new or b"").decode("latin-1"))
    body: List[str] = []
    if a != b or (old is None) != (new is None):
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        groups = sm.get_grouped_opcodes(CONTEXT)
        if groups:
            tab = lambda n: "\t" if " " in n else ""      # noqa: E731
            body.append("--- %s%s" % (a_file, tab(a_file)))
            body.append("+++ %s%s" % (b_file, tab(b_file)))
        for group in groups:
            f1, l1, f2, l2 = group[0][1], group[-1][2], group[0][3], group[-1][4]
            body.append("@@ -%s +%s @@" % (_rng(f1, l1), _rng(f2, l2)))
            for tag, i1, i2, j1, j2 in group:
                if tag == "equal":
                    items = [(" ", x) for x in a[i1:i2]]
                else:
                    items = []
                    if tag in ("replace", "delete"):
                        items += [("-", x) for x in a[i1:i2]]
                    if tag in ("replace", "insert"):
                        items += [("+", x) for x in b[j1:j2]]
                for sign, line in items:
                    if line.endswith("\n"):
                        body.append(sign + line[:-1])
                    else:
                        body.append(sign + line)
                        body.append(NO_NL)
    if not body and om == nm and old is not None and new is not None:
        return b""
    return ("\n".join(head + body) + "\n").encode("latin-1")


# OZ-017
def export_patch(changes: List[Change], read_old: Callable[[Change], Optional[bytes]],
                 read_new: Callable[[Change], Optional[bytes]]) -> Tuple[bytes, List[Tuple[str, str]]]:
    """Patch for ``changes`` plus ``[(path, reason)]`` for entries that cannot be expressed as text."""
    parts: List[bytes] = []
    skipped: List[Tuple[str, str]] = []
    for ch in changes:
        if (ch.old and "l" in ch.old) or (ch.new and "l" in ch.new):
            skipped.append((ch.path, "symlink"))
            continue
        old = read_old(ch) if ch.old is not None else None
        new = read_new(ch) if ch.new is not None else None
        if (ch.old is not None and old is None) or (ch.new is not None and new is None):
            skipped.append((ch.path, "unreadable"))
            continue
        block = diff_file(ch.path, old, new, ch.old, ch.new)
        if b"\nBinary files " in block:
            skipped.append((ch.path, "binary"))
        if block:
            parts.append(block)
    return b"".join(parts), skipped


# ------------------------------------------------------------------ parse
@dataclass
class PLine:
    tag: str            # ' ', '+', '-'
    data: bytes         # content incl. trailing b"\n" unless "no newline at end of file"


@dataclass
class PHunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    lines: List[PLine] = field(default_factory=list)

    def old_block(self) -> List[bytes]:
        return [x.data for x in self.lines if x.tag in " -"]

    def new_block(self) -> List[bytes]:
        return [x.data for x in self.lines if x.tag in " +"]

    @property
    def header(self) -> str:
        return "@@ -%d,%d +%d,%d @@" % (self.old_start, self.old_len, self.new_start, self.new_len)


@dataclass
class FilePatch:
    old_path: Optional[str] = None       # None = /dev/null (file is created)
    new_path: Optional[str] = None       # None = /dev/null (file is deleted)
    old_mode: Optional[str] = None
    new_mode: Optional[str] = None
    binary: bool = False
    hunks: List[PHunk] = field(default_factory=list)

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""

    def reversed(self) -> "FilePatch":
        hunks = []
        for h in self.hunks:
            hunks.append(PHunk(h.new_start, h.new_len, h.old_start, h.old_len,
                               [PLine({"+": "-", "-": "+"}.get(x.tag, x.tag), x.data) for x in h.lines]))
        return FilePatch(self.new_path, self.old_path, self.new_mode, self.old_mode, self.binary, hunks)


_HUNK_RE = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _unquote(tok: bytes) -> str:
    if not tok.startswith(b'"'):
        return tok.decode("utf-8", "surrogateescape")
    body = tok[1:-1] if tok.endswith(b'"') and len(tok) >= 2 else tok[1:]
    out = bytearray()
    i = 0
    simple = {ord("n"): 10, ord("t"): 9, ord("r"): 13, ord("\\"): 92, ord('"'): 34, ord("a"): 7,
              ord("b"): 8, ord("f"): 12, ord("v"): 11}
    while i < len(body):
        ch = body[i]
        if ch == 0x5C and i + 1 < len(body):
            nxt = body[i + 1]
            if 0x30 <= nxt <= 0x37:
                m = re.match(rb"[0-7]{1,3}", body[i + 1:])
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
                continue
            out.append(simple.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return bytes(out).decode("utf-8", "surrogateescape")


def _file_name(rest: bytes, prefix: str) -> Optional[str]:
    rest = rest.rstrip(b"\r")
    if not rest.startswith(b'"'):
        rest = rest.split(b"\t", 1)[0]
    name = _unquote(rest.rstrip() if not rest.startswith(b'"') else rest)
    if name == "/dev/null":
        return None
    if name.startswith(prefix):
        name = name[len(prefix):]
    return name


def _git_header_paths(rest: bytes) -> Tuple[Optional[str], Optional[str]]:
    """Paths from ``diff --git a/x b/x`` (used when there are no ---/+++ lines)."""
    rest = rest.rstrip(b"\r")
    n = len(rest)
    if n >= 5 and (n - 5) % 2 == 0:
        half = (n - 5) // 2
        if rest[:2] == b"a/" and rest[2:2 + half] == rest[half + 5:] and rest[2 + half:half + 5] == b" b/":
            nm = rest[2:2 + half].decode("utf-8", "surrogateescape")
            return nm, nm
    m = re.match(rb'^("(?:[^"\\]|\\.)*") ("(?:[^"\\]|\\.)*")$', rest)
    if m:
        return _file_name(m.group(1), "a/"), _file_name(m.group(2), "b/")
    m = re.match(rb"^a/(.+) b/(.+)$", rest)
    if m:
        return (m.group(1).decode("utf-8", "surrogateescape"), m.group(2).decode("utf-8", "surrogateescape"))
    raise UndoAIError("corrupt patch: cannot read file names from 'diff --git %s'" % rest.decode("utf-8", "replace"))


# OZ-017
def parse_patch(data: bytes) -> List[FilePatch]:
    """Parse a unified/git diff. Raises ``UndoAIError`` for anything damaged or unsupported."""
    raw = data.split(b"\n")
    if raw and raw[-1] == b"":
        raw.pop()
    elif raw:
        raise UndoAIError("corrupt patch: it does not end with a newline (truncated?)")
    patches: List[FilePatch] = []
    i, n = 0, len(raw)

    def header_mode(val: bytes) -> str:
        v = val.strip().decode("ascii", "replace")
        if v not in MODES:
            raise UndoAIError("unsupported file mode %s in patch (only regular files are supported)" % v)
        return v

    while i < n:
        line = raw[i].rstrip(b"\r")
        fp: Optional[FilePatch] = None
        if line.startswith(b"diff --git "):
            fp = FilePatch()
            a, b = _git_header_paths(line[len(b"diff --git "):])
            fp.old_path, fp.new_path = a, b
            i += 1
            while i < n:
                ln = raw[i].rstrip(b"\r")
                if ln.startswith(b"new file mode "):
                    fp.old_path, fp.new_mode = None, header_mode(ln[14:])
                elif ln.startswith(b"deleted file mode "):
                    fp.new_path, fp.old_mode = None, header_mode(ln[18:])
                elif ln.startswith(b"old mode "):
                    fp.old_mode = header_mode(ln[9:])
                elif ln.startswith(b"new mode "):
                    fp.new_mode = header_mode(ln[9:])
                elif ln.startswith((b"rename ", b"copy ", b"similarity index", b"dissimilarity index")):
                    raise UndoAIError("patch contains a rename/copy for %s; not supported" % fp.path)
                elif ln.startswith(b"Binary files ") or ln.startswith(b"GIT binary patch"):
                    fp.binary = True
                elif ln.startswith(b"index "):
                    pass
                else:
                    break
                i += 1
        if i < n and raw[i].startswith(b"--- ") and i + 1 < n and raw[i + 1].startswith(b"+++ "):
            if fp is None:
                fp = FilePatch()
            old = _file_name(raw[i][4:], "a/")
            new = _file_name(raw[i + 1][4:], "b/")
            if old is None:
                fp.old_path = None
                fp.new_path = new
            elif new is None:
                fp.new_path = None
                fp.old_path = old
            else:
                fp.old_path, fp.new_path = old, new
            i += 2
        if fp is None:
            i += 1          # preamble / commentary between patches
            continue
        if fp.old_path is not None and fp.new_path is not None and fp.old_path != fp.new_path:
            raise UndoAIError("patch renames %s to %s; not supported" % (fp.old_path, fp.new_path))
        while i < n and raw[i].startswith(b"@@"):
            m = _HUNK_RE.match(raw[i])
            if not m:
                raise UndoAIError("corrupt patch: bad hunk header %r" % raw[i][:60].decode("utf-8", "replace"))
            ol = int(m.group(2)) if m.group(2) is not None else 1
            nl = int(m.group(4)) if m.group(4) is not None else 1
            h = PHunk(int(m.group(1)), ol, int(m.group(3)), nl)
            i += 1
            ro, rn = ol, nl
            while ro > 0 or rn > 0:
                if i >= n:
                    raise UndoAIError("corrupt patch: %s ends inside hunk %s" % (fp.path, h.header))
                ln = raw[i]
                tag = ln[:1].decode("latin-1")
                if tag == "\\" and h.lines:                 # "\ No newline at end of file" mid-hunk
                    last = h.lines[-1]
                    h.lines[-1] = PLine(last.tag, last.data[:-1])
                    i += 1
                    continue
                if ln == b"":
                    tag, body = " ", b""                # context line whose lone space was stripped
                elif tag in (" ", "+", "-"):
                    body = ln[1:]
                else:
                    raise UndoAIError("corrupt patch: unexpected line in %s %s: %r" % (
                        fp.path, h.header, ln[:40].decode("utf-8", "replace")))
                if tag in " -":
                    ro -= 1
                if tag in " +":
                    rn -= 1
                if ro < 0 or rn < 0:
                    raise UndoAIError("corrupt patch: hunk %s of %s has more lines than its header says" % (
                        h.header, fp.path))
                h.lines.append(PLine(tag, body + b"\n"))
                i += 1
            if i < n and raw[i].startswith(b"\\") and h.lines:
                last = h.lines[-1]
                h.lines[-1] = PLine(last.tag, last.data[:-1])
                i += 1
            fp.hunks.append(h)
        if not fp.hunks and not fp.binary and fp.old_path is not None and fp.new_path is not None \
                and fp.old_mode == fp.new_mode:
            raise UndoAIError("corrupt patch: %s has no hunks" % fp.path)
        patches.append(fp)
    if not patches:
        raise UndoAIError("no patch found in that file (is it a unified diff?)")
    return patches


# ------------------------------------------------------------------ apply (in memory)
def _split_bytes(data: bytes) -> List[bytes]:
    parts = data.split(b"\n")
    lines = [p + b"\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _same_at(lines: List[bytes], pos: int, block: List[bytes]) -> bool:
    """``lines[pos:pos+len(block)] == block`` without copying a slice; stops at the first difference."""
    for j, want in enumerate(block):
        if lines[pos + j] != want:
            return False
    return True


# OZ-017
def apply_hunks(name: str, orig: bytes, hunks: List[PHunk]) -> bytes:
    """Strict apply. The old side of each hunk (context and removed lines, byte for byte, including
    the presence of a final newline) must equal the file, at the stated line or at exactly one other place."""
    lines = _split_bytes(orig)
    out: List[bytes] = []
    cursor = 0
    index: Optional[dict] = None          # first line -> sorted positions, built once on the first miss
    for k, h in enumerate(hunks, 1):
        old_block, new_block = h.old_block(), h.new_block()
        size = len(old_block)
        idx = h.old_start - 1 if size else h.old_start
        if size == 0:
            if idx < cursor or idx > len(lines):
                raise UndoAIError("%s: hunk %d (%s) does not apply: insertion point is outside the file" % (
                    name, k, h.header))
        elif idx < cursor or lines[idx:idx + size] != old_block:
            if index is None:
                index = {}
                for pos, ln in enumerate(lines):
                    index.setdefault(ln, []).append(pos)
            cand = index.get(old_block[0], [])
            hits = []
            last = len(lines) - size
            for p in cand[bisect.bisect_left(cand, cursor):]:
                if p > last:
                    break
                if _same_at(lines, p, old_block):
                    hits.append(p)
            if not hits:
                raise UndoAIError("%s: hunk %d (%s) does not apply: the file does not contain the expected lines "
                                  "(it changed since the patch was made)" % (name, k, h.header))
            if len(hits) > 1:
                raise UndoAIError("%s: hunk %d (%s) is ambiguous: the expected lines occur %d times, "
                                  "none at the stated position" % (name, k, h.header, len(hits)))
            idx = hits[0]
        out.extend(lines[cursor:idx])
        out.extend(new_block)
        cursor = idx + size
    out.extend(lines[cursor:])
    return b"".join(out)


@dataclass
class Op:
    rel: str
    action: str                 # create | modify | delete | mode
    old: Optional[bytes]
    new: Optional[bytes]
    x: Optional[bool]           # executable bit to set (None = leave)
    hunks: int = 0

    @property
    def changes_nothing(self) -> bool:
        return self.action in ("modify", "mode") and self.old == self.new and self.x is None


# OZ-017
def plan_apply(repo: Repo, patches: List[FilePatch], reverse: bool = False,
               current: Optional[Snapshot] = None) -> Tuple[List[Op], List[str]]:
    """Every resulting file, computed in memory. Raises on the first problem, touching nothing."""
    cur = current if current is not None else repo.scan(store=False)
    ignored = repo.snapshot_ignorer(cur)
    max_bytes = repo.max_bytes()
    ops: List[Op] = []
    warnings: List[str] = []
    seen = set()
    for fp in patches:
        if reverse:
            fp = fp.reversed()
        rel = fp.path
        if fp.binary:
            warnings.append("%s: binary change skipped (only text patches can be applied)" % rel)
            continue
        p = repo._abs(rel)                       # ../, absolute paths, links
        if rel in seen:
            raise UndoAIError("%s appears twice in the patch" % rel)
        seen.add(rel)
        if ignored(rel) or rel in cur.untracked or rel.split("/")[0] == ".undo-ai":
            raise UndoAIError("refusing to write %s: ignored by undo-ai" % rel)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            st = None
        if st is not None and (os.path.islink(p) or not stat.S_ISREG(st.st_mode)):
            raise UndoAIError("refusing to touch %s: it is a link or not a regular file" % rel)
        x_new = None
        if fp.new_mode is not None and fp.new_mode != fp.old_mode:
            x_new = fp.new_mode == "100755"
        if fp.old_path is None:                                   # create
            if st is not None:
                raise UndoAIError("%s: patch creates this file but it already exists" % rel)
            new = apply_hunks(rel, b"", fp.hunks)
            ops.append(Op(rel, "create", None, new, x_new, len(fp.hunks)))
        else:
            if st is None:
                raise UndoAIError("%s: the patch expects this file but it does not exist" % rel)
            if st.st_size > max_bytes:
                raise UndoAIError("refusing to write %s: larger than max_file_mb" % rel)
            with open(p, "rb") as fh:
                old = fh.read()
            new = apply_hunks(rel, old, fp.hunks)
            if fp.new_path is None:                               # delete
                if new != b"":
                    raise UndoAIError("%s: the patch deletes this file but its content does not match" % rel)
                ops.append(Op(rel, "delete", old, None, None, len(fp.hunks)))
            else:
                ops.append(Op(rel, "modify", old, new, x_new, len(fp.hunks)))
        if ops[-1].new is not None and len(ops[-1].new) > max_bytes:
            raise UndoAIError("refusing to write %s: larger than max_file_mb" % rel)
    return ops, warnings


# ------------------------------------------------------------------ apply (writes)
def _write_atomic(p: str, data: bytes, x: Optional[bool]) -> None:
    os.makedirs(os.path.dirname(p), exist_ok=True)
    try:
        old_mode = stat.S_IMODE(os.lstat(p).st_mode)
    except FileNotFoundError:
        old_mode = None
    tmp = "%s.undoai-%d.tmp" % (p, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        mode = old_mode if old_mode is not None else stat.S_IMODE(os.stat(tmp).st_mode)
        if x is True:
            mode |= (mode & 0o444) >> 2
        elif x is False:
            mode &= ~0o111
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _prune(root: str, p: str) -> None:
    d = os.path.dirname(p)
    while d != root and d.startswith(root):
        try:
            os.rmdir(d)
        except OSError:
            return
        d = os.path.dirname(d)


# OZ-017
def apply_ops(repo: Repo, ops: List[Op], label: str) -> dict:
    """Safety checkpoint first (one for the whole patch), then the writes, then a 'landed' checkpoint.

    Returns ``{"safety", "landed", "changed": [paths]}``. If the tree changed after planning, nothing is
    written; if a write fails halfway, files already written are restored from the safety checkpoint."""
    todo = [o for o in ops if not o.changes_nothing]
    safety, _, snap = repo.snap(label, source="apply")
    for o in todo:           # the files must still be what the plan was computed from
        entry = snap.files.get(o.rel)
        if o.action == "create":
            if entry is not None or os.path.lexists(repo._abs(o.rel)):
                raise UndoAIError("%s appeared while applying; nothing was changed" % o.rel)
        elif entry is None or entry.get("h") != hashlib.sha256(o.old or b"").hexdigest():
            raise UndoAIError("%s changed while applying; nothing was changed" % o.rel)
    done: List[str] = []
    try:
        for o in todo:
            p = repo._abs(o.rel)
            if o.action == "delete":
                os.remove(p)
                _prune(repo.root, p)
            elif o.new is None or (o.new == o.old):
                if o.x is not None:
                    mode = stat.S_IMODE(os.lstat(p).st_mode)
                    os.chmod(p, (mode | ((mode & 0o444) >> 2)) if o.x else (mode & ~0o111))
            else:
                _write_atomic(p, o.new, o.x)
            done.append(o.rel)
    except (OSError, UndoAIError) as exc:
        try:
            repo.restore(safety, paths=[o.rel for o in todo])
        except Exception:
            pass
        raise UndoAIError("could not write %s (%s); the files already written were put back" % (
            o.rel, getattr(exc, "strerror", None) or exc))
    landed, _ = repo.save_checkpoint(repo.scan(store=True), "after: " + label, source="undo", auto_gc=False)
    return {"safety": safety, "landed": landed, "changed": done}


def parse_file(path: str) -> List[FilePatch]:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise UndoAIError("cannot read %s: %s" % (path, exc.strerror or exc))
    return parse_patch(data)

