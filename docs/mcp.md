# MCP server

`undo-ai mcp` runs a Model Context Protocol server over stdio. An agent that speaks MCP can checkpoint, inspect and restore your project through six tools. Behaviour below was checked against undo-ai 1.1.0 by sending JSON-RPC messages to the server.

## Install into an agent

```bash
undo-ai mcp install claude      # writes .mcp.json
undo-ai mcp install cursor
undo-ai mcp install gemini
undo-ai mcp install codex       # writes a TOML entry for Codex
undo-ai mcp install kiro
undo-ai mcp status
undo-ai mcp remove claude
```

Supported agents for `install`, `remove` and `status`: `claude`, `cursor`, `gemini`, `codex`, `kiro`. (Automatic checkpoint hooks are a separate command and support `claude`, `cursor`, `gemini`, `codex`, `all`. Kiro has no hook support.)

Add `-C DIR` to choose the project folder (default: the current folder). If `DIR` is inside an undo-ai project, the config is written for that project root.

```bash
undo-ai mcp status
```

```
  claude  not installed
  cursor  not installed
  gemini  not installed
  codex   not installed
  kiro    not installed
```

```bash
undo-ai mcp install claude
```

```
claude: added undo-ai MCP server  (/tmp/oz-demo/proj/.mcp.json)
Make sure 'undo-ai' is on your PATH for the agent (try: undo-ai --version).
```

Running `install` again reports `already installed` and changes nothing.

The `.mcp.json` entry for Claude Code, as written by undo-ai:

```json
{
  "mcpServers": {
    "undo-ai": {
      "command": "undo-ai",
      "args": ["mcp"]
    }
  }
}
```

The agent launches `undo-ai mcp` itself, so `undo-ai` must be on the PATH the agent sees. Test with `undo-ai --version`.

## Manual setup

If your agent is not in the list, add a stdio server with the command `undo-ai` and the argument `mcp`. For a single-file install, use the zipapp: `python3 undo-ai.pyz mcp` (see [usage.md](usage.md)). Example for a client that reads a JSON config:

```json
{
  "mcpServers": {
    "undo-ai": {
      "command": "python3",
      "args": ["/absolute/path/to/undo-ai.pyz", "mcp", "-C", "/absolute/path/to/project"]
    }
  }
}
```

## Tools

| Tool | Arguments | What it does |
|---|---|---|
| `undo_checkpoint` | `label` (string, required) | Save a checkpoint now. No-op if nothing changed. |
| `undo_status` | none | List files changed since the latest checkpoint. |
| `undo_diff` | `ref`, `to`, `paths`, `max_lines` | Diff a checkpoint against the working tree, or two checkpoints. |
| `undo_log` | `limit` (default 20, 0 = all) | List recent checkpoints, newest first. |
| `undo_restore` | `ref`, `paths`, `dry_run` (default **true**) | Restore files. Default: one step back. |
| `undo_redo` | `dry_run` (default **true**) | Revert the last restore. |

Example responses (from a real run; `structuredContent` shortened):

`undo_status`:

```json
{"content": [{"type": "text", "text": "Clean: nothing changed since checkpoint de2df1ac."}],
 "structuredContent": {"checkpoint": {"id": "de2df1ac", "ref": "@", "label": "after restoring ee1c575d", "source": "undo", "time": "2026-12-17T02:00:35Z"}, "changes": [], "untracked": []}}
```

`undo_restore` with `ref` set to `@~1` and no `dry_run` argument:

```
Would restore 2 file(s) to checkpoint df7d513a
  revert data.csv
  delete made_by_agent.txt
Dry run: nothing was changed. Call again with dry_run=false to restore.
```

`undo_redo` when there is nothing to redo: `Nothing to redo.`

## Safety

- **Restores are dry runs by default.** `undo_restore` and `undo_redo` change nothing unless the agent passes `dry_run=false`. The dry-run text tells the agent how to proceed.
- **Every restore is reversible.** A safety checkpoint is saved first; `undo_redo` reverts it.
- **Same rules as the CLI.** Ignored files, size limits, symlink safety and re-verification before each write apply to MCP restores too (see [security.md](security.md)).
- **Logs go to stderr.** Protocol messages use stdout, so diagnostics do not corrupt the stream (`undo-ai mcp: serving <folder>`).
- **Local only.** The server reads and writes files in the project and sends nothing over the network.

## Quick check without an agent

```bash
printf '%s\n' \
 '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}' \
 '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
 | undo-ai mcp -C /path/to/project
```

The `tools/list` response contains these names: `undo_checkpoint`, `undo_status`, `undo_diff`, `undo_log`, `undo_restore`, `undo_redo`.
