"""Content-addressed snapshot store.

Layout of ``.undo-ai/``::

    config.json                 user settings
    state.json                  undo/redo stacks
    objects/ab/cdef...          zlib-compressed file contents, keyed by sha256
    manifests/<name>.json       full file list of a checkpoint
    checkpoints/<name>.json     light metadata; written LAST = "commit marker"

Design rules (so that hooks firing concurrently, crashes and Ctrl+C are safe):

* every write goes to a unique temp file and is ``os.replace``-d into place;
* objects are immutable and named by their hash, so writing one twice is a
  no-op; re-using an object refreshes its mtime so garbage collection, which
  never deletes objects younger than one hour, cannot race with a snapshot;
* each checkpoint has its own files (no shared index to lock);
* a checkpoint only exists once its metadata file exists, which is written
  after its manifest and all of its objects;
* restores never write through symlinks/junctions, never leave the project,
  never touch ignored or oversized files, and re-verify every file right
  before changing it so nothing that is not in a checkpoint can be lost.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .ignore import CASE_INSENSITIVE, IGNORE_FILES, STORE_DIR, Ignorer

FORMAT_VERSION = 1
IS_WINDOWS = os.name == "nt"
RACY_NS = 2_000_000_000          # mtimes this close to the scan that cached them are never trusted
GC_GRACE_SECONDS = 3600
REPARSE_POINT = 0x400            # FILE_ATTRIBUTE_REPARSE_POINT (Windows junctions, symlinks)
READONLY_ATTR = 0x1

DEFAULT_CONFIG = {
    "max_file_mb": 50,
    "respect_gitignore": True,
    "keep": 300,
    "extra_ignore": [],
}


class UndoAIError(Exception):
    """Expected, user-facing error."""


# --------------------------------------------------------------------------- io
def _tmp_name(directory: str) -> str:
    # short on purpose: long file names + suffix must not exceed NAME_MAX / MAX_PATH
    return os.path.join(directory, ".u%s.tmp.undo-ai" % secrets.token_hex(6))


def _is_readonly(path: str) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    if IS_WINDOWS:
        return bool(getattr(st, "st_file_attributes", 0) & READONLY_ATTR)
    return False


def _replace(src: str, dst: str) -> None:
    """os.replace with Windows sharing-violation retries."""
    was_readonly = False
    for attempt in range(20):
        try:
            os.replace(src, dst)
            if was_readonly:
                try:
                    os.chmod(dst, stat.S_IREAD)
                except OSError:
                    pass
            return
        except PermissionError:
            if attempt == 0 and _is_readonly(dst):
                os.chmod(dst, stat.S_IREAD | stat.S_IWRITE)
                was_readonly = True
                continue
            if attempt == 19 or not IS_WINDOWS:
                raise
            time.sleep(0.05 * (attempt + 1))


# OZ-001
def _atomic_write(path: str, data: bytes) -> None:
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    tmp = _tmp_name(d)
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
        _replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_json(path: str, obj) -> None:
    # ensure_ascii keeps undecodable file names (surrogate escapes) round-trippable
    _atomic_write(path, json.dumps(obj, ensure_ascii=True, separators=(",", ":")).encode("ascii"))


def _read_json(path: str):
    with open(path, "rb") as fh:
        return json.loads(fh.read().decode("utf-8", "surrogateescape"))


def path_key(p: str) -> str:
    """Comparison key for user-typed paths (Unicode-normalized, case-folded where the OS is)."""
    p = unicodedata.normalize("NFC", p)
    return p.casefold() if CASE_INSENSITIVE else p


IO_REPARSE_TAG_SYMLINK = 0xA000000C
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003     # junctions


# OZ-009
def _is_link_like(st: os.stat_result) -> bool:
    """Symlinks and Windows junctions. Other reparse points (OneDrive placeholders,
    dedup, app links) are ordinary files/folders for our purposes."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_file_attributes", 0) & REPARSE_POINT:
        tag = getattr(st, "st_reparse_tag", None)
        return tag is None or tag in (IO_REPARSE_TAG_SYMLINK, IO_REPARSE_TAG_MOUNT_POINT)
    return False


_BAD_PART = re.compile(r'[\x00]' + (r'|[<>:"|?*\\]' if IS_WINDOWS else ""))


# OZ-009
def valid_rel(rel: str) -> bool:
    if not isinstance(rel, str) or not rel or rel.startswith("/"):
        return False
    for part in rel.split("/"):
        if part in ("", ".", "..") or _BAD_PART.search(part):
            return False
    return True


# ---------------------------------------------------------------------- models
Entry = Dict[str, object]   # {"h": sha, "s": size, "m": mtime_ns, "c": ctime_ns, "x": bool} | {"l": link}


@dataclass
class Snapshot:
    files: Dict[str, Entry] = field(default_factory=dict)
    untracked: List[str] = field(default_factory=list)   # too big / unreadable; "dir/" = whole folder
    dirs: List[str] = field(default_factory=list)        # every folder seen (to keep empty ones)
    t: int = 0                                           # scan start (ns), for the stat cache
    warnings: List[str] = field(default_factory=list)

    def skipper(self) -> Callable[[str], bool]:
        return make_skipper(self.untracked)


def make_skipper(untracked: Iterable[str]) -> Callable[[str], bool]:
    exact = set()
    prefixes = []
    for u in untracked:
        if u.endswith("/"):
            prefixes.append(u)
        else:
            exact.add(u)

    def skip(p: str) -> bool:
        return p in exact or any(p.startswith(pre) for pre in prefixes)
    return skip


@dataclass
class Checkpoint:
    id: str
    name: str
    time_ns: int
    label: str
    source: str
    stats: Dict[str, int]
    repo: "Repo"
    _snapshot: Optional[Snapshot] = None

    @property
    def snapshot(self) -> Snapshot:
        if self._snapshot is None:
            try:
                data = _read_json(self.repo._manifest_path(self.name))
            except FileNotFoundError:
                raise UndoAIError("checkpoint %s was removed (by 'gc' or another process)" % self.id)
            files = {k: v for k, v in data.get("files", {}).items() if valid_rel(k) and isinstance(v, dict)}
            self._snapshot = Snapshot(files=files, untracked=list(data.get("untracked", [])),
                                      dirs=list(data.get("dirs", [])), t=int(data.get("t", 0)))
        return self._snapshot

    @property
    def when(self) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.time_ns / 1e9))


@dataclass
class Change:
    path: str
    kind: str            # "A" added, "M" modified, "D" deleted, "T" mode change
    old: Optional[Entry]
    new: Optional[Entry]


def same_entry(a: Optional[Entry], b: Optional[Entry]) -> bool:
    if a is None or b is None:
        return a is b
    return a.get("h") == b.get("h") and a.get("l") == b.get("l") and bool(a.get("x")) == bool(b.get("x"))


# OZ-003
def compare(old: Snapshot, new: Snapshot) -> List[Change]:
    """Changes needed to go from ``old`` to ``new``. Untracked paths on either side are skipped."""
    s1, s2 = old.skipper(), new.skipper()
    out: List[Change] = []
    for p in sorted(set(old.files) | set(new.files)):
        if s1(p) or s2(p):
            continue
        a, b = old.files.get(p), new.files.get(p)
        if same_entry(a, b):
            continue
        if a is None:
            kind = "A"
        elif b is None:
            kind = "D"
        elif a.get("h") == b.get("h") and a.get("l") == b.get("l"):
            kind = "T"
        else:
            kind = "M"
        out.append(Change(p, kind, a, b))
    return out


def filter_paths(changes: List[Change], paths: Optional[List[str]]) -> List[Change]:
    if not paths:
        return changes
    keys = [path_key(p.strip("/")) for p in paths]
    out = []
    for ch in changes:
        k = path_key(ch.path)
        if any(p in ("", ".") or k == p or k.startswith(p + "/") for p in keys):
            out.append(ch)
    return out


# ------------------------------------------------------------------------ repo
# OZ-001 OZ-004
class Repo:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.dir = os.path.join(self.root, STORE_DIR)

    # ---- discovery / setup
    @classmethod
    def find(cls, start: Optional[str] = None) -> "Repo":
        cur = os.path.abspath(start or os.getcwd())
        while True:
            if os.path.isdir(os.path.join(cur, STORE_DIR, "objects")):
                return cls(cur)
            parent = os.path.dirname(cur)
            if parent == cur:
                raise UndoAIError(
                    "not inside an undo-ai project (no %s folder found).\n"
                    "Run 'undo-ai init' in your project folder first." % STORE_DIR)
            cur = parent

    def exists(self) -> bool:
        return os.path.isdir(os.path.join(self.dir, "objects"))

    # OZ-001
    def init(self) -> bool:
        """Create the store. Returns False if it already existed (idempotent)."""
        existed = self.exists()
        for sub in ("objects", "manifests", "checkpoints", "reports"):
            os.makedirs(os.path.join(self.dir, sub), exist_ok=True)
        if not os.path.exists(self._config_path()):
            _write_json(self._config_path(), DEFAULT_CONFIG)
        readme = os.path.join(self.dir, "README.txt")
        if not os.path.exists(readme):
            _atomic_write(readme, b"This folder is managed by undo-ai (https://github.com/atg06/undo-ai).\n"
                                  b"It holds snapshots of this project so AI-agent changes can be undone.\n"
                                  b"Delete it to remove all undo history.\n")
        gi = os.path.join(self.dir, ".gitignore")       # keep the store out of git
        if not os.path.exists(gi):
            _atomic_write(gi, b"*\n")
        return not existed

    # ---- config / state
    def _config_path(self) -> str:
        return os.path.join(self.dir, "config.json")

    @property
    def config(self) -> dict:
        cfg = dict(DEFAULT_CONFIG)
        try:
            data = _read_json(self._config_path())
            if isinstance(data, dict):
                cfg.update(data)
        except (OSError, ValueError):
            pass
        return cfg

    def set_config(self, key: str, value) -> None:
        cfg = self.config
        cfg[key] = value
        _write_json(self._config_path(), cfg)

    def state(self) -> dict:
        try:
            data = _read_json(os.path.join(self.dir, "state.json"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def set_state(self, **kw) -> None:
        st = self.state()
        st.update(kw)
        _write_json(os.path.join(self.dir, "state.json"), st)

    # ---- objects
    def _obj_path(self, h: str) -> str:
        return os.path.join(self.dir, "objects", h[:2], h[2:])

    def touch_object(self, h: str) -> bool:
        """True if the object exists; refreshes its mtime so a concurrent gc keeps it."""
        try:
            os.utime(self._obj_path(h))
            return True
        except OSError:
            return False

    # OZ-001
    def put_object(self, data: bytes) -> str:
        h = hashlib.sha256(data).hexdigest()
        if not self.touch_object(h):
            p = self._obj_path(h)
            try:
                _atomic_write(p, zlib.compress(data, 6))
            except PermissionError:
                if not os.path.exists(p):    # someone else wrote the same object meanwhile = fine
                    raise
        return h

    def get_object(self, h: str) -> bytes:
        try:
            with open(self._obj_path(h), "rb") as fh:
                data = zlib.decompress(fh.read())
        except FileNotFoundError:
            raise UndoAIError("snapshot data for %s is missing (store damaged?)" % h[:12])
        except zlib.error:
            raise UndoAIError("snapshot data for %s is corrupted" % h[:12])
        if hashlib.sha256(data).hexdigest() != h:
            raise UndoAIError("snapshot data for %s is corrupted" % h[:12])
        return data

    def entry_bytes(self, entry: Optional[Entry]) -> Optional[bytes]:
        if entry is None:
            return None
        if "l" in entry:
            return ("symlink -> %s\n" % entry["l"]).encode("utf-8", "replace")
        return self.get_object(str(entry["h"]))

    # ---- scanning
    def max_bytes(self) -> int:
        try:
            return max(0, int(float(self.config.get("max_file_mb", 50)) * 1024 * 1024))
        except (TypeError, ValueError):
            return 50 * 1024 * 1024

    def ignorer(self) -> Tuple[Ignorer, tuple]:
        cfg = self.config
        ig = Ignorer.default(cfg.get("extra_ignore") or [])
        files = IGNORE_FILES if cfg.get("respect_gitignore", True) else (".undoaiignore",)
        return ig, files

    # OZ-002 OZ-009
    def snapshot_ignorer(self, snap: Snapshot) -> Callable[[str], bool]:
        """Ignore test built from the ignore files *as they were in* ``snap``."""
        ig, files = self.ignorer()
        names = [p for p in snap.files if p.rsplit("/", 1)[-1] in files and "h" in snap.files[p]]
        names.sort(key=lambda p: (p.count("/"), files.index(p.rsplit("/", 1)[-1])))
        for p in names:
            try:
                text = self.get_object(str(snap.files[p]["h"])).decode("utf-8", "replace")
            except UndoAIError:
                continue
            ig.add_text(text, p.rsplit("/", 1)[0] if "/" in p else "")

        def ignored(rel: str) -> bool:
            parts = rel.split("/")
            for i in range(1, len(parts)):
                if ig.is_ignored("/".join(parts[:i]), True):
                    return True
            return ig.is_ignored(rel, False)
        return ignored

    def _read_file(self, path: str, max_bytes: int) -> Optional[bytes]:
        with open(path, "rb") as fh:
            data = fh.read(max_bytes + 1)
        return None if len(data) > max_bytes else data

    def scan(self, store: bool = False, cache: Optional[Snapshot] = None) -> Snapshot:
        """Walk the working tree. With ``store=True`` file contents are saved as objects."""
        max_bytes = self.max_bytes()
        if cache is None:
            latest = self.latest()
            try:
                cache = latest.snapshot if latest else Snapshot()
            except UndoAIError:
                cache = Snapshot()
        trust_before = cache.t - RACY_NS
        ig, ignore_files = self.ignorer()
        snap = Snapshot(t=time.time_ns())
        stack = [""]
        while stack:
            rel_dir = stack.pop()
            ig.load_dir(self.root, rel_dir, ignore_files)
            absdir = os.path.join(self.root, *rel_dir.split("/")) if rel_dir else self.root
            try:
                with os.scandir(absdir) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError as exc:
                if not rel_dir:
                    raise UndoAIError("cannot read project folder: %s" % (exc.strerror or exc))
                snap.untracked.append(rel_dir + "/")
                snap.warnings.append("cannot read folder %s (%s); it is left alone" % (rel_dir, exc.strerror or exc))
                continue
            if rel_dir:
                snap.dirs.append(rel_dir)
            for e in entries:
                rel = rel_dir + "/" + e.name if rel_dir else e.name
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_link = _is_link_like(st)
                is_dir = (not is_link) and stat.S_ISDIR(st.st_mode)
                if ig.is_ignored(rel, is_dir):
                    continue
                if is_link:
                    try:
                        entry = {"l": os.readlink(e.path)}
                        if stat.S_ISDIR(st.st_mode) or (IS_WINDOWS and os.path.isdir(e.path)):
                            entry["d"] = True
                        snap.files[rel] = entry
                    except (OSError, ValueError):
                        snap.untracked.append(rel + "/" if stat.S_ISDIR(st.st_mode) else rel)
                        snap.warnings.append("cannot read link %s; undo leaves it alone" % rel)
                    continue
                if is_dir:
                    stack.append(rel)
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if st.st_size > max_bytes:
                    snap.untracked.append(rel)
                    snap.warnings.append("skipped %s (%.1f MB > max_file_mb); undo leaves it alone"
                                         % (rel, st.st_size / 1048576))
                    continue
                execbit = (not IS_WINDOWS) and bool(st.st_mode & 0o111)
                ctime = 0 if IS_WINDOWS else st.st_ctime_ns
                prev = cache.files.get(rel)
                h = None
                if (prev and "h" in prev and prev.get("s") == st.st_size and prev.get("m") == st.st_mtime_ns
                        and (IS_WINDOWS or prev.get("c") == ctime) and st.st_mtime_ns < trust_before
                        and (not store or self.touch_object(str(prev["h"])))):
                    h = prev["h"]
                    size = st.st_size
                if h is None:
                    try:
                        data = self._read_file(e.path, max_bytes)
                    except OSError as exc:
                        snap.untracked.append(rel)
                        snap.warnings.append("cannot read %s (%s); undo leaves it alone" % (rel, exc.strerror or exc))
                        continue
                    if data is None:
                        snap.untracked.append(rel)
                        snap.warnings.append("skipped %s (grew past max_file_mb)" % rel)
                        continue
                    h = self.put_object(data) if store else hashlib.sha256(data).hexdigest()
                    size = len(data)
                snap.files[rel] = {"h": h, "s": size, "m": st.st_mtime_ns, "c": ctime, "x": execbit}
        snap.untracked.sort()
        snap.dirs.sort()
        return snap

    # ---- checkpoints
    def _manifest_path(self, name: str) -> str:
        return os.path.join(self.dir, "manifests", name + ".json")

    def _meta_path(self, name: str) -> str:
        return os.path.join(self.dir, "checkpoints", name + ".json")

    def checkpoints(self) -> List[Checkpoint]:
        d = os.path.join(self.dir, "checkpoints")
        out = []
        try:
            names = sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json") and not n.startswith("."))
        except OSError:
            return []
        for name in names:
            try:
                m = _read_json(self._meta_path(name))
                if not os.path.exists(self._manifest_path(name)):
                    continue
                out.append(Checkpoint(id=str(m["id"]), name=name, time_ns=int(m["time_ns"]),
                                      label=str(m.get("label", "")), source=str(m.get("source", "manual")),
                                      stats=dict(m.get("stats", {})), repo=self))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        out.sort(key=lambda c: (c.time_ns, c.name))
        return out

    def latest(self) -> Optional[Checkpoint]:
        cps = self.checkpoints()
        return cps[-1] if cps else None

    def by_id(self, cid: Optional[str]) -> Optional[Checkpoint]:
        if not cid:
            return None
        for c in self.checkpoints():
            if c.id == cid:
                return c
        return None

    def resolve(self, ref: Optional[str]) -> Checkpoint:
        cps = self.checkpoints()
        if not cps:
            raise UndoAIError("no checkpoints yet. Run 'undo-ai snap' first.")
        if ref is None or ref in ("@", "latest", "last", "HEAD"):
            return cps[-1]
        m = re.fullmatch(r"(?:@|HEAD)?~(\d+)", ref)
        if m:
            n = int(m.group(1))
            if n >= len(cps):
                raise UndoAIError("only %d checkpoints exist; %s is too far back" % (len(cps), ref))
            return cps[-1 - n]
        hits = [c for c in cps if c.id.startswith(ref.lower())] if re.fullmatch(r"[0-9a-fA-F]+", ref) else []
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise UndoAIError("checkpoint id '%s' is ambiguous; use more characters" % ref)
        raise UndoAIError("unknown checkpoint '%s' (see 'undo-ai log')" % ref)

    def ref_name(self, cp: Checkpoint) -> str:
        cps = self.checkpoints()
        for i, c in enumerate(reversed(cps)):
            if c.name == cp.name:
                return "@" if i == 0 else "@~%d" % i
        return cp.id

    # OZ-001
    def save_checkpoint(self, snap: Snapshot, label: str = "", source: str = "manual",
                        allow_empty: bool = False, auto_gc: bool = True) -> Tuple[Checkpoint, bool]:
        """Persist ``snap`` (objects must already be stored). Returns (checkpoint, created)."""
        latest = self.latest()
        base = Snapshot()
        if latest is not None:
            try:
                base = latest.snapshot
            except UndoAIError:
                latest = None
        if latest is not None and not allow_empty:
            if not compare(base, snap) and set(base.untracked) == set(snap.untracked):
                return latest, False
        changes = compare(base, snap)
        stats = {"files": len(snap.files)}
        for c in changes:
            stats[c.kind] = stats.get(c.kind, 0) + 1
        now = time.time_ns()
        if latest is not None and now <= latest.time_ns:      # coarse clocks (Windows ~15 ms)
            now = latest.time_ns + 1
        cid = secrets.token_hex(4)
        name = "%020d-%s" % (now, cid)
        _write_json(self._manifest_path(name), {"v": FORMAT_VERSION, "t": snap.t, "files": snap.files,
                                                "untracked": snap.untracked, "dirs": snap.dirs})
        meta = {"v": FORMAT_VERSION, "id": cid, "time_ns": now, "label": label[:500], "source": source, "stats": stats}
        _write_json(self._meta_path(name), meta)     # commit marker, written last
        cp = Checkpoint(id=cid, name=name, time_ns=now, label=meta["label"], source=source, stats=stats, repo=self)
        cp._snapshot = snap
        keep = self._keep()
        if auto_gc and keep and len(self.checkpoints()) > keep + 20:
            try:
                self.gc(keep)
            except OSError:
                pass
        return cp, True

    def _keep(self) -> int:
        try:
            return max(1, int(self.config.get("keep", 300) or 300))
        except (TypeError, ValueError):
            return 300

    # OZ-001
    def snap(self, label: str = "", source: str = "manual", allow_empty: bool = False):
        snap = self.scan(store=True)
        cp, created = self.save_checkpoint(snap, label, source, allow_empty)
        return cp, created, snap

    # ---- restore
    # OZ-004
    def plan_restore(self, target: Checkpoint, current: Snapshot, paths: Optional[List[str]] = None,
                     exact: Optional[Set[str]] = None):
        """Changes to bring ``current`` to ``target``, minus files the target's own rules ignored.

        ``exact``: paths that must follow the target even if its rules ignore
        them (used by redo to remove files that the undo itself created).
        """
        changes = filter_paths(compare(current, target.snapshot), paths)
        target_ignored = self.snapshot_ignorer(target.snapshot)
        exact = exact or set()

        def keep(c):
            return c.new is None and c.path not in exact and target_ignored(c.path)
        kept = [c for c in changes if keep(c)]
        changes = [c for c in changes if not keep(c)]
        return changes, kept

    # OZ-004 OZ-009
    def restore(self, target: Checkpoint, paths: Optional[List[str]] = None, dry_run: bool = False,
                label: Optional[str] = None, exact: Optional[Set[str]] = None,
                undone: Optional[Snapshot] = None, landed: Optional[Snapshot] = None) -> dict:
        """Make the working tree match ``target`` (optionally only for ``paths``).

        The current state, including any ignored file that is about to be
        overwritten, is checkpointed first, so every restore can be reverted.
        Each file is re-checked right before it is changed; files that changed
        since the scan are left alone and reported.
        """
        current = self.scan(store=not dry_run)
        changes, kept = self.plan_restore(target, current, paths, exact)
        result = {"changes": changes, "kept": kept, "errors": [], "safety": None, "dry_run": dry_run,
                  "skipped": list(current.untracked)}
        # OZ-004: redo must also delete files the undo wrote that are ignored in the redo tree
        # (not tracked by this scan); only if their content is still what the undo wrote.
        if exact and undone is not None:
            known = {path_key(c.path) for c in changes}
            for path in sorted(exact):
                old = undone.files.get(path)
                if (old is None or path in current.files or path in target.snapshot.files
                        or path_key(path) in known or (landed is not None and path in landed.files) or not filter_paths([Change(path, "D", old, None)], paths)):
                    continue
                try:
                    p = self._abs(path)
                    if not os.path.lexists(p):
                        continue
                    if not self._unchanged(p, old, self.max_bytes()):
                        result["errors"].append((path, "changed since the undo; left untouched"))
                        continue
                except (OSError, UndoAIError):
                    continue
                changes.append(Change(path, "D", old, None))
                if not dry_run:
                    try:
                        data = self._read_file(p, self.max_bytes())
                    except OSError:
                        data = None
                    if data is None:
                        result["errors"].append((path, "could not be backed up; left untouched"))
                        continue
                    current.files[path] = dict(old)     # content equals the undo's entry; now backed up
                    self.put_object(data)
        if dry_run or not changes:
            return result
        max_bytes = self.max_bytes()
        # back up on-disk files that the scan did not track (ignored now) but restore will overwrite
        deleted_keys = {path_key(c.path) for c in changes if c.new is None}
        for c in changes:
            if c.old is None and c.new is not None:
                if CASE_INSENSITIVE and path_key(c.path) in deleted_keys:
                    continue          # case-only rename: the "existing" file is the one being deleted
                try:
                    p = self._abs(c.path)
                    st = os.lstat(p)
                except (OSError, UndoAIError):
                    continue          # nothing of ours on disk there (or behind a link): nothing to back up
                if stat.S_ISREG(st.st_mode):
                    try:
                        data = self._read_file(p, max_bytes)
                    except OSError:
                        data = None
                    if data is None:
                        result["errors"].append((c.path, "an untracked file is in the way; left untouched"))
                        continue
                    entry = {"h": self.put_object(data), "s": len(data), "m": st.st_mtime_ns,
                             "c": 0 if IS_WINDOWS else st.st_ctime_ns, "x": (not IS_WINDOWS) and bool(st.st_mode & 0o111)}
                    current.files[c.path] = entry
                    c.old = entry
        blocked = {p for p, _ in result["errors"]}
        changes = [c for c in changes if c.path not in blocked]
        safety, _ = self.save_checkpoint(current, label or ("before restoring %s" % target.id), source="undo",
                                         auto_gc=False)
        result["safety"] = safety
        result["changes"] = changes
        keep_dirs = set(target.snapshot.dirs)
        touched_dirs = set()
        for c in [c for c in changes if c.new is None]:
            try:
                p = self._abs(c.path)
                if not self._unchanged(p, c.old, max_bytes):
                    result["errors"].append((c.path, "changed while undoing; left untouched"))
                    continue
                self._remove(p)
                touched_dirs.add(os.path.dirname(p))
            except (OSError, UndoAIError) as exc:
                result["errors"].append((c.path, _err(exc)))
        self._prune_dirs(touched_dirs, keep_dirs)
        for c in [c for c in changes if c.new is not None]:
            try:
                p = self._abs(c.path)
                if c.old is not None and not self._unchanged(p, c.old, max_bytes):
                    result["errors"].append((c.path, "changed while undoing; left untouched"))
                    continue
                if c.old is None and os.path.lexists(p) and not os.path.isdir(p):
                    result["errors"].append((c.path, "a new file appeared while undoing; left untouched"))
                    continue
                self._write_entry(p, c.new)
            except (OSError, UndoAIError) as exc:
                result["errors"].append((c.path, _err(exc)))
        # record exactly where we landed (includes files this restore did not touch)
        landed, _ = self.save_checkpoint(self.scan(store=True), "after restoring %s" % target.id,
                                         source="undo", auto_gc=False)
        result["landed"] = landed
        return result

    # OZ-011
    def write_content(self, rel: str, data: bytes, label: str = "") -> dict:
        """Write ``data`` to the single project file ``rel`` (used by hunk undo and the UI).

        Same guarantees as ``restore``: the current state is checkpointed first (safety),
        paths and links go through ``_abs``, the file is re-verified right before it is
        replaced, and the tree after the write is checkpointed ("landed").
        Ignored files, files over ``max_file_mb``, links and folders are refused with
        ``UndoAIError`` before anything is touched.
        Returns ``{"safety": Checkpoint, "landed": Checkpoint|None, "errors": [(path, msg)]}``.
        """
        if not isinstance(data, (bytes, bytearray)):
            raise UndoAIError("write_content needs bytes")
        data = bytes(data)
        p = self._abs(rel)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            st = None
        if st is not None and (_is_link_like(st) or not stat.S_ISREG(st.st_mode)):
            raise UndoAIError("refusing to write %s: it is a link or not a regular file" % rel)
        max_bytes = self.max_bytes()
        if len(data) > max_bytes:
            raise UndoAIError("refusing to write %s: larger than max_file_mb" % rel)
        current = self.scan(store=True)
        if self.snapshot_ignorer(current)(rel):
            raise UndoAIError("refusing to write %s: ignored by undo-ai" % rel)
        if rel in current.untracked:
            raise UndoAIError("refusing to write %s: too large or unreadable" % rel)
        safety, _ = self.save_checkpoint(current, label or ("before writing %s" % rel), source="undo", auto_gc=False)
        result = {"safety": safety, "landed": None, "errors": []}
        old = current.files.get(rel)
        try:
            if not self._unchanged(p, old, max_bytes):
                result["errors"].append((rel, "changed while undoing; left untouched"))
                return result
            entry = {"h": self.put_object(data), "s": len(data), "m": 0, "c": 0,
                     "x": bool(old and old.get("x"))}
            self._write_entry(p, entry)
        except (OSError, UndoAIError) as exc:
            result["errors"].append((rel, _err(exc)))
            return result
        result["landed"], _ = self.save_checkpoint(self.scan(store=True), "after: " + (label or rel),
                                                   source="undo", auto_gc=False)
        return result

    def _unchanged(self, p: str, entry: Optional[Entry], max_bytes: int) -> bool:
        """True if the file at ``p`` still has the content recorded in ``entry``."""
        if entry is None:
            return not os.path.lexists(p)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return False
        if "l" in entry:
            try:
                return _is_link_like(st) and os.readlink(p) == entry["l"]
            except OSError:
                return False
        if not stat.S_ISREG(st.st_mode):
            return False
        data = self._read_file(p, max_bytes)
        return data is not None and hashlib.sha256(data).hexdigest() == entry.get("h")

    # OZ-009
    def _abs(self, rel: str) -> str:
        """Absolute path for a project path; refuses escapes and writing through links."""
        if not valid_rel(rel):
            raise UndoAIError("refusing to touch path outside project: %s" % rel)
        p = os.path.normpath(os.path.join(self.root, *rel.split("/")))
        try:
            inside = p != self.root and os.path.commonpath([p, self.root]) == self.root
        except ValueError:
            inside = False
        if not inside:
            raise UndoAIError("refusing to touch path outside project: %s" % rel)
        cur = self.root
        for part in rel.split("/")[:-1]:
            cur = os.path.join(cur, part)
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                break
            if _is_link_like(st):
                raise UndoAIError("refusing to write through a link (%s is a link)" % os.path.relpath(cur, self.root))
        return p

    def _remove(self, p: str) -> None:
        st = os.lstat(p)
        if _is_link_like(st) and stat.S_ISDIR(st.st_mode):
            os.rmdir(p)                 # directory junction/symlink on Windows: removes the link only
            return
        try:
            os.unlink(p)
        except PermissionError:
            if not _is_readonly(p):
                raise
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
            os.unlink(p)

    def _write_entry(self, p: str, entry: Entry) -> None:
        parent = os.path.dirname(p)
        if os.path.isdir(p) and not os.path.islink(p) and not self._remove_empty_tree(p):
            raise UndoAIError("a folder with files in it is in the way; move it and run the same command again")
        os.makedirs(parent, exist_ok=True)
        if "l" in entry:
            if os.path.lexists(p):
                self._remove(p)
            os.symlink(str(entry["l"]), p, target_is_directory=bool(entry.get("d")))
            return
        data = self.get_object(str(entry["h"]))
        tmp = _tmp_name(parent)
        try:
            with open(tmp, "wb") as fh:
                fh.write(data)
            if not IS_WINDOWS:
                try:
                    old = os.stat(p).st_mode & 0o777
                    mode = (old | ((old & 0o444) >> 2)) if entry.get("x") else (old & ~0o111)
                except OSError:
                    umask = os.umask(0)
                    os.umask(umask)
                    mode = (0o777 if entry.get("x") else 0o666) & ~umask
                os.chmod(tmp, mode)
            if os.path.islink(p):
                os.unlink(p)
            _replace(tmp, p)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _remove_empty_tree(p: str) -> bool:
        """Remove ``p`` if it contains nothing but empty folders. Never removes files or links."""
        order = []
        stack = [p]
        while stack:
            d = stack.pop()
            order.append(d)
            try:
                with os.scandir(d) as it:
                    for e in it:
                        st = e.stat(follow_symlinks=False)
                        if _is_link_like(st) or not stat.S_ISDIR(st.st_mode):
                            return False
                        stack.append(e.path)
            except OSError:
                return False
        for d in reversed(order):
            try:
                os.rmdir(d)
            except OSError:
                return False
        return True

    def _prune_dirs(self, dirs, keep_rel: Set[str]) -> None:
        for d in sorted(dirs, key=len, reverse=True):
            cur = d
            while cur != self.root and os.path.commonpath([cur, self.root]) == self.root:
                rel = os.path.relpath(cur, self.root).replace(os.sep, "/")
                if rel in keep_rel:
                    break
                try:
                    os.rmdir(cur)          # only succeeds when empty
                except OSError:
                    break
                cur = os.path.dirname(cur)

    # ---- maintenance
    def protected_ids(self) -> Set[str]:
        ids = set()
        for e in self.state().get("undone", []) or []:
            if isinstance(e, dict):
                ids.update(str(v) for k, v in e.items() if k in ("safety", "to", "landed") and v)
        return ids

    # OZ-001 OZ-010
    def gc(self, keep: Optional[int] = None) -> dict:
        keep = max(1, int(keep if keep is not None else self._keep()))
        cps = self.checkpoints()
        protect = self.protected_ids()
        doomed = [c for c in cps[:-keep] if c.id not in protect] if len(cps) > keep else []
        for c in doomed:
            for p in (self._meta_path(c.name), self._manifest_path(c.name)):
                try:
                    os.unlink(p)
                except OSError:
                    pass
        cutoff = time.time() - GC_GRACE_SECONDS
        live: Set[str] = set()
        mdir = os.path.join(self.dir, "manifests")
        live_names = {c.name for c in self.checkpoints()}
        for n in os.listdir(mdir):
            if not n.endswith(".json") or n.startswith("."):
                continue
            fp = os.path.join(mdir, n)
            if n[:-5] not in live_names:
                try:
                    if os.path.getmtime(fp) < cutoff:
                        os.unlink(fp)       # orphan from a crash
                        continue
                except OSError:
                    continue
            try:
                for e in _read_json(fp).get("files", {}).values():
                    if isinstance(e, dict) and "h" in e:
                        live.add(e["h"])
            except (OSError, ValueError):
                pass
        removed = freed = 0
        odir = os.path.join(self.dir, "objects")
        for sub in os.listdir(odir):
            sp = os.path.join(odir, sub)
            if not os.path.isdir(sp):
                continue
            for n in os.listdir(sp):
                fp = os.path.join(sp, n)
                if sub + n in live:
                    continue
                try:
                    st = os.stat(fp)
                    if st.st_mtime < cutoff:
                        os.unlink(fp)
                        removed += 1
                        freed += st.st_size
                except OSError:
                    pass
            try:
                os.rmdir(sp)
            except OSError:
                pass
        return {"checkpoints_removed": len(doomed), "objects_removed": removed, "bytes_freed": freed}

    def disk_usage(self) -> int:
        total = 0
        for dp, _dn, fn in os.walk(self.dir):
            for n in fn:
                try:
                    total += os.path.getsize(os.path.join(dp, n))
                except OSError:
                    pass
        return total

    def to_rel(self, user_path: str) -> str:
        """Convert a path typed by the user (relative to cwd) to a project path."""
        ap = os.path.abspath(user_path)
        try:
            rel = os.path.relpath(ap, self.root)
        except ValueError:
            raise UndoAIError("%s is not inside the project" % user_path)
        if rel == ".":
            return ""
        if rel == ".." or rel.startswith(".." + os.sep):
            raise UndoAIError("%s is not inside the project" % user_path)
        return rel.replace(os.sep, "/")


def _err(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return "permission denied (open in another program?)"
    return str(getattr(exc, "strerror", None) or exc)
