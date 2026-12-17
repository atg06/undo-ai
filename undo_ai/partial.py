"""Hunk-level undo (pure logic): compute hunks between two versions of a text file and
rebuild the file with only the chosen hunks reverted. No I/O, no Repo access."""
from __future__ import annotations

import difflib
import posixpath
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Set

from .explain import is_binary
from .store import UndoAIError

OFFICE_EXTS = {".xlsx", ".xlsm", ".xltx", ".docx", ".docm", ".dotx", ".pptx", ".pptm", ".potx",
               ".odt", ".ods", ".odp", ".zip", ".jar", ".epub", ".pdf"}
_BOM8 = b"\xef\xbb\xbf"
_BOM16 = (b"\xff\xfe", b"\xfe\xff")


def split_lines(text: str) -> List[str]:
    """Split on ``\\n`` only, keeping every terminator (a ``\\r`` stays with its line).
    ``"".join(split_lines(t)) == t`` always holds; a last line without newline is kept as is."""
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


# OZ-014
def reject_reason(path: str, data: bytes) -> Optional[str]:
    """Why ``data`` cannot be partially undone (None if it can)."""
    ext = posixpath.splitext(path.lower())[1]
    if ext in OFFICE_EXTS or data.startswith(b"PK\x03\x04"):
        return ("%s is an Office/archive file; hunks only make sense for text files. "
                "Use 'undo-ai undo' to restore the whole file." % path)
    if is_binary(data):
        return "%s is a binary file; hunks only make sense for text files. Use 'undo-ai undo' instead." % path
    return None


@dataclass
class Codec:
    """How a file's bytes map to text: kept so the result is written back the same way."""
    kind: str = "utf-8"          # utf-8 | utf-16 | latin-1 (byte-exact fallback)
    bom: bytes = b""

    def decode(self, data: bytes) -> str:
        body = data[len(self.bom):]
        if self.kind == "utf-16":
            return body.decode("utf-16-le" if self.bom == b"\xff\xfe" else "utf-16-be")
        return body.decode("utf-8" if self.kind == "utf-8" else "latin-1")

    def encode(self, text: str) -> bytes:
        if self.kind == "utf-16":
            return self.bom + text.encode("utf-16-le" if self.bom == b"\xff\xfe" else "utf-16-be")
        return self.bom + text.encode("utf-8" if self.kind == "utf-8" else "latin-1")


def _codec_for(data: bytes) -> Codec:
    if data.startswith(_BOM8):
        return Codec("utf-8", _BOM8)
    for b in _BOM16:
        if data.startswith(b):
            return Codec("utf-16", b)
    return Codec("utf-8")


@dataclass
class Hunk:
    index: int                    # 1-based
    a1: int                       # line range in the current file
    a2: int
    b1: int                       # line range in the target version
    b2: int
    old: List[str] = field(default_factory=list)     # current lines (what the undo removes)
    new: List[str] = field(default_factory=list)     # target lines (what the undo brings back)
    kind: str = "text"            # "text", or "bom" for hunk 0 (the byte-order mark itself)
    bom_old: bytes = b""          # kind == "bom": BOM bytes in the current file
    bom_new: bytes = b""          # kind == "bom": BOM bytes in the target

    @property
    def header(self) -> str:
        if self.kind == "bom":
            return "@@ hunk 0: BOM @@"
        return "@@ current %s -> target %s @@" % (_rng(self.a1, self.a2), _rng(self.b1, self.b2))

    def diff_lines(self) -> List[str]:
        """Display lines: ``-`` is in the current file and goes away, ``+`` comes back from the target."""
        out = [self.header]
        if self.kind == "bom":
            return out + ["-" + _bom_name(self.bom_old), "+" + _bom_name(self.bom_new)]
        out += ["-" + _show(x) for x in self.old]
        out += ["+" + _show(x) for x in self.new]
        if self.old and not self.old[-1].endswith("\n") or self.new and not self.new[-1].endswith("\n"):
            out.append("\\ no newline at end of file")
        return out


def _bom_name(bom: bytes) -> str:
    return {b"": "(no BOM)", _BOM8: "UTF-8 BOM", b"\xff\xfe": "UTF-16 LE BOM",
            b"\xfe\xff": "UTF-16 BE BOM"}.get(bom, "BOM " + bom.hex())


def _show(line: str) -> str:
    return line.rstrip("\n")


def _rng(a: int, b: int) -> str:
    n = b - a
    return "%d" % (a + 1) if n == 1 else "%d,%d" % (a + 1, n)


@dataclass
class Plan:
    codec: Codec
    cur: List[str]
    tgt: List[str]
    ops: list
    hunks: List[Hunk]                 # text hunks, numbered 1..n
    bom: Optional[Hunk] = None        # hunk 0, present only when the two BOMs differ
    tgt_bom: bytes = b""

    @property
    def all_hunks(self) -> List[Hunk]:
        """Hunk 0 (BOM, if any) followed by the text hunks."""
        return ([self.bom] if self.bom else []) + self.hunks

    # OZ-014
    def apply(self, selected: Sequence[int]) -> bytes:
        """Bytes of the current file with the hunks numbered in ``selected`` reverted to the target."""
        want = set(selected)
        bad = want - {h.index for h in self.all_hunks}
        if bad:
            raise UndoAIError("no such hunk: %s (valid: %s)" % (
                ", ".join(str(n) for n in sorted(bad)),
                ("0-%d" if self.bom else "1-%d") % len(self.hunks)))
        by_a = {(h.a1, h.a2, h.b1, h.b2): h for h in self.hunks}
        out: List[str] = []
        for tag, a1, a2, b1, b2 in self.ops:
            if tag == "equal":
                out.extend(self.cur[a1:a2])
                continue
            h = by_a[(a1, a2, b1, b2)]
            out.extend(self.tgt[b1:b2] if h.index in want else self.cur[a1:a2])
        codec = self.codec
        if self.bom and 0 in want:
            codec = Codec(codec.kind, self.tgt_bom)
        return codec.encode("".join(out))


# OZ-014
def compute(path: str, current: bytes, target: bytes) -> Plan:
    """Hunks that separate ``current`` from ``target`` (both bytes of a text file)."""
    for data in (current, target):
        why = reject_reason(path, data)
        if why:
            raise UndoAIError(why)
    codec, tcodec = _codec_for(current), _codec_for(target)
    if (codec.kind == "utf-16") != (tcodec.kind == "utf-16"):
        raise UndoAIError("%s: the two versions use different encodings (UTF-16 vs 8-bit); "
                          "use 'undo-ai undo' for the whole file" % path)
    tgt_bom = tcodec.bom
    try:
        cur_text, tgt_text = codec.decode(current), tcodec.decode(target)
    except (UnicodeDecodeError, ValueError):
        # legacy 8-bit text (cp1254, latin-1...): byte-exact round trip through latin-1
        codec = Codec("latin-1", codec.bom if codec.kind == "utf-8" else b"")
        cur_text = current[len(codec.bom):].decode("latin-1")
        tgt_bom = tcodec.bom if tcodec.kind == "utf-8" else b""
        tgt_text = target[len(tgt_bom):].decode("latin-1")
    cur, tgt = split_lines(cur_text), split_lines(tgt_text)
    sm = difflib.SequenceMatcher(None, cur, tgt, autojunk=False)
    ops = sm.get_opcodes()
    hunks = []
    for tag, a1, a2, b1, b2 in ops:
        if tag == "equal":
            continue
        hunks.append(Hunk(len(hunks) + 1, a1, a2, b1, b2, cur[a1:a2], tgt[b1:b2]))
    bom = None
    if codec.bom != tgt_bom:
        bom = Hunk(0, 0, 0, 0, 0, kind="bom", bom_old=codec.bom, bom_new=tgt_bom)
    return Plan(codec, cur, tgt, ops, hunks, bom, tgt_bom)


def parse_selection(spec: str, count: int, has_bom: bool = False) -> Set[int]:
    """``"1,3"``, ``"2-4"`` or ``"all"`` -> hunk numbers (validated against ``count``).
    With ``has_bom`` hunk 0 (the BOM) is valid too and ``all`` includes it."""
    spec = (spec or "").strip().lower()
    lo_ok = 0 if has_bom else 1
    if spec == "all":
        return set(range(lo_ok, count + 1))
    chosen: Set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                lo, hi = part.split("-", 1)
                chosen.update(range(int(lo), int(hi) + 1))
            else:
                chosen.add(int(part))
        except ValueError:
            raise UndoAIError("bad --hunks value %r (use e.g. 1,3 or 2-4 or all)" % part)
    if not chosen:
        raise UndoAIError("--hunks is empty (use e.g. 1,3 or all)")
    bad = [n for n in sorted(chosen) if n < lo_ok or n > count]
    if bad:
        raise UndoAIError("no such hunk: %s (valid: %d-%d)" % (", ".join(map(str, bad)), lo_ok, count))
    return chosen
