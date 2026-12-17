<div align="center">

# undo-ai

**Ctrl+Z for AI agents.**
See exactly what any AI changed in your files and undo it in one command. Works with code, Excel, Word, PowerPoint and notebooks.

[![CI](https://github.com/atg06/undo-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/atg06/undo-ai/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![Platforms](https://img.shields.io/badge/Windows%20%7C%20macOS%20%7C%20Linux-supported-informational)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache%202.0-green)](LICENSE)

[Türkçe](README.tr.md)

</div>

<p align="center"><img src="docs/demo.svg" alt="undo-ai status and undo in a terminal" width="760"></p>

## What's new in 1.1

- **Web interface** (`undo-ai ui`): browse checkpoints and diffs in a local page bound to 127.0.0.1, with a per-run token and a strict CSP.
- **MCP server** (`undo-ai mcp`): six tools so an agent can checkpoint, inspect and restore. Restores are dry runs until confirmed. Install with `undo-ai mcp install <agent>`.
- **Hunk-level undo** (`undo-ai undo-hunks`): revert only some changed hunks of one text file.
- **History search**: `undo-ai timeline FILE` shows one file across checkpoints, and `undo-ai grep PATTERN` finds when a line appeared or disappeared.
- **Export and apply**: `undo-ai export` writes changes as a git-compatible patch, and `undo-ai apply` applies one strictly (all or nothing, reversible).
- **New formats**: OpenDocument (`.odt`, `.ods`, `.odp`), CSV/TSV, JSON and images (PNG, JPEG, GIF, WebP, BMP), next to the Office and Jupyter support.
- **More agents**: hooks for Gemini CLI and Codex, MCP config for Claude Code, Cursor, Gemini CLI, Codex and Kiro.
- **Single file**: `undo-ai.pyz` on each GitHub Release runs on Python 3.9 or newer.

Docs: [usage](docs/usage.md) · [MCP](docs/mcp.md) · [web UI](docs/ui.md) · [formats](docs/formats.md) · [security](docs/security.md)

## Why

AI agents now edit real files: your code, but also your spreadsheets, reports and slide decks. Built-in "checkpoints" only cover one tool. They often miss changes made through shell commands, and they can't tell you *what* changed inside an `.xlsx`.

undo-ai is a small, independent safety net that sits **under** whatever agent you use:

- **Any agent, any app.** Claude Code, Cursor, Codex, Aider, Gemini CLI, Copilot, ChatGPT desktop, a Python script, even you. It snapshots the folder, not the tool's edits.
- **Catches everything.** Files changed by `bash`, `sed`, `npm install`, code generators, formatters... it all shows up.
- **Explains Office files.** Cell-by-cell for Excel (`Budget!B1: 1200 -> 1350`), paragraph diffs for Word, per-slide text for PowerPoint, and source-only diffs for Jupyter (output noise ignored).
- **No git needed.** It works in any folder: a thesis, a finance folder, a design project. It also works inside git repos without touching git.
- **Undo is undoable.** Every undo first saves a safety checkpoint, so `undo-ai redo` brings everything back.
- **Zero dependencies.** One `pip install`, pure Python standard library. Works on Windows, macOS and Linux.

## Install

```bash
pip install undo-ai          # or: pipx install undo-ai
```

Or download `undo-ai.pyz` from the [GitHub Releases](https://github.com/atg06/undo-ai/releases) page and run it with `python3 undo-ai.pyz --version`.

## 30-second start

```bash
cd my-project
undo-ai init                  # first checkpoint
# ... let your AI do its thing ...
undo-ai status                # what changed (with Excel cell details)
undo-ai diff                  # full diff
undo-ai report --open         # visual HTML review page
undo-ai undo                  # put everything back
undo-ai redo                  # changed your mind
```

Run `undo-ai undo` repeatedly to keep walking back through earlier checkpoints.

## Automatic checkpoints

Pick whatever fits how you work:

| You use | Command | What happens |
|---|---|---|
| **Claude Code** | `undo-ai hooks install claude` | A checkpoint before every prompt and after every agent turn (`.claude/settings.json`) |
| **Cursor** | `undo-ai hooks install cursor` | A checkpoint before every prompt and when the agent stops (`.cursor/hooks.json`) |
| **Gemini CLI** | `undo-ai hooks install gemini` | A checkpoint before and after every agent turn (`.gemini/settings.json`) |
| **Codex CLI** | `undo-ai hooks install codex` | A checkpoint on every prompt and at the end of each turn (`.codex/hooks.json`) |
| **Any MCP client** (Claude Code, Cursor, Gemini CLI, Codex, Kiro) | `undo-ai mcp install claude` | The agent can checkpoint, check status and restore through six tools; restores are dry runs until confirmed ([docs](docs/mcp.md)) |
| **A CLI agent** (Aider, or any other) | `undo-ai run -- aider` | Checkpoint, run, then a summary of every file it touched |
| **Anything else** (desktop apps, IDE assistants) | `undo-ai watch` | Auto-checkpoint each time files stop changing |
| **Manual** | `undo-ai snap -m "before refactor"` | A checkpoint now |

Hook agents: `claude`, `cursor`, `gemini`, `codex`, or `all`. MCP agents: `claude`, `cursor`, `gemini`, `codex`, `kiro`.

With hooks installed, one agent turn equals one undo step:

```bash
undo-ai undo        # reverts the last agent turn, including what its shell commands did
```

Hook installation merges into your existing config, never removes your own hooks, and running it twice is safe. `undo-ai hooks remove` takes them out again.

## Commands

| Command | Description |
|---|---|
| `init [--hooks claude\|cursor]` | Start tracking the current folder |
| `snap [-m LABEL]` | Save a checkpoint (skipped if nothing changed) |
| `status [PATH...]` | Changes since the last checkpoint, with Office details |
| `diff [REF [REF]] [PATH...]` | Full diff. Defaults to last checkpoint → current files. `--stat` for a summary |
| `undo [REF] [PATH...]` | Restore. With no arguments it goes back one step. `-n` dry run, `-y` no prompt |
| `redo` | Revert the last undo |
| `log [-n N]` | List checkpoints |
| `report [REF [REF]] [--open]` | Self-contained HTML review page (works offline, dark mode) |
| `show REF PATH [-o FILE]` | A file as it was in a checkpoint |
| `timeline PATH [--json]` | How one file changed from checkpoint to checkpoint |
| `grep PATTERN [PATH...] [-i] [--regex] [--json]` | Search every stored version of your files (when did this line vanish?) |
| `undo-hunks (uh) PATH [--from REF] [--hunks H] [-n] [-y]` | Revert only some hunks of one text file (reversible with `redo`) |
| `export [-o FILE] [REF_OR_PATH...]` | Write the changes as a git-compatible patch |
| `apply FILE [--check] [-y] [-R]` | Apply a patch strictly, all or nothing (reversible with `redo`) |
| `run -- CMD...` | Checkpoint, run a command, summarize its changes |
| `watch` | Auto-checkpoint when files settle |
| `hooks install\|remove\|status [claude\|cursor\|gemini\|codex\|all]` | Agent integration |
| `mcp install\|remove\|status [claude\|cursor\|gemini\|codex\|kiro]` | MCP server config for agents; `mcp` alone runs the stdio server |
| `ui [--port N] [--no-open]` | Local web interface, bound to 127.0.0.1 |
| `gc [--keep N]` | Delete old checkpoints, free space |
| `config [KEY [VALUE]]` | `max_file_mb` (50), `keep` (300), `respect_gitignore` (true), `extra_ignore` ([]) |
| `info` | Store size, checkpoint count, hooks |

`status --json` and `diff --stat --json` give machine-readable output (schema 1).

## Documentation

- [Usage](docs/usage.md): every command with examples
- [MCP server](docs/mcp.md): tools, agent install, dry-run safety
- [Web interface](docs/ui.md): startup and security model
- [File formats](docs/formats.md): what each format explains
- [Security](docs/security.md): guarantees, including the new surfaces

**Refs:** `@` = latest checkpoint, `@~1` = the one before, `@~2`, ... or any id prefix from `undo-ai log`. If a file name looks like a ref (`@`, `HEAD`, `~1` or a checkpoint id), write it as `./name`.

Restore a single file to how it was three checkpoints ago:

```bash
undo-ai undo @~3 src/app.py
```

## What gets tracked

Everything in the folder except:

- paths in `.gitignore` files (nested ones too, plus `.git/info/exclude`) and in an optional `.undoaiignore` (same syntax, `!` re-includes). Matching follows git's rules, case-insensitive on Windows and macOS like git's default;
- built-in noise: `.git/`, `node_modules/`, `__pycache__/`, virtualenvs, caches, Office lock files (`~$*.xlsx`);
- files larger than `max_file_mb` (default 50 MB). These are **listed as skipped and never touched by undo.**

Ignored and skipped files are never modified or deleted by `undo`. If a gitignored file like `.env` should be covered, add `!.env` to `.undoaiignore`.

## Safety design

undo-ai was attacked by independent agents (randomized fuzzing of thousands of edit/snap/undo/redo sequences, hostile files, concurrent hooks, code review) before release. Every issue they found has a regression test. The guarantees:

- **Nothing is lost on undo.** The current state is checkpointed before every restore. That includes ignored files that the restore would overwrite. Every file is re-verified right before it is changed: if something edits it while you are deciding, it is left alone and reported.
- **Ignored and oversized files are never deleted**, not even when the agent deleted your `.gitignore`. Deletions are checked against the ignore rules *as they were in the checkpoint*. Unreadable folders are left alone.
- **Stays inside the project.** Paths from the store are validated, and restores refuse to write through symlinks or Windows junctions. Links are stored as links and never followed.
- **Crash- and concurrency-safe.** Writes go to temp files and are atomically renamed, with retries for Windows sharing violations. Each checkpoint has its own files with a commit marker written last. Objects in use are protected from garbage collection. Hooks firing at the same time were tested with 60 parallel processes.
- **Verified data.** Snapshots are content-addressed (SHA-256), deduplicated and zlib-compressed. Every restore verifies the hash. Change detection uses size + mtime (+ ctime on macOS/Linux), with git's "racy timestamp" protection.
- **Hostile-file safe.** Office XML containing a DTD is rejected (no XML/entity bombs). XML read per archive is capped (zip bombs). Malformed files fall back to a plain summary and can never crash the tool.
- **Asks before acting.** `undo` asks for confirmation. In scripts or non-interactive shells it refuses unless you pass `-y`.
- **Refuses** to track your home folder or a drive root by accident.

**Redo** reverts undos in reverse order (multi-level). Once new work has been checkpointed after an undo, redo refuses rather than discarding it, and tells you the checkpoint id if you really want that state back. Every undo records the exact checkpoint it landed on. If you edit files by hand after an undo and then run `undo` again, undo-ai first returns to that landed state, then keeps walking back through earlier checkpoints. Redo reverses each undo exactly, including undos that recreated ignored files.

The 1.1 surfaces (web UI, MCP server, `apply`, hunk undo) and their rules are listed in [docs/security.md](docs/security.md).

Everything lives in `.undo-ai/` inside your project. It ships its own `.gitignore`, so it never shows up in git. Delete the folder to remove all history.

## Performance

Measured on a Linux container (2 vCPU) with 20,000 files and 50 MB of unique source (3 runs each, spread under 0.15 s):

| Operation | Time |
|---|---|
| First checkpoint (hash + compress everything) | ~1.4 s |
| `status` afterwards (stat cache, like git) | ~0.33 s |
| Checkpoint after a small edit | ~0.4 s |

Unchanged files are detected through size + mtime, and recently touched files are always re-hashed. Each version of a file is stored once, however many checkpoints reference it.

## How it compares

|  | undo-ai | Built-in agent checkpoints | git |
|---|---|---|---|
| Works with any agent / app | ✅ | one tool each | ✅ |
| Catches shell-command changes | ✅ | often not | ✅ |
| Excel / Word / PowerPoint explained | ✅ | ❌ | ❌ (binary) |
| Needs a repo / commits | ❌ | ❌ | ✅ |
| Automatic per-turn checkpoints | ✅ (hooks/watch) | ✅ | ❌ |
| Undo is itself undoable | ✅ | varies | ✅ |

undo-ai is not a replacement for git. Use it alongside git for the minutes between your commits, when an agent is working.

## FAQ

**Does it send anything anywhere?** No. The only network code is the optional web interface (`undo-ai ui`), which listens on 127.0.0.1 only and is described in [docs/ui.md](docs/ui.md).

**Does it work on Windows?** Yes. The CI workflow runs the full test suite on Windows, macOS and Linux with Python 3.9, 3.11 and 3.13. Hook commands avoid shell-specific syntax, so they work in PowerShell, cmd and bash. If Excel has a file open and locked, undo reports it. Close the file and run the same command again (it is safe to repeat).

**What about links and read-only files on Windows?** Junctions and symlinks are stored as links and restored as links. Creating a symlink may require Developer Mode or administrator rights. OneDrive placeholders count as normal files. Read-only files stay read-only after a restore.

**Is matching case-sensitive?** Matching ignores case by default on Windows and macOS, the platform default. On macOS, case-sensitive formatted volumes are supported, but path filters still match case-insensitively.

**Disk usage?** Contents are deduplicated and compressed. The last 300 checkpoints are kept by default. Run `undo-ai gc --keep 50` to trim.

**Can I use it as a library?** Yes: `from undo_ai.store import Repo`.

## Contributing

Issues and PRs welcome. Ideas: more formats (PDF text), a VS Code panel, more agent hook adapters.

```bash
pip install -e . pytest openpyxl python-docx python-pptx
pytest
```

## License

Apache-2.0 © ATG
