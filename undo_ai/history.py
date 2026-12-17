"""File history across checkpoints (pure logic): timeline of one file, and grep over every stored version."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .explain import is_binary
from .partial import split_lines
from .store import Change, Checkpoint, Repo, UndoAIError, filter_paths, same_entry

STAT_MAX_BYTES = 2 * 1024 * 1024     # bigger versions are listed without +/- counts


def _refs(cps: List[Checkpoint]) -> Dict[str, str]:
    """checkpoint name -> '@' / '@~N' in one pass (``Repo.ref_name`` re-reads every checkpoint)."""
    n = len(cps)
    return {cp.name: ("@" if i == n - 1 else "@~%d" % (n - 1 - i)) for i, cp in enumerate(cps)}


def _bytes(repo: Repo, entry) -> Optional[bytes]:
    if entry is None or "l" in entry:
        return None
    try:
        return repo.get_object(str(entry["h"]))
    except Exception:       # damaged/removed object: history must still print
        return None


def line_stats(old: Optional[bytes], new: Optional[bytes]) -> Optional[Tuple[int, int]]:
    """(+added, -removed) lines; None for binary or oversized content."""
    old = old or b""
    new = new or b""
    if len(old) > STAT_MAX_BYTES or len(new) > STAT_MAX_BYTES or is_binary(old) or is_binary(new):
        return None
    a = split_lines(old.decode("utf-8", "replace"))
    b = split_lines(new.decode("utf-8", "replace"))
    add = rem = 0
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            rem += a2 - a1
            add += b2 - b1
    return add, rem


# OZ-016
def timeline(repo: Repo, rel: str, working: Optional[Dict[str, dict]] = None,
             read_working: Optional[Callable[[str], Optional[bytes]]] = None) -> List[dict]:
    """Every point where ``rel`` differs from the checkpoint before it (oldest first).

    ``working`` (a scanned snapshot's ``files``) adds a last "working" row if it differs."""
    cps = repo.checkpoints()
    refs = _refs(cps)
    rows: List[dict] = []
    prev = None
    prev_bytes: Optional[bytes] = None
    for cp in cps:
        entry = cp.snapshot.files.get(rel)
        if same_entry(prev, entry):
            continue
        new_bytes = _bytes(repo, entry)
        rows.append(_row(cp, refs[cp.name], prev, entry, prev_bytes, new_bytes))
        prev, prev_bytes = entry, new_bytes
    if working is not None:
        entry = working.get(rel)
        if not same_entry(prev, entry):
            new_bytes = _bytes(repo, entry) if entry is not None else None
            if new_bytes is None and entry is not None and "h" in entry and read_working:
                new_bytes = read_working(rel)
            rows.append(_row(None, "working", prev, entry, prev_bytes, new_bytes))
    return rows


def _row(cp, ref, old, new, old_bytes, new_bytes) -> dict:
    kind = "A" if old is None else "D" if new is None else \
        "T" if old.get("h") == new.get("h") and old.get("l") == new.get("l") else "M"
    stats = line_stats(old_bytes, new_bytes) if kind != "T" else None
    return {"ref": ref, "id": cp.id if cp else None, "time_ns": cp.time_ns if cp else None,
            "source": cp.source if cp else "", "label": cp.label if cp else "", "kind": kind,
            "added": stats[0] if stats else None, "removed": stats[1] if stats else None}


# ------------------------------------------------------------------ grep
@dataclass
class Seen:
    first: int = 10 ** 9           # index into the timeline (checkpoints..., then the working tree)
    last: int = -1


@dataclass
class GrepResult:
    matches: List[dict] = field(default_factory=list)
    versions_read: int = 0          # unique objects actually read
    skipped_binary: int = 0
    checkpoints: int = 0


def make_matcher(pattern: str, ignore_case: bool = False, regex: bool = False) -> Callable[[str], bool]:
    if regex:
        try:
            rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            raise UndoAIError("bad regular expression: %s" % exc)
        return lambda line: rx.search(line) is not None
    if ignore_case:
        needle = pattern.casefold()
        return lambda line: needle in line.casefold()
    return lambda line: pattern in line


# OZ-016
def grep(repo: Repo, pattern: str, paths: Optional[List[str]] = None, ignore_case: bool = False,
         regex: bool = False, working: Optional[Dict[str, dict]] = None,
         read_working: Optional[Callable[[str], Optional[bytes]]] = None) -> GrepResult:
    """Search every distinct file version once (by object hash) and report, per (file, line text),
    the first and last checkpoint that held it and whether it is in the working tree now."""
    match = make_matcher(pattern, ignore_case, regex)
    cps = repo.checkpoints()
    refs = _refs(cps)
    res = GrepResult(checkpoints=len(cps))
    cache: Dict[str, Optional[List[str]]] = {}          # object hash -> matching line texts (None = skipped)

    def lines_of(h: str, data_fn) -> Optional[List[str]]:
        if h in cache:
            return cache[h]
        data = data_fn()
        if data is None or is_binary(data):
            cache[h] = None
            if data is not None:
                res.skipped_binary += 1
            return None
        res.versions_read += 1
        found: List[str] = []
        seen_l = set()
        for ln in data.decode("utf-8", "replace").split("\n"):
            ln = ln.rstrip("\r")
            if ln not in seen_l and match(ln):
                seen_l.add(ln)
                found.append(ln)
        cache[h] = found
        return found

    seen: Dict[Tuple[str, str], Seen] = {}

    def note(path: str, h: str, first_idx: int, last_idx: int, data_fn) -> None:
        for ln in lines_of(h, data_fn) or ():
            s = seen.setdefault((path, ln), Seen())
            s.first = min(s.first, first_idx)
            s.last = max(s.last, last_idx)

    def allowed(path: str) -> bool:
        return not paths or bool(filter_paths([Change(path, "M", None, None)], paths))

    # runs of identical versions per path -> one note() per run
    runs: Dict[str, List[list]] = {}                     # path -> [[hash, first_idx, last_idx], ...]
    for i, cp in enumerate(cps):
        for path, entry in cp.snapshot.files.items():
            if "h" not in entry or not allowed(path):
                continue
            r = runs.setdefault(path, [])
            if r and r[-1][0] == entry["h"] and r[-1][2] == i - 1:
                r[-1][2] = i
            else:
                r.append([entry["h"], i, i])
    n = len(cps)
    for path, rs in runs.items():
        for h, first, last in rs:
            note(path, h, first, last, lambda h=h: _bytes(repo, {"h": h}))
    if working is not None:
        for path, entry in working.items():
            if "h" not in entry or not allowed(path):
                continue
            note(path, str(entry["h"]), n, n,
                 lambda path=path, entry=entry: _from_cp_or_disk(repo, entry, path, read_working))

    def who(idx: int) -> dict:
        if idx >= n:
            return {"ref": "working", "id": None, "time_ns": None}
        cp = cps[idx]
        return {"ref": refs[cp.name], "id": cp.id, "time_ns": cp.time_ns}

    for (path, ln), s in sorted(seen.items(), key=lambda kv: (kv[0][0], kv[1].first, kv[0][1])):
        res.matches.append({"path": path, "line": ln, "first_seen": who(s.first), "last_seen": who(s.last),
                            "in_tree": working is not None and s.last >= n})
    return res


def _from_cp_or_disk(repo, entry, path, read_working) -> Optional[bytes]:
    data = _bytes(repo, entry)          # identical content may already be stored
    if data is not None:
        return data
    return read_working(path) if read_working else None
