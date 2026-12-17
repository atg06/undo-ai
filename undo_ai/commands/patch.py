"""``undo-ai export`` and ``undo-ai apply`` (OZ-017): git-compatible patches in and out."""
from __future__ import annotations

import sys

from .. import cli
from ..patch import apply_ops, export_patch, parse_patch, plan_apply
from ..store import UndoAIError, compare, filter_paths


# OZ-017
def cmd_export(args) -> int:
    repo = cli.repo_here(args)
    refs, paths = cli.split_refs_paths(repo, args.items)
    frm, to, a, b = cli.changes_between(repo, refs)
    changes = filter_paths(compare(a, b), paths)
    data, skipped = export_patch(changes,
                                 lambda ch: cli.side_bytes(repo, frm, ch, "old"),
                                 lambda ch: cli.side_bytes(repo, to, ch, "new"))
    if args.output:
        try:
            with open(args.output, "wb") as fh:
                fh.write(data)
        except OSError as exc:
            raise UndoAIError("cannot write %s: %s" % (args.output, exc.strerror or exc))
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    if skipped:
        sys.stderr.write("undo-ai: %d file%s not exported as text:\n" % (len(skipped), "" if len(skipped) == 1 else "s"))
        for p, why in skipped:
            sys.stderr.write("  %s (%s)\n" % (p, why))
    if not changes:
        sys.stderr.write("undo-ai: no differences between %s and %s\n" % (
            repo.ref_name(frm), repo.ref_name(to) if to else "the working tree"))
    elif args.output:
        cli.out("Wrote %s: %d file%s" % (args.output, len(changes) - len(skipped),
                                          "" if len(changes) - len(skipped) == 1 else "s"))
    return 0


# OZ-017
def cmd_apply(args) -> int:
    repo = cli.repo_here(args)
    if args.file == "-":
        data = sys.stdin.buffer.read()
    else:
        try:
            with open(args.file, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            raise UndoAIError("cannot read %s: %s" % (args.file, exc.strerror or exc))
    patches = parse_patch(data)
    ops, warnings = plan_apply(repo, patches, reverse=args.reverse)      # nothing is written yet
    for w in warnings:
        cli.out(cli.c("  warning: " + w, "yellow"))
    real = [o for o in ops if not o.changes_nothing]
    if not real:
        cli.out("Nothing to apply: the files already match the patch." if ops else "Nothing to apply.")
        return 0
    verb = "Patch applies cleanly to" if args.check else ("Applying to" if not args.reverse else "Reverting in")
    cli.out("%s %d file%s\n" % (verb, len(real), "" if len(real) == 1 else "s"))
    for o in real:
        cli.out("  %s %s%s" % (cli.c(o.action.ljust(7), "yellow"), o.rel,
                               cli.c("  (%d hunk%s)" % (o.hunks, "" if o.hunks == 1 else "s"), "dim") if o.hunks else ""))
    if args.check:
        return 0
    if not args.yes and not cli.confirm("\nProceed? (a safety checkpoint is saved first)"):
        cli.out("Cancelled.")
        return 1
    res = apply_ops(repo, real, "before apply %s" % ("stdin" if args.file == "-" else args.file))
    cli.record_undo(repo, res["safety"], res["landed"], res["landed"], res["changed"], res["changed"])
    cli.out(cli.c("\nDone: %d file%s changed." % (len(res["changed"]), "" if len(res["changed"]) == 1 else "s"), "green")
            + " Changed your mind? Run 'undo-ai redo'.")
    return 0


# OZ-017
def register(subparsers) -> None:
    s = subparsers.add_parser("export", help="write the changes between two checkpoints as a git-compatible patch")
    s.add_argument("items", nargs="*", metavar="REF_OR_PATH")
    s.add_argument("-o", "--output", metavar="FILE", help="write to FILE instead of stdout")
    s.set_defaults(fn=cmd_export)

    s = subparsers.add_parser("apply", help="apply a unified/git patch strictly (all or nothing, reversible)")
    s.add_argument("file", metavar="FILE", help="patch file ('-' = stdin)")
    s.add_argument("--check", action="store_true", help="only check that it applies; change nothing")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    s.add_argument("--reverse", "-R", action="store_true", help="apply the patch backwards")
    s.set_defaults(fn=cmd_apply)
