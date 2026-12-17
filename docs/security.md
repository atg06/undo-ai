# Security

undo-ai changes files on your disk, so its guarantees are stated here and backed by tests. The core rules come from the README. Version 1.1 adds new surfaces (web UI, MCP server, patch `apply`, hunk undo, `grep` over history). Each has its own rules, listed below.

## Core guarantees (all versions)

- **No network.** undo-ai contains no network code. Nothing is sent anywhere.
- **Nothing is lost on undo.** The current state is checkpointed before every restore, including ignored files that the restore would overwrite.
- **Re-verification before every write.** Each file is checked right before it is changed. If something edited it in the meantime, it is left alone and reported.
- **Ignored and oversized files are never deleted**, even if the agent removed your `.gitignore`.
- **Stays inside the project.** Stored paths are validated. Restores refuse to write through symlinks or Windows junctions. Links are stored as links and never followed.
- **Crash and concurrency safe.** Writes go to temp files and are renamed atomically. Each checkpoint has a commit marker written last.
- **Verified data.** Objects are content-addressed (SHA-256). Every restore verifies the hash.
- **Hostile files.** Office and OpenDocument XML containing a DTD is rejected. Zip and XML reads are capped. Malformed files fall back to a plain summary.
- **Asks before acting.** `undo` asks for confirmation and refuses in non-interactive shells unless you pass `-y`.
- **Home folder and drive roots** are refused unless you pass `init --force`.

## Web UI (`undo-ai ui`)

- Binds to `127.0.0.1` only.
- A random token is minted at each start. Requests need the token cookie or `X-Undo-Token`.
- `Host` must be `127.0.0.1:PORT` or `localhost:PORT`. Foreign `Origin` headers are refused. This blocks DNS rebinding and cross-site requests.
- Write routes accept only POST with `application/json`, and bodies are limited to 64 KB.
- Every response carries a strict Content-Security-Policy (`script-src 'self'`, no inline script) and `frame-ancestors 'none'`.
- Undo and redo from the page default to a dry run.

Details and the probes used to check them: [ui.md](ui.md).

## MCP server (`undo-ai mcp`)

- Speaks JSON-RPC over stdin and stdout only. Logs go to stderr.
- `undo_restore` and `undo_redo` are dry runs unless the agent passes `dry_run=false`.
- Every restore saves a safety checkpoint first and can be redone.
- `mcp install` edits one agent config file in your project (or the project root). It asks for nothing and writes only the `undo-ai` entry. `mcp remove` deletes only that entry.

Details: [mcp.md](mcp.md).

## Patches (`export`, `apply`)

- `export` only reads checkpoints and writes the patch to the path you give (or stdout). It never changes project files.
- `apply` is strict: a hunk either applies to the expected context or the whole patch is refused. Nothing is partly applied.
- `apply` saves a checkpoint before it changes anything, so `undo-ai redo` can reverse it.
- Binary changes in a patch are skipped with a warning. They are never written by `apply`.
- `apply --check` changes nothing.
- Review patches before applying them, the same as any patch from an untrusted source. A patch can change any tracked text file in the project.

## Hunk undo (`undo-hunks`, `undo -p`)

- Changes only the hunks you select, in one text file.
- Uses the same safety checkpoint and re-verification as a full undo. `-n` lists hunks and changes nothing.
- Reversible with `redo`.

## History search (`grep`, `timeline`)

- Read-only. It searches stored versions of tracked files.
- Old versions stay in `.undo-ai/` until `gc` removes them. If a secret was once saved in a tracked file, `grep` can still find it in history. Use `undo-ai gc --keep N` to remove old checkpoints, and delete `.undo-ai/` to remove all history.
- Ignored files are not stored, so `grep` does not search them.

## Release pipeline (`.github/workflows/release.yml`)

- Runs on `v*` tags only. It has no secrets and writes no secrets.
- The GitHub Release job has `contents: write` and nothing else. Other jobs are read-only.
- The PyPI job is off unless the repository variable `PUBLISH_TO_PYPI` is set to `true`. It uses trusted publishing (`id-token: write`), so no API token is stored in the repository.
- The `undo-ai.pyz` file contains only the `undo_ai` package and a `__main__.py` that calls `undo_ai.cli:main`. It contains no tests, no `ofis/` folder and no `__pycache__`.

## Reporting a problem

Open an issue on GitHub. For a security issue, describe the steps to reproduce and do not post a working exploit in a public issue.
