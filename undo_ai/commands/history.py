"""``undo-ai timeline`` and ``undo-ai grep`` (OZ-016)."""
from __future__ import annotations

from .. import cli
from ..history import grep, timeline
from ..store import UndoAIError


def _when(time_ns) -> str:
    import time
    return "working tree" if time_ns is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time_ns / 1e9))


# OZ-016
def cmd_timeline(args) -> int:
    repo = cli.repo_here(args)
    rel = repo.to_rel(args.path)
    if not rel:
        raise UndoAIError("give a file, not the project folder")
    current = repo.scan(store=False)
    rows = timeline(repo, rel, current.files, lambda r: cli.working_bytes(repo, r))
    if args.json:
        cli.emit_json({"path": rel, "events": [
            {"ref": r["ref"], "id": r["id"], "time": cli._iso(r["time_ns"]) if r["time_ns"] else None,
             "source": r["source"], "label": r["label"], "kind": r["kind"],
             "added": r["added"], "removed": r["removed"]} for r in rows]})
        return 0
    if not rows:
        cli.out("%s: never seen in any checkpoint." % rel)
        return 0
    for r in rows:
        stat = "" if r["added"] is None else "+%d -%d" % (r["added"], r["removed"])
        cli.out("%s  %s  %s  %s  %s  %s  %s" % (
            cli.c(r["ref"].ljust(7), "cyan"), cli.c((r["id"] or "-").ljust(8), "dim"), _when(r["time_ns"]).ljust(19),
            (r["source"] or "-").ljust(8), cli.c(r["kind"], cli.KIND_COLOR.get(r["kind"], "yellow"), "bold"),
            stat.ljust(10), r["label"]))
    return 0


# OZ-016
def cmd_grep(args) -> int:
    repo = cli.repo_here(args)
    paths = [repo.to_rel(p) for p in args.paths]
    current = repo.scan(store=False)
    res = grep(repo, args.pattern, paths, ignore_case=args.ignore_case, regex=args.regex,
               working=current.files, read_working=lambda r: cli.working_bytes(repo, r))
    if args.json:
        def who(w):
            return {"ref": w["ref"], "id": w["id"], "time": cli._iso(w["time_ns"]) if w["time_ns"] else None}
        cli.emit_json({"pattern": args.pattern, "checkpoints": res.checkpoints, "versions_read": res.versions_read,
                       "skipped_binary": res.skipped_binary,
                       "matches": [{"path": m["path"], "line": m["line"], "first_seen": who(m["first_seen"]),
                                    "last_seen": who(m["last_seen"]), "in_tree": m["in_tree"]}
                                   for m in res.matches]})
        return 0
    if not res.matches:
        cli.out("No match for %r in %d checkpoint%s or the working tree." % (
            args.pattern, res.checkpoints, "" if res.checkpoints == 1 else "s"))
        return 1
    last_path = None
    for m in res.matches:
        if m["path"] != last_path:
            cli.out(cli.c(m["path"], "bold"))
            last_path = m["path"]
        txt = m["line"] if len(m["line"]) <= 160 else m["line"][:157] + "..."
        f, l = m["first_seen"], m["last_seen"]
        state = cli.c("in tree now", "green") if m["in_tree"] else cli.c("not in tree now", "red")
        cli.out("  %s" % txt)
        cli.out(cli.c("      first seen %s (%s)   last seen %s (%s)   " % (
            f["ref"], f["id"] or "-", l["ref"], l["id"] or "-"), "dim") + state)
    return 0


# OZ-016
def register(subparsers) -> None:
    s = subparsers.add_parser("timeline", help="how one file changed from checkpoint to checkpoint")
    s.add_argument("path")
    s.add_argument("--json", action="store_true", help="machine-readable output (schema 1)")
    s.set_defaults(fn=cmd_timeline)

    s = subparsers.add_parser("grep", help="search every stored version of your files (when did this line vanish?)")
    s.add_argument("pattern")
    s.add_argument("paths", nargs="*", metavar="PATH")
    s.add_argument("-i", "--ignore-case", action="store_true")
    s.add_argument("--regex", action="store_true", help="treat PATTERN as a regular expression")
    s.add_argument("--json", action="store_true", help="machine-readable output (schema 1)")
    s.set_defaults(fn=cmd_grep)
