"""``undo-ai undo-hunks`` (OZ-014): revert chosen hunks of one text file to an earlier checkpoint."""
from __future__ import annotations

import os
import sys

from .. import cli
from ..partial import compute, parse_selection
from ..store import UndoAIError


# OZ-014
def cmd_undo_hunks(args) -> int:
    repo = cli.repo_here(args)
    rel = repo.to_rel(args.path)
    if not rel:
        raise UndoAIError("give a file, not the project folder")
    p = repo._abs(rel)
    if os.path.islink(p) or not os.path.isfile(p):
        raise UndoAIError("%s is not a regular file" % rel)
    current = repo.scan(store=False)
    if rel not in current.files:
        raise UndoAIError("%s: not tracked by undo-ai (ignored, too large, or unreadable)" % rel)
    if args.ref:
        target = repo.resolve(args.ref)
    else:
        target = cli.implicit_undo_target(repo, current, [rel])
        if target is None:
            cli.out("Nothing to undo: %s already matches every earlier checkpoint." % rel)
            return 0
    entry = target.snapshot.files.get(rel)
    if entry is None or "l" in entry:
        raise UndoAIError("%s does not exist as a regular file in checkpoint %s" % (rel, target.id))
    with open(p, "rb") as fh:
        cur_bytes = fh.read()
    plan = compute(rel, cur_bytes, repo.entry_bytes(entry))
    if not plan.all_hunks:
        cli.out("Nothing to undo: %s already matches checkpoint %s." % (rel, cli.describe(target, repo)))
        return 0
    n = len(plan.all_hunks)
    cli.out("%d hunk%s in %s between the current file and checkpoint %s\n" % (
        n, "" if n == 1 else "s", rel, cli.describe(target, repo)))
    interactive = bool(sys.stdin and sys.stdin.isatty()) and not args.hunks
    if not interactive and not args.hunks:
        for h in plan.all_hunks:
            cli.out(cli.c("[%d]" % h.index, "cyan", "bold"))
            for ln in h.diff_lines():
                cli.out("  " + cli.diff_line(ln))
        if args.dry_run:
            return 0
        raise UndoAIError("not a terminal: choose hunks with --hunks 1,3 (or --hunks all)")
    selected = set()
    if args.hunks:
        selected = parse_selection(args.hunks, len(plan.hunks), bool(plan.bom))
        for h in plan.all_hunks:
            cli.out(cli.c("[%d]%s" % (h.index, "  <- revert" if h.index in selected else ""), "cyan", "bold"))
            for ln in h.diff_lines():
                cli.out("  " + cli.diff_line(ln))
    else:
        selected = _ask(plan)
    if args.dry_run:
        cli.out("\nWould revert hunk%s %s." % ("" if len(selected) == 1 else "s", ", ".join(map(str, sorted(selected))) or "-"))
        return 0
    if not selected:
        cli.out("No hunks selected; nothing changed.")
        return 0
    if args.hunks and not args.yes and sys.stdin and sys.stdin.isatty():
        if not cli.confirm("\nRevert %d hunk%s? (a safety checkpoint is saved first)" % (
                len(selected), "" if len(selected) == 1 else "s")):
            cli.out("Cancelled.")
            return 1
    new_bytes = plan.apply(selected)
    res = repo.write_content(rel, new_bytes, label="before undo-hunks %s" % rel)
    if res["errors"]:
        for pth, err in res["errors"]:
            cli.out(cli.c("  not written: %s: %s" % (pth, err), "red"))
        return 1
    cli.record_undo(repo, res["safety"], target, res.get("landed"), [rel], [rel])
    cli.out(cli.c("\nDone: %d of %d hunk%s reverted in %s." % (len(selected), n, "" if n == 1 else "s", rel), "green")
            + " Changed your mind? Run 'undo-ai redo'.")
    return 0


def _ask(plan) -> set:
    """git-style y/n/a/d/q prompt per hunk."""
    selected = set()
    total = len(plan.all_hunks)
    for i, h in enumerate(plan.all_hunks):
        cli.out(cli.c("[%d/%d]" % (h.index, total), "cyan", "bold"))
        for ln in h.diff_lines():
            cli.out("  " + cli.diff_line(ln))
        while True:
            try:
                ans = input("Revert this hunk? [y,n,a,d,q,?] ").strip().lower()
            except EOFError:
                ans = "q"
            if ans in ("y", "yes", "e", "evet"):
                selected.add(h.index)
            elif ans in ("n", "no", "h", "hayir", "hayır"):
                pass
            elif ans == "a":
                selected.update(x.index for x in plan.all_hunks[i:])
                return selected
            elif ans in ("d", "q"):
                return selected
            else:
                cli.out("y = revert this hunk, n = keep it, a = revert this and all later hunks, "
                        "d = keep this and all later hunks, q = quit (keeps what you chose so far)")
                continue
            break
    return selected


# OZ-014
def register(subparsers) -> None:
    s = subparsers.add_parser("undo-hunks", aliases=["uh"],
                              help="revert only some hunks of one text file (reversible with 'redo')")
    s.add_argument("path")
    s.add_argument("--from", dest="ref", metavar="REF", help="checkpoint to go back to (default: the usual undo target)")
    s.add_argument("--hunks", help="hunks to revert without asking, e.g. 1,3 or 2-4 or all")
    s.add_argument("-n", "--dry-run", action="store_true", help="only list hunks / show what would be reverted")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    s.set_defaults(fn=cmd_undo_hunks)
