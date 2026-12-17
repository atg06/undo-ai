# Usage

Every command below was run against undo-ai 1.1.0. Output is copied from those runs and may differ slightly on your system (times, ids, colors).

- [Setup and checkpoints](#setup-and-checkpoints): `init`, `snap`, `log`, `info`
- [Review changes](#review-changes): `status`, `diff`, `report`, `show`, `timeline`, `grep`
- [Restore](#restore): `undo`, `redo`, `undo-hunks`
- [Patches](#patches): `export`, `apply`
- [Agents](#agents): `run`, `watch`, `hooks`, `mcp`, `ui`
- [Housekeeping](#housekeeping): `gc`, `config`

Global option: `-C DIR` runs a command as if it started in `DIR`.

**Refs.** `@` is the latest checkpoint, `@~1` the one before, `@~2` the one before that, or any id prefix from `undo-ai log`. A file whose name looks like a ref (`@`, `HEAD`, `~1`, or a checkpoint id) must be written as `./name`.

## Setup and checkpoints

```bash
cd my-project
undo-ai init
```

```
Initialized undo-ai in /tmp/oz-demo/proj/.undo-ai
Checkpoint 5c7ba3a1: 7 files
```

`init --hooks claude` (or `cursor`, `gemini`, `codex`, repeatable) also installs automatic checkpoints. `init --force` allows the home folder or a drive root.

```bash
undo-ai snap -m "before refactor"      # -q quiet, --allow-empty saves even with no change
undo-ai log -n 5                       # --json for machine-readable output
undo-ai info                           # store size, checkpoints, hooks, version
```

```
@      5c7ba3a1  2026-12-17 04:58:31  init         +7 ~0 -0       init
```

## Review changes

```bash
undo-ai status
```

```
6 changes since checkpoint @ 5c7ba3a1 "init" (0s ago)

  M  app.py        +1 -1 lines
  M  budget.xlsx   1 cell changed
        ~ Budget!B1: 1200 -> 1350
  M  config.json   1 value changed
  M  data.csv      1 cell changed
  A  new_note.txt  +1 -0 lines
  M  report.docx   +1 -1 paragraphs
```

- `status -s` (short): no per-cell details.
- `status --json`: schema 1. Example: `{"schema": 1, "checkpoint": {"id": "5c7ba3a1", "ref": "@", "label": "init", ...}, "changes": [{"path": "app.py", "kind": "M", "summary": "+1 -1 lines"}, ...], "untracked": []}`
- `status PATH...` limits the report to some paths.

```bash
undo-ai diff                    # last checkpoint -> working tree
undo-ai diff --stat             # summary only; --json for schema 1
undo-ai diff @~1 @ app.py       # two checkpoints, one file
```

```
=== M app.py  (+1 -1 lines)
--- a/app.py
+++ b/app.py
@@ -1,4 +1,4 @@
 def add(a, b):
-    return a + b
+    return a + b + 0
```

`diff` also takes a `--stat` form. `report` writes a self-contained HTML review page:

```bash
undo-ai report -o review.html     # "Report: review.html  (7 files)"
undo-ai report --open             # open it in the browser
```

`show REF PATH` prints a file as it was in a checkpoint (`-o FILE` writes it to a file):

```bash
undo-ai show @ app.py
```

`timeline PATH` shows how one file moved from checkpoint to checkpoint:

```bash
undo-ai timeline data.csv
```

```
@        5c7ba3a1  2026-12-17 04:58:31  init      A              init
working  -         working tree         -         M              
```

`timeline --json` gives schema 1 with `added` and `removed` counts per event.

`grep PATTERN [PATH...]` searches every stored version of your files, which answers "when did this line disappear?":

```bash
undo-ai grep "pear"
```

```
data.csv
  pear,5
      first seen @ (5c7ba3a1)   last seen @ (5c7ba3a1)   not in tree now
  pear,7
      first seen working (-)   last seen working (-)   in tree now
```

Options: `-i` ignore case, `--regex` treat the pattern as a regular expression, `--json` (schema 1).

## Restore

```bash
undo-ai undo -n            # dry run: show what would happen
undo-ai undo               # go back one step (asks first)
undo-ai undo -y            # no prompt (required in scripts)
undo-ai undo @~3 src/app.py   # one file, as it was three checkpoints ago
```

```
Would restore 1 file to checkpoint @ 5c7ba3a1 "init" (1 min ago)

  revert      app.py
```

Every undo first saves a safety checkpoint, so:

```bash
undo-ai redo
```

```
Redone: 1 file restored.
```

`redo` refuses if new work was checkpointed after the undo, and tells you the checkpoint id if you really want that state back.

### Partial undo (hunks)

`undo-hunks PATH` reverts only some changed hunks of one text file. It is the same as `undo -p PATH`.

```bash
undo-ai undo-hunks -n app.py          # list hunks, change nothing
undo-ai uh --from @ --hunks 1 -n app.py
```

```
1 hunk in app.py between the current file and checkpoint @ 5c7ba3a1 "init" (9s ago)

[1]  <- revert
  @@ current 2 -> target 2 @@
  -    return a + b + 0
  +    return a + b

Would revert hunk 1.
```

Options: `--from REF` (default: the usual undo target), `--hunks 1,3` or `2-4` or `all`, `-n` dry run, `-y` no prompt. Like any undo, it can be reversed with `redo`.

## Patches

`export` writes the changes between checkpoints as a git-compatible unified diff. Binary files are listed in the patch as "Binary files differ", not as content.

```bash
undo-ai export -o changes.patch          # last checkpoint -> working tree
undo-ai export @~1 @ -o step.patch       # two checkpoints
```

```
undo-ai: 2 files not exported as text:
  budget.xlsx (binary)
  report.docx (binary)
Wrote /tmp/oz-demo/changes.patch: 4 files
```

`apply FILE` applies a unified or git patch strictly (all or nothing) and makes a checkpoint first, so it is reversible. `-` reads from stdin.

```bash
undo-ai apply --check changes.patch      # only check; change nothing
undo-ai apply -y changes.patch           # apply without a prompt
undo-ai apply -R changes.patch           # apply backwards
```

```
  warning: budget.xlsx: binary change skipped (only text patches can be applied)
Patch applies cleanly to 4 files

  modify  app.py  (1 hunk)
  modify  config.json  (1 hunk)
  modify  data.csv  (1 hunk)
  create  new_note.txt  (1 hunk)
```

If the files no longer match the patch's context, `apply` refuses and names the file and hunk, for example `app.py: hunk 1 (@@ -1,4 +1,4 @@) does not apply: the file does not contain the expected lines`. Binary changes in a patch are skipped with a warning.

## Agents

### run

Checkpoints, runs a command, then summarizes what it changed:

```bash
undo-ai run -- codex "fix the tests"
```

```
undo-ai: checkpoint ab6e5811 saved, running: sh -c echo "agent edit" >> data.csv; echo x > made_by_agent.txt

undo-ai: the command changed 2 files:
  M  data.csv           1 row added
  A  made_by_agent.txt  +1 -0 lines

undo it all with: undo-ai undo
```

### watch

`undo-ai watch` checkpoints whenever files settle, for apps that have no hook. Options: `--interval` and `--settle`.

### hooks

```bash
undo-ai hooks install claude      # also: cursor, gemini, codex, all
undo-ai hooks status
undo-ai hooks remove claude
```

```
claude: added UserPromptSubmit, Stop  (/tmp/oz-demo/proj/.claude/settings.json)
Make sure 'undo-ai' is on your PATH for the agent (try: undo-ai --version).
```

```
  claude  on
  cursor  off
  gemini  off
  codex   off
```

Hooks merge into your existing config, keep your own hooks, and are safe to run twice.

### mcp

`undo-ai mcp` starts the MCP server over stdio. Agent configuration is covered in [mcp.md](mcp.md). The server is also available as `undo-ai mcp -C DIR`.

```bash
undo-ai mcp install claude
undo-ai mcp status
undo-ai mcp remove claude
```

### ui

```bash
undo-ai ui                 # starts on 127.0.0.1 with a free port and opens a browser
undo-ai ui --no-open --port 8765
```

```
undo-ai ui: http://127.0.0.1:33629/?t=<TOKEN>
Listening on 127.0.0.1:33629 only. Press Ctrl+C to stop.
```

Security model: [ui.md](ui.md).

## Housekeeping

```bash
undo-ai gc --keep 50          # delete old checkpoints and unused objects
undo-ai config                # show all settings
undo-ai config max_file_mb    # 50
undo-ai config keep 300       # set a value; prints "keep = 300"
```

Settings: `max_file_mb` (50), `keep` (300), `respect_gitignore` (true), `extra_ignore` ([]).

Everything lives in `.undo-ai/` inside the project. Delete that folder to remove all history.

## Command list

| Command | Purpose |
|---|---|
| `init [--hooks ...] [--force]` | Start tracking the folder |
| `snap [-m LABEL] [-q] [--allow-empty]` | Save a checkpoint |
| `status [-s] [--json] [PATH...]` | Changes since the last checkpoint |
| `diff [--stat] [--json] [REF_OR_PATH...]` | Full diff or summary |
| `log [-n N] [--json]` | List checkpoints |
| `undo [-n] [-y] [-p] [--hunks H] [REF_OR_PATH...]` | Restore (reversible) |
| `redo` | Revert the last undo |
| `undo-hunks (uh) PATH [--from REF] [--hunks H] [-n] [-y]` | Revert some hunks of one text file |
| `timeline PATH [--json]` | One file across checkpoints |
| `grep PATTERN [PATH...] [-i] [--regex] [--json]` | Search all stored versions |
| `show REF PATH [-o FILE]` | Print a file from a checkpoint |
| `report [-o FILE] [--open] [REF_OR_PATH...]` | HTML review page |
| `export [-o FILE] [REF_OR_PATH...]` | Changes as a git-compatible patch |
| `apply FILE [--check] [-y] [-R]` | Apply a patch strictly (reversible) |
| `run -- CMD...` | Checkpoint, run a command, summarize |
| `watch [--interval N] [--settle N]` | Auto-checkpoint when files settle |
| `hooks install\|remove\|status [claude\|cursor\|gemini\|codex\|all]` | Agent hooks |
| `mcp install\|remove\|status` | MCP server for agents |
| `ui [--port N] [--no-open]` | Local web interface |
| `gc [--keep N]` | Free space |
| `config [KEY [VALUE]]` | Settings |
| `info` | Store, checkpoints, hooks, version |
