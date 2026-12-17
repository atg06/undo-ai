# Changelog

## 1.1.0
- Web interface: `undo-ai ui` on 127.0.0.1 with a per-run token, Host/Origin checks, POST-only JSON writes and a strict CSP.
- MCP server: `undo-ai mcp` (six tools; restores are dry runs by default) and `undo-ai mcp install|remove|status` for claude, cursor, gemini, codex and kiro.
- Hunk-level undo: `undo-ai undo-hunks` (also `undo -p`), reversible with `redo`.
- History: `undo-ai timeline PATH` and `undo-ai grep PATTERN`.
- Patches: `undo-ai export` (git-compatible) and `undo-ai apply` (strict, all or nothing, checkpointed).
- New formats: OpenDocument (.odt, .ods, .odp), CSV/TSV, JSON and images (PNG, JPEG, GIF, WebP, BMP).
- Hooks for Gemini CLI and Codex (`undo-ai hooks install gemini|codex|all`).
- Machine-readable output (schema 1): `status --json`, `diff --stat --json`, `log --json`, `timeline --json`, `grep --json`.
- Single-file `undo-ai.pyz` (`scripts/build_zipapp.py`), built by the release workflow.
- Release workflow: GitHub Release with wheel, sdist and pyz on `v*` tags; PyPI trusted publishing behind `PUBLISH_TO_PYPI=true`.
- Documentation: `docs/usage.md`, `docs/mcp.md`, `docs/ui.md`, `docs/formats.md`, `docs/security.md`.

## 1.0.0
- First release: checkpoints, status, diff, undo/redo, log, show, report (HTML), run, watch, gc, config, info.
- Office-aware explanations: Excel cells, Word paragraphs, PowerPoint slides, Jupyter cell sources.
- Hooks for Claude Code and Cursor.
- Hardened after independent adversarial QA: ignored-file protection, link-safe restores, re-verification before every write, multi-level redo, racy-timestamp detection, gc/concurrency races, XML/zip bomb limits, non-UTF-8 names, Windows sharing-violation retries.
- Second QA round: undo records its exact landing state, redo exactly reverses undos that recreated ignored files, precise Windows reparse-point detection (OneDrive placeholders are not links), directory links restored as directory links, read-only attribute preserved, symlink-safe home-folder guard.
