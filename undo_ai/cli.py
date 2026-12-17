"""Command line interface for undo-ai."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from typing import List, Optional, Tuple

from . import __version__, hooks
from .explain import Explanation, explain, human_size
from .store import Change, Checkpoint, Repo, Snapshot, UndoAIError, compare, filter_paths

# ---------------------------------------------------------------- terminal


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)
        except Exception:
            pass


def _use_color() -> bool:
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


COLOR = False
CODES = {"red": "31", "green": "32", "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36",
         "dim": "2", "bold": "1"}
KIND_COLOR = {"A": "green", "D": "red", "M": "yellow", "T": "yellow"}


def c(text: str, *styles: str) -> str:
    if not COLOR or not styles:
        return text
    return "\033[%sm%s\033[0m" % (";".join(CODES[s] for s in styles), text)


def out(*a) -> None:
    print(*a)


def ago(time_ns: int) -> str:
    s = max(0, time.time() - time_ns / 1e9)
    if s < 60:
        return "%ds ago" % s
    if s < 3600:
        return "%d min ago" % (s // 60)
    if s < 86400:
        return "%d h ago" % (s // 3600)
    return "%d days ago" % (s // 86400)


def diff_line(line: str) -> str:
    if line.startswith(("+++", "---")):
        return c(line, "bold")
    if line.startswith("@@"):
        return c(line, "cyan")
    if line.startswith("+"):
        return c(line, "green")
    if line.startswith("-"):
        return c(line, "red")
    if line.startswith("~"):
        return c(line, "yellow")
    return line


# ---------------------------------------------------------------- helpers
def repo_here(args) -> Repo:
    return Repo.find(os.getcwd())


def describe(cp: Checkpoint, repo: Repo) -> str:
    label = (' "%s"' % cp.label) if cp.label else ""
    return "%s %s%s (%s)" % (c(repo.ref_name(cp), "cyan"), c(cp.id, "dim"), label, ago(cp.time_ns))


def working_bytes(repo: Repo, rel: str) -> Optional[bytes]:
    p = os.path.join(repo.root, *rel.split("/"))
    if os.path.islink(p):
        return ("symlink -> %s\n" % os.readlink(p)).encode("utf-8")
    try:
        with open(p, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def side_bytes(repo: Repo, cp: Optional[Checkpoint], change: Change, which: str) -> Optional[bytes]:
    entry = change.old if which == "old" else change.new
    if entry is None:
        return None
    if cp is None:      # working tree
        return working_bytes(repo, change.path)
    return repo.entry_bytes(entry)


def explain_change(repo: Repo, frm: Optional[Checkpoint], to: Optional[Checkpoint], ch: Change) -> Explanation:
    try:
        old = side_bytes(repo, frm, ch, "old")
        new = side_bytes(repo, to, ch, "new")
    except UndoAIError as exc:
        return Explanation("binary", "cannot read: %s" % exc)
    if ch.kind == "T":
        return Explanation("binary", "executable bit %s" % ("set" if (ch.new or {}).get("x") else "cleared"))
    return explain(ch.path, old, new)


REF_RE = re.compile(r"(?:@|HEAD)(?:~\d+)?|~\d+")


def split_refs_paths(repo: Repo, items: List[str]) -> Tuple[List[str], List[str]]:
    """Split arguments into checkpoint refs (max 2, first) and paths.

    ``@``, ``@~N``, ``HEAD~N`` are refs. A hex string is a ref only if it is a
    checkpoint id prefix and is not a file on disk or in the latest checkpoint.
    Prefix a path with ``./`` to force it to be read as a path.
    """
    refs, paths = [], []
    cps = None
    tracked = set()
    for it in items:
        if len(refs) < 2 and REF_RE.fullmatch(it):
            refs.append(it)
            continue
        if len(refs) < 2 and not paths and re.fullmatch(r"[0-9a-fA-F]{4,}", it) and not os.path.lexists(it):
            if cps is None:
                cps = repo.checkpoints()
                if cps:
                    try:
                        for f in cps[-1].snapshot.files:
                            tracked.add(f)
                            tracked.update("/".join(f.split("/")[:i]) for i in range(1, f.count("/") + 1))
                    except UndoAIError:
                        pass
            rel = repo.to_rel(it)
            if any(cp.id.startswith(it.lower()) for cp in cps) and rel not in tracked:
                refs.append(it)
                continue
        paths.append(repo.to_rel(it))
    return refs, paths


def changes_between(repo: Repo, refs: List[str]):
    """Returns (from_cp, to_cp_or_None, from_snap, to_snap). Default: latest checkpoint -> working tree."""
    frm = repo.resolve(refs[0] if refs else None)
    if len(refs) >= 2:
        to = repo.resolve(refs[1])
        return frm, to, frm.snapshot, to.snapshot
    return frm, None, frm.snapshot, repo.scan(store=False)


def print_changes(repo, frm, to, changes, detail_lines: int, show_summary=True) -> None:
    width = min(60, max([len(ch.path) for ch in changes] + [10]))
    for ch in changes:
        x = explain_change(repo, frm, to, ch) if show_summary else None
        summ = c(x.summary, "dim") if x else ""
        out("  %s  %s  %s" % (c(ch.kind, KIND_COLOR.get(ch.kind, "yellow"), "bold"), ch.path.ljust(width), summ))
        if x and detail_lines and x.kind in ("xlsx",) and x.lines:
            for ln in x.lines[:detail_lines]:
                out("        " + diff_line(ln))
            if len(x.lines) > detail_lines:
                out(c("        ... (%d more, see 'undo-ai diff %s')" % (len(x.lines) - detail_lines, ch.path), "dim"))


def confirm(prompt: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        raise UndoAIError("no terminal to ask for confirmation; add -y to proceed (or -n to preview)")
    try:
        ans = input(prompt + " [y/N] ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes", "e", "evet")


def _stack(repo: Repo) -> list:
    st = repo.state().get("undone", [])
    return [e for e in st if isinstance(e, dict)] if isinstance(st, list) else []


def _landed(repo: Repo, entry: dict) -> Optional[Checkpoint]:
    """The exact tree right after an undo (falls back to its target for old state files)."""
    return repo.by_id(entry.get("landed")) or repo.by_id(entry.get("to"))


# OZ-004
def _stale(repo: Repo, entry: dict) -> bool:
    """An undo entry is stale once a newer real checkpoint differs from where that undo landed."""
    landed = _landed(repo, entry)
    if landed is None or repo.by_id(entry.get("safety")) is None:
        return True
    for cp in repo.checkpoints():
        if cp.source != "undo" and cp.time_ns > landed.time_ns:
            if compare(landed.snapshot, cp.snapshot):
                return True
    return False


# OZ-011
def record_undo(repo: Repo, safety: Optional[Checkpoint], to_or_landed: Checkpoint,
                landed: Optional[Checkpoint], paths: List[str], changed: List[str]) -> None:
    """Push an undo entry so ``redo`` can revert it (used by ``undo`` and ``Repo.write_content`` callers)."""
    if safety is None:
        return
    stack = _stack(repo)
    if stack and _stale(repo, stack[-1]):
        stack = []
    stack.append({"safety": safety.id, "to": to_or_landed.id, "landed": (landed or to_or_landed).id,
                  "paths": paths, "changed": list(changed)[:20000]})
    repo.set_state(undone=stack[-50:])


# OZ-004
def implicit_undo_target(repo: Repo, current: Snapshot, paths: Optional[List[str]] = None) -> Optional[Checkpoint]:
    """'Go back one step' from the current files.

    * Right after an undo (nothing new checkpointed since): if the files were
      edited since, go back to exactly where that undo landed; otherwise keep
      walking back from the checkpoint it restored, so repeated ``undo`` walks
      through history.
    * Otherwise: the newest real checkpoint (not an undo point) that differs
      from the current files.
    """
    cps = repo.checkpoints()
    end = len(cps)
    stack = _stack(repo)
    if stack and not _stale(repo, stack[-1]):
        landed = _landed(repo, stack[-1])
        if filter_paths(compare(landed.snapshot, current), paths):
            return landed
        to = repo.by_id(stack[-1].get("to")) or landed
        end = next(i for i, cp in enumerate(cps) if cp.id == to.id)
    for cp in reversed(cps[:end]):
        if cp.source == "undo":
            continue
        if filter_paths(compare(cp.snapshot, current), paths):
            return cp
    return None


# OZ-011
JSON_SCHEMA = 1


def emit_json(obj: dict) -> None:
    """Machine-readable output: stable schema, no colour, no hints."""
    obj = dict(obj)
    out_obj = {"schema": JSON_SCHEMA}
    out_obj.update(obj)
    sys.stdout.write(json.dumps(out_obj, ensure_ascii=False) + "\n")


# OZ-011
def _iso(time_ns: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time_ns / 1e9))


# OZ-011
def _cp_json(repo: Repo, cp: Checkpoint) -> dict:
    return {"id": cp.id, "ref": repo.ref_name(cp), "label": cp.label, "source": cp.source, "time": _iso(cp.time_ns)}


# OZ-011
def _changes_json(repo: Repo, frm, to, changes) -> list:
    rows = []
    for ch in changes:
        summ = explain_change(repo, frm, to, ch).summary if len(changes) <= 300 else ""
        rows.append({"path": ch.path, "kind": ch.kind, "summary": summ})
    return rows


# OZ-001
def cmd_init(args) -> int:
    root = os.getcwd()
    home = os.path.expanduser("~")
    try:
        is_home = os.path.samefile(root, home)
    except OSError:
        is_home = os.path.normcase(os.path.realpath(root)) == os.path.normcase(os.path.realpath(home))
    if not args.force and (is_home or os.path.dirname(root) == root):
        raise UndoAIError("refusing to track %s (home or drive root). Run it inside a project folder, "
                          "or pass --force." % root)
    repo = Repo(root)
    created = repo.init()
    out(("Initialized undo-ai in %s" if created else "undo-ai already initialized in %s") % repo.dir)
    for agent in (args.agent or []):
        path, added = hooks.install(root, agent)
        out("  %s hooks: %s" % (agent, ("added " + ", ".join(added)) if added else "already installed") +
            c("  (%s)" % path, "dim"))
    cp, made, snap = repo.snap("init" if created else "manual", "init" if created else "manual")
    out("Checkpoint %s: %d files%s" % (cp.id, len(snap.files),
                                       "" if made else " (unchanged since last checkpoint)"))
    for w in snap.warnings[:10]:
        out(c("  warning: " + w, "yellow"))
    if not args.agent:
        out(c("\nTip: let your agent checkpoint automatically:\n"
              "  undo-ai hooks install claude     # Claude Code\n"
              "  undo-ai hooks install cursor     # Cursor\n"
              "  undo-ai watch                    # any other agent / app\n"
              "  undo-ai run -- <agent command>   # wrap a single CLI run", "dim"))
    return 0


# OZ-007
def _read_hook_payload() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    box = {}

    def reader():
        # raw os.read: a daemon thread stuck on a never-closed pipe must not hold
        # the buffered stdin lock, or interpreter shutdown aborts.
        try:
            fd = sys.stdin.fileno()
            chunks, total = [], 0
            while total < 16_000_000:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            box["data"] = b"".join(chunks).decode("utf-8", "replace")
        except (OSError, ValueError, AttributeError, io.UnsupportedOperation):
            try:
                box["data"] = sys.stdin.read(16_000_000)
            except Exception:
                pass

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(2.0)
    try:
        data = json.loads(box.get("data") or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


# OZ-007
def _hook_repo(payload: dict) -> Optional[Repo]:
    starts = []
    roots = payload.get("workspace_roots")
    if isinstance(roots, list):
        starts.extend(roots[:3])
    starts += [payload.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR"), os.environ.get("CURSOR_PROJECT_DIR"),
               os.getcwd()]
    for s in starts:
        if isinstance(s, str) and s and "\x00" not in s:
            try:
                if os.path.isdir(s):
                    return Repo.find(s)
            except (UndoAIError, OSError, ValueError):
                continue
    return None


# OZ-001 OZ-007 (--hook)
def cmd_snap(args) -> int:
    if args.hook:
        payload = {}
        try:
            payload = _read_hook_payload()
            repo = _hook_repo(payload)       # project not tracked -> stay silent
            if repo is not None:
                repo.snap(args.message or "", source=args.hook if args.hook != "generic" else "hook")
        except Exception as exc:      # a hook must never break the agent
            try:
                sys.stderr.write("undo-ai: %s\n" % exc)
            except Exception:
                pass
        if args.hook in ("gemini", "codex"):     # OZ-018: both parse stdout as JSON on exit 0
            sys.stdout.write("{}\n")
        if args.hook == "cursor":
            event = payload.get("hook_event_name", "") if isinstance(payload, dict) else ""
            sys.stdout.write(json.dumps({"continue": True}) if event == "beforeSubmitPrompt" else "{}")
            sys.stdout.write("\n")
        return 0
    repo = repo_here(args)
    cp, made, snap = repo.snap(args.message or "", source="manual", allow_empty=args.allow_empty)
    if made:
        st = cp.stats
        out("Checkpoint %s saved: %d files (+%d ~%d -%d)" % (c(cp.id, "cyan"), len(snap.files), st.get("A", 0),
                                                             st.get("M", 0) + st.get("T", 0), st.get("D", 0)))
    elif not args.quiet:
        out("Nothing changed since checkpoint %s; no new checkpoint needed." % c(cp.id, "cyan"))
    for w in snap.warnings[:10]:
        out(c("  warning: " + w, "yellow"))
    return 0


# OZ-003
def cmd_status(args) -> int:
    repo = repo_here(args)
    latest = repo.latest()
    if latest is None:
        if getattr(args, "json", False):      # OZ-011
            emit_json({"checkpoint": None, "changes": [], "untracked": []})
            return 0
        out("No checkpoints yet. Run 'undo-ai snap'.")
        return 0
    paths = [repo.to_rel(p) for p in args.paths]
    current = repo.scan(store=False)
    changes = filter_paths(compare(latest.snapshot, current), paths)
    if getattr(args, "json", False):          # OZ-011
        emit_json({"checkpoint": _cp_json(repo, latest), "changes": _changes_json(repo, latest, None, changes),
                   "untracked": list(current.untracked)})
        return 0
    if not changes:
        out("Clean: nothing changed since checkpoint %s." % describe(latest, repo))
        return 0
    out("%d change%s since checkpoint %s\n" % (len(changes), "" if len(changes) == 1 else "s", describe(latest, repo)))
    print_changes(repo, latest, None, changes, detail_lines=0 if args.short else 5, show_summary=len(changes) <= 300)
    for w in current.warnings[:5]:
        out(c("  warning: " + w, "yellow"))
    out(c("\nundo-ai diff       see every change\n"
          "undo-ai undo       put everything back (reversible with 'undo-ai redo')\n"
          "undo-ai report     open a visual review page", "dim"))
    return 0


# OZ-003
def cmd_log(args) -> int:
    repo = repo_here(args)
    cps = repo.checkpoints()
    if getattr(args, "json", False):          # OZ-011
        rows = list(reversed(cps))[: args.limit] if args.limit > 0 else list(reversed(cps))
        emit_json({"checkpoints": [{"ref": "@" if i == 0 else "@~%d" % i, "id": cp.id, "time": _iso(cp.time_ns),
                                    "source": cp.source, "label": cp.label, "stats": dict(cp.stats)}
                                   for i, cp in enumerate(rows)]})
        return 0
    if not cps:
        out("No checkpoints yet.")
        return 0
    shown = list(reversed(cps))[: args.limit] if args.limit > 0 else list(reversed(cps))
    for i, cp in enumerate(shown):
        ref = "@" if i == 0 else "@~%d" % i
        st = cp.stats
        delta = "+%d ~%d -%d" % (st.get("A", 0), st.get("M", 0) + st.get("T", 0), st.get("D", 0))
        out("%s  %s  %s  %s  %s  %s" % (c(ref.ljust(5), "cyan"), c(cp.id, "dim"), cp.when,
                                        cp.source.ljust(11), c(delta.ljust(13), "yellow"), cp.label))
    if args.limit > 0 and len(cps) > args.limit:
        out(c("... %d older (use -n 0 to show all)" % (len(cps) - args.limit), "dim"))
    return 0


# OZ-003
def cmd_diff(args) -> int:
    repo = repo_here(args)
    refs, paths = split_refs_paths(repo, args.items)
    frm, to, a, b = changes_between(repo, refs)
    changes = filter_paths(compare(a, b), paths)
    tname = repo.ref_name(to) if to else "working tree"
    if getattr(args, "json", False):          # OZ-011 (--json always uses the --stat shape)
        emit_json({"from": repo.ref_name(frm), "to": tname, "changes": _changes_json(repo, frm, to, changes)})
        return 0
    if not changes:
        out("No differences between %s and %s." % (repo.ref_name(frm), tname))
        return 0
    if args.stat:
        out("%s -> %s\n" % (repo.ref_name(frm), tname))
        print_changes(repo, frm, to, changes, detail_lines=0)
        return 0
    for ch in changes:
        x = explain_change(repo, frm, to, ch)
        out(c("=== %s %s  (%s)" % (ch.kind, ch.path, x.summary), "bold"))
        for ln in x.lines:
            out(diff_line(ln))
        if not x.lines and x.note:
            out(c(x.note, "dim"))
        out("")
    return 0


def _report_restore(res, verb: str) -> int:
    for p, err in res["errors"]:
        out(c("  not restored: %s: %s" % (p, err), "red"))
    ok = len({ch.path for ch in res["changes"]} - {p for p, _ in res["errors"]})   # OZ-004
    if ok > 0:
        out(c("\n%s: %d file%s restored." % (verb, ok, "" if ok == 1 else "s"), "green") +
            (" Changed your mind? Run 'undo-ai redo'." if verb == "Done" else ""))
    if res["errors"]:
        out(c("Some files were left untouched (see above). Fix that and run the same command again; "
              "it is safe to repeat.", "yellow"))
        return 1
    return 0


def _action(ch: Change) -> str:
    if ch.old is None:
        return "recreate"
    if ch.new is None:
        return "delete"
    return "revert mode" if ch.kind == "T" else "revert"


def _tracked_anywhere(repo: Repo, current: Snapshot, paths: List[str]) -> bool:
    probes = [Change(p, "M", None, None) for p in current.files]
    if filter_paths(probes, paths):
        return True
    for cp in repo.checkpoints()[-20:]:
        if filter_paths([Change(p, "M", None, None) for p in cp.snapshot.files], paths):
            return True
    return False


# OZ-014
def _undo_patch(args, refs, paths) -> int:
    if len(paths) != 1 or len(refs) > 1:
        raise UndoAIError("undo -p takes exactly one file path and at most one checkpoint: undo-ai undo -p [REF] FILE")
    from .commands.partial import cmd_undo_hunks
    return cmd_undo_hunks(argparse.Namespace(
        cwd=getattr(args, "cwd", None), path=paths[0], ref=refs[0] if refs else None,
        hunks=args.hunks, dry_run=args.dry_run, yes=args.yes))


# OZ-004
def cmd_undo(args) -> int:
    repo = repo_here(args)
    refs, paths = split_refs_paths(repo, args.items)
    if getattr(args, "patch", False):        # OZ-014: delegate to undo-hunks, no duplicated logic
        return _undo_patch(args, refs, paths)
    if getattr(args, "hunks", None):
        raise UndoAIError("--hunks only works together with -p/--patch")
    current = repo.scan(store=False)
    if paths and not _tracked_anywhere(repo, current, paths):
        raise UndoAIError("%s: not tracked by undo-ai (ignored, too large, or never existed)" % ", ".join(paths))
    if refs:
        target = repo.resolve(refs[0])
    else:
        target = implicit_undo_target(repo, current, paths)
        if target is None:
            out("Nothing to undo: the files already match every earlier checkpoint.")
            return 0
    changes, kept = repo.plan_restore(target, current, paths)
    if not changes:
        out("Nothing to undo: already matches checkpoint %s." % describe(target, repo))
        return 0
    verb = "Would restore" if args.dry_run else "Restoring"
    out("%s %d file%s to checkpoint %s\n" % (verb, len(changes), "" if len(changes) == 1 else "s",
                                            describe(target, repo)))
    for ch in changes:
        out("  %s %s" % (c(_action(ch).ljust(11), "yellow"), ch.path))
    for ch in kept:
        out(c("  %s %s  (ignored by that checkpoint, left in place)" % ("keep".ljust(11), ch.path), "dim"))
    if current.untracked:
        out(c("  %d large/unreadable item%s never touched: %s" % (
            len(current.untracked), "" if len(current.untracked) == 1 else "s",
            ", ".join(current.untracked[:3]) + (" ..." if len(current.untracked) > 3 else "")), "dim"))
    if args.dry_run:
        return 0
    if not args.yes and not confirm("\nProceed? (a safety checkpoint is saved first)"):
        out("Cancelled.")
        return 1
    res = repo.restore(target, paths=paths)        # rescans: edits made while asking are respected
    if {ch.path for ch in res["changes"]} != {ch.path for ch in changes}:
        out(c("Note: files changed while you were deciding; restored against their latest state.", "yellow"))
    record_undo(repo, res["safety"], target, res.get("landed"), paths, [ch.path for ch in res["changes"]])
    return _report_restore(res, "Done")


# OZ-004
def cmd_redo(args) -> int:
    repo = repo_here(args)
    stack = _stack(repo)
    if not stack:
        out("Nothing to redo.")
        return 0
    entry = stack.pop()
    paths = entry.get("paths") or []
    if _stale(repo, entry):
        repo.set_state(undone=[])
        raise UndoAIError("new checkpoints were made after that undo, so redo would discard them.\n"
                          "If you really want that state back: undo-ai undo %s" % entry.get("safety"))
    target = repo.by_id(entry.get("safety"))
    undone = repo.by_id(entry.get("to"))          # OZ-004: what the undo itself wrote
    landed = repo.by_id(entry.get("landed"))      # OZ-004: files tracked there were not ignored by the undo
    res = repo.restore(target, paths=paths, label="before redo", exact=set(entry.get("changed") or []),
                       undone=undone.snapshot if undone else None,
                       landed=landed.snapshot if landed else None)
    repo.set_state(undone=stack)
    if not res["changes"] and not res["errors"]:
        out("Already at the state before that undo.")
        return 0
    return _report_restore(res, "Redone")


# OZ-008
def cmd_run(args) -> int:
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise UndoAIError("usage: undo-ai run -- <command> [args...]")
    repo = repo_here(args)
    label = " ".join(cmd)[:120]
    before, _, _ = repo.snap("before: " + label, source="run")
    exe = shutil.which(cmd[0]) or cmd[0]
    out(c("undo-ai: checkpoint %s saved, running: %s" % (before.id, label), "dim"))
    try:
        proc = subprocess.Popen([exe] + cmd[1:])
    except FileNotFoundError:
        raise UndoAIError("command not found: %s" % cmd[0])
    except OSError as exc:
        raise UndoAIError("cannot run %s: %s" % (cmd[0], exc.strerror or exc))
    old = None
    try:
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)    # Ctrl+C belongs to the child
    except (ValueError, OSError):
        pass
    try:
        while True:
            try:
                code = proc.wait()
                break
            except KeyboardInterrupt:
                continue
    finally:
        if old is not None:
            signal.signal(signal.SIGINT, old)
    after, made, snap = repo.snap("after: " + label, source="run")
    changes = compare(before.snapshot, snap)
    if not changes:
        out(c("\nundo-ai: the command changed no files.", "dim"))
    else:
        out("\nundo-ai: the command changed %d file%s:" % (len(changes), "" if len(changes) == 1 else "s"))
        print_changes(repo, before, after, changes, detail_lines=3)
        out(c("\nundo it all with: undo-ai undo", "dim"))
    return code


# OZ-008
def cmd_watch(args) -> int:
    repo = repo_here(args)
    cp, made, snap = repo.snap("watch start", source="watch")
    out("Watching %s (every %.1fs, checkpoint after %.1fs of quiet). Ctrl+C to stop." %
        (repo.root, args.interval, args.settle))
    last = snap
    last_change = None
    count = 0
    try:
        while True:
            time.sleep(args.interval)
            now = repo.scan(store=False, cache=last)
            if compare(last, now):
                last, last_change = now, time.time()
                continue
            if last_change and time.time() - last_change >= args.settle:
                cp, made, snap = repo.snap("auto", source="watch")
                last, last_change = snap, None
                if made:
                    count += 1
                    st = cp.stats
                    out("%s checkpoint %s  +%d ~%d -%d" % (time.strftime("%H:%M:%S"), c(cp.id, "cyan"),
                                                          st.get("A", 0), st.get("M", 0) + st.get("T", 0),
                                                          st.get("D", 0)))
            if args.once and count:
                return 0
    except KeyboardInterrupt:
        cp, made, _ = repo.snap("watch stop", source="watch")
        out("\nStopped. %d checkpoint%s created." % (count + made, "" if count + made == 1 else "s"))
        return 0


# OZ-006
def cmd_report(args) -> int:
    from .report import render
    repo = repo_here(args)
    refs, paths = split_refs_paths(repo, args.items)
    frm, to, a, b = changes_between(repo, refs)
    changes = filter_paths(compare(a, b), paths)
    items = [(ch, explain_change(repo, frm, to, ch)) for ch in changes]
    tname = ("checkpoint %s" % repo.ref_name(to)) if to else "the current files"
    title = "What changed in %s" % os.path.basename(repo.root)
    sub = "From checkpoint %s (%s, %s%s) to %s" % (repo.ref_name(frm), frm.id, frm.when,
                                                   (', "%s"' % frm.label) if frm.label else "", tname)
    hint = "To undo all of this: undo-ai undo %s" % frm.id if not to else ""
    html_text = render(title, sub, items, hint)
    path = args.output or os.path.join(repo.dir, "reports", "report-%s.html" % time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", errors="replace") as fh:
        fh.write(html_text)
    out("Report: %s  (%d file%s)" % (path, len(items), "" if len(items) == 1 else "s"))
    if args.open:
        from pathlib import Path
        webbrowser.open(Path(path).resolve().as_uri())
    return 0


# OZ-003
def cmd_show(args) -> int:
    repo = repo_here(args)
    cp = repo.resolve(args.ref)
    rel = repo.to_rel(args.path)
    entry = cp.snapshot.files.get(rel)
    if entry is None:
        raise UndoAIError("%s does not exist in checkpoint %s" % (rel, cp.id))
    data = repo.entry_bytes(entry)
    if args.output:
        with open(args.output, "wb") as fh:
            fh.write(data)
        out("Wrote %s (%s)" % (args.output, human_size(len(data))))
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
    return 0


# OZ-007 OZ-010
def cmd_hooks(args) -> int:
    root = repo_here(args).root
    if args.action == "status":
        for agent, on in hooks.status(root).items():
            out("  %-7s %s" % (agent, c("on", "green") if on else c("off", "dim")))
        return 0
    agents = hooks.AGENTS if args.agent == "all" else [args.agent]
    for agent in agents:
        fn = hooks.install if args.action == "install" else hooks.uninstall
        path, changed = fn(root, agent)
        verb = "added" if args.action == "install" else "removed"
        if changed:
            out("%s: %s %s  %s" % (agent, verb, ", ".join(changed), c("(%s)" % path, "dim")))
        else:
            out("%s: nothing to do (%s)" % (agent, "already installed" if args.action == "install" else "not installed"))
    if args.action == "install":
        out(c("Make sure 'undo-ai' is on your PATH for the agent (try: undo-ai --version).", "dim"))
    return 0


# OZ-010
def cmd_gc(args) -> int:
    repo = repo_here(args)
    before = repo.disk_usage()
    if args.keep is not None and args.keep < 1:
        raise UndoAIError("--keep must be at least 1")
    r = repo.gc(args.keep)
    out("Removed %d checkpoint%s and %d unused object%s; store is now %s (was %s)." % (
        r["checkpoints_removed"], "" if r["checkpoints_removed"] == 1 else "s", r["objects_removed"],
        "" if r["objects_removed"] == 1 else "s", human_size(repo.disk_usage()), human_size(before)))
    return 0


def _coerce(v: str):
    try:
        return json.loads(v)
    except ValueError:
        return v


# OZ-010
def cmd_config(args) -> int:
    repo = repo_here(args)
    if args.key is None:
        out(json.dumps(repo.config, indent=2))
        return 0
    if args.value is None:
        out(json.dumps(repo.config.get(args.key)))
        return 0
    known = {"max_file_mb": (int, float), "respect_gitignore": (bool,), "keep": (int,), "extra_ignore": (list,)}
    val = _coerce(args.value)
    if args.key in known and not isinstance(val, known[args.key]):
        raise UndoAIError("%s must be %s" % (args.key, " or ".join(t.__name__ for t in known[args.key])))
    repo.set_config(args.key, val)
    out("%s = %s" % (args.key, json.dumps(val)))
    return 0


# OZ-010
def cmd_info(args) -> int:
    repo = repo_here(args)
    cps = repo.checkpoints()
    out("project      %s" % repo.root)
    out("store        %s (%s)" % (repo.dir, human_size(repo.disk_usage())))
    out("checkpoints  %d%s" % (len(cps), (" (latest %s)" % ago(cps[-1].time_ns)) if cps else ""))
    hk = hooks.status(repo.root)
    out("hooks        %s" % (", ".join(a for a, on in hk.items() if on) or "none"))
    out("version      undo-ai %s, Python %s" % (__version__, sys.version.split()[0]))
    return 0


# ---------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="undo-ai",
        description="Ctrl+Z for AI agents: checkpoint, explain and undo what an AI changed in your files.",
        epilog="Refs: @ = latest checkpoint, @~1 = the one before, or a checkpoint id from 'undo-ai log'.")
    p.add_argument("--version", action="version", version="undo-ai " + __version__)
    p.add_argument("-C", dest="dir", metavar="DIR", help="run as if started in DIR")
    sub = p.add_subparsers(dest="cmd", metavar="<command>")

    s = sub.add_parser("init", help="start tracking this folder")
    s.add_argument("--hooks", dest="agent", action="append", choices=hooks.AGENTS,
                   help="also install automatic checkpoints for an agent (repeatable)")
    s.add_argument("--force", action="store_true", help="allow home folder / drive root")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("snap", aliases=["checkpoint", "save"], help="save a checkpoint now")
    s.add_argument("-m", "--message", help="label for the checkpoint")
    s.add_argument("-q", "--quiet", action="store_true")
    s.add_argument("--allow-empty", action="store_true", help="save even if nothing changed")
    s.add_argument("--hook", nargs="?", const="generic", choices=["generic", "claude", "cursor", "gemini", "codex"],
                   help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_snap)

    s = sub.add_parser("status", aliases=["st"], help="what changed since the last checkpoint")
    s.add_argument("paths", nargs="*")
    s.add_argument("-s", "--short", action="store_true", help="no per-cell details")
    s.add_argument("--json", action="store_true", help="machine-readable output (schema 1)")      # OZ-011
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("log", help="list checkpoints")
    s.add_argument("-n", "--limit", type=int, default=20)
    s.add_argument("--json", action="store_true", help="machine-readable output (schema 1)")      # OZ-011
    s.set_defaults(fn=cmd_log)

    s = sub.add_parser("diff", help="show changes (default: last checkpoint -> now)")
    s.add_argument("items", nargs="*", metavar="REF_OR_PATH")
    s.add_argument("--stat", action="store_true", help="summary only")
    s.add_argument("--json", action="store_true", help="machine-readable --stat output (schema 1)")   # OZ-011
    s.set_defaults(fn=cmd_diff)

    s = sub.add_parser("undo", aliases=["restore"], help="restore files to a checkpoint (reversible)")
    s.add_argument("items", nargs="*", metavar="REF_OR_PATH")
    s.add_argument("-n", "--dry-run", action="store_true", help="only show what would happen")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    s.add_argument("-p", "--patch", action="store_true",
                   help="pick hunks of one text file to revert (same as undo-hunks)")      # OZ-014
    s.add_argument("--hunks", help="with -p: hunks to revert without asking, e.g. 1,3 or all")
    s.set_defaults(fn=cmd_undo)

    s = sub.add_parser("redo", help="revert the last undo")
    s.set_defaults(fn=cmd_redo)

    s = sub.add_parser("run", help="checkpoint, run a command (e.g. an agent), then summarize its changes")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("watch", help="auto-checkpoint whenever files settle (works with any agent or app)")
    s.add_argument("--interval", type=float, default=2.0)
    s.add_argument("--settle", type=float, default=3.0)
    s.add_argument("--once", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("report", help="write a visual HTML review of the changes")
    s.add_argument("items", nargs="*", metavar="REF_OR_PATH")
    s.add_argument("-o", "--output")
    s.add_argument("--open", action="store_true", help="open it in the browser")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("show", help="print a file as it was in a checkpoint")
    s.add_argument("ref")
    s.add_argument("path")
    s.add_argument("-o", "--output", help="write to a file instead of stdout")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("hooks", help="install/remove automatic checkpoints for Claude Code or Cursor")
    s.add_argument("action", choices=["install", "remove", "status"])
    s.add_argument("agent", nargs="?", default="all", choices=list(hooks.AGENTS) + ["all"])
    s.set_defaults(fn=cmd_hooks)

    s = sub.add_parser("gc", help="delete old checkpoints and free space")
    s.add_argument("--keep", type=int, default=None, help="checkpoints to keep (default: config 'keep')")
    s.set_defaults(fn=cmd_gc)

    s = sub.add_parser("config", help="show or change settings")
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("info", help="store size, checkpoints, hooks")
    s.set_defaults(fn=cmd_info)

    # OZ-011: command plugins (undo_ai/commands/*.py with register(subparsers))
    from . import commands
    commands.load_all(sub)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    global COLOR
    _setup_console()
    COLOR = _use_color()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "fn", None):
        parser.print_help()
        return 0
    try:
        if args.dir:
            try:
                os.chdir(args.dir)
            except OSError as exc:
                raise UndoAIError("cannot use -C %s: %s" % (args.dir, exc.strerror or exc))
            args.dir = None
        return int(args.fn(args) or 0)
    except UndoAIError as exc:
        print(c("undo-ai: ", "red", "bold") + str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 0
