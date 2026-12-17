"""MCP server (OZ-013): JSON-RPC 2.0 over stdio, one JSON message per line.

Only protocol messages go to stdout; logs go to stderr. Tools call the Repo API directly
(never the CLI print functions), and the undo/redo stack logic is imported from cli.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

from . import __version__, hooks
from .store import Repo, UndoAIError, _atomic_write, compare, filter_paths

PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "undo-ai"
DEFAULT_DIFF_LINES = 200


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


class ToolError(Exception):
    """A tool failed in a way the model should see (isError: true)."""


def _s(props: dict, required: Optional[list] = None) -> dict:
    sch = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        sch["required"] = required
    return sch


_STR_LIST = {"type": "array", "items": {"type": "string"}}

TOOLS: List[dict] = [
    {"name": "undo_checkpoint",
     "description": "Save a checkpoint of the project files now (no-op if nothing changed).",
     "inputSchema": _s({"label": {"type": "string", "description": "Short label for the checkpoint"}}, ["label"])},
    {"name": "undo_status",
     "description": "List files changed since the latest checkpoint.",
     "inputSchema": _s({})},
    {"name": "undo_diff",
     "description": "Show what changed between a checkpoint and the working tree (or between two checkpoints).",
     "inputSchema": _s({"ref": {"type": "string", "description": "Checkpoint ref (@, @~1 or id); default latest"},
                        "to": {"type": "string", "description": "Second checkpoint ref; default working tree"},
                        "paths": _STR_LIST,
                        "max_lines": {"type": "integer", "minimum": 1,
                                      "description": "Max diff lines in the text output (default %d)" % DEFAULT_DIFF_LINES}})},
    {"name": "undo_log",
     "description": "List recent checkpoints, newest first.",
     "inputSchema": _s({"limit": {"type": "integer", "minimum": 0, "description": "How many (default 20, 0 = all)"}})},
    {"name": "undo_restore",
     "description": "Restore files to a checkpoint (default: go back one step). Dry-run by default; "
                    "pass dry_run=false to really restore. A safety checkpoint is saved first; undo_redo reverts it.",
     "inputSchema": _s({"ref": {"type": "string"}, "paths": _STR_LIST,
                        "dry_run": {"type": "boolean", "default": True}})},
    {"name": "undo_redo",
     "description": "Revert the last restore. Dry-run by default; pass dry_run=false to really redo.",
     "inputSchema": _s({"dry_run": {"type": "boolean", "default": True}})},
]


def log(msg: str) -> None:
    try:
        sys.stderr.write("undo-ai mcp: %s\n" % msg)
        sys.stderr.flush()
    except Exception:
        pass


# ----------------------------------------------------------------------------- argument helpers
def _opt_str(args: dict, key: str) -> Optional[str]:
    v = args.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise ToolError("'%s' must be a string" % key)
    return v


def _opt_int(args: dict, key: str, default: int, minimum: int = 0) -> int:
    v = args.get(key)
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise ToolError("'%s' must be an integer >= %d" % (key, minimum))
    return v


def _opt_bool(args: dict, key: str, default: bool) -> bool:
    v = args.get(key)
    if v is None:
        return default
    if not isinstance(v, bool):
        raise ToolError("'%s' must be a boolean" % key)
    return v


def _paths(args: dict) -> List[str]:
    v = args.get("paths")
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(p, str) for p in v):
        raise ToolError("'paths' must be an array of strings")
    out = []
    for p in v:
        p = p.replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        out.append(p)
    return out


def _cp_dict(repo: Repo, cp) -> dict:
    from .cli import _cp_json
    return _cp_json(repo, cp)


def _require_tracked(repo: Repo, current, paths: List[str]) -> None:
    """OZ-013: reject paths that match nothing undo-ai tracks (same rule as the CLI and the UI)."""
    if not paths:
        return
    from .cli import _tracked_anywhere
    bad = [p for p in paths if p.startswith("/") or ".." in p.split("/")
           or not _tracked_anywhere(repo, current, [p])]
    if bad:
        raise ToolError("%s: not tracked by undo-ai (ignored, too large, or never existed)" % ", ".join(bad))


# ----------------------------------------------------------------------------- tools
class Tools:
    def __init__(self, root: str):
        self.root = root

    def repo(self) -> Repo:
        try:
            return Repo.find(self.root)
        except UndoAIError as exc:
            raise ToolError("%s (project folder: %s)" % (exc, self.root))

    def call(self, name: str, args: dict) -> Tuple[str, dict]:
        fn = getattr(self, "t_" + name[5:], None) if name.startswith("undo_") else None
        if fn is None:
            raise KeyError(name)
        try:
            return fn(args)
        except UndoAIError as exc:
            raise ToolError(str(exc))

    # OZ-013
    def t_checkpoint(self, args):
        label = _opt_str(args, "label")
        if label is None:
            raise ToolError("'label' is required")
        repo = self.repo()
        cp, made, snap = repo.snap(label, source="mcp")
        data = {"created": bool(made), "checkpoint": _cp_dict(repo, cp), "files": len(snap.files)}
        text = ("Checkpoint %s saved (%d files)." if made else "Nothing changed; latest checkpoint %s kept (%d files).") \
            % (cp.id, len(snap.files))
        return text, data

    def t_status(self, args):
        from .cli import _changes_json
        repo = self.repo()
        latest = repo.latest()
        if latest is None:
            return "No checkpoints yet. Call undo_checkpoint first.", {"checkpoint": None, "changes": [], "untracked": []}
        current = repo.scan(store=False)
        changes = compare(latest.snapshot, current)
        rows = _changes_json(repo, latest, None, changes)
        data = {"checkpoint": _cp_dict(repo, latest), "changes": rows, "untracked": list(current.untracked)}
        if not changes:
            return "Clean: nothing changed since checkpoint %s." % latest.id, data
        lines = ["%d change(s) since checkpoint %s:" % (len(changes), latest.id)]
        lines += ["  %s %s  %s" % (r["kind"], r["path"], r["summary"]) for r in rows]
        return "\n".join(lines), data

    def t_diff(self, args):
        from .cli import _changes_json, changes_between, explain_change
        ref, to = _opt_str(args, "ref"), _opt_str(args, "to")
        paths = _paths(args)
        max_lines = _opt_int(args, "max_lines", DEFAULT_DIFF_LINES, 1)
        repo = self.repo()
        _require_tracked(repo, repo.scan(store=False), paths)
        refs = [ref] if ref else []
        if to:
            refs = [ref or "@", to]
        frm, to_cp, a, b = changes_between(repo, refs)
        changes = filter_paths(compare(a, b), paths)
        tname = repo.ref_name(to_cp) if to_cp else "working tree"
        data = {"from": repo.ref_name(frm), "to": tname, "changes": _changes_json(repo, frm, to_cp, changes)}
        if not changes:
            return "No differences between %s and %s." % (data["from"], tname), data
        lines: List[str] = []
        total = 0
        for ch in changes:
            x = explain_change(repo, frm, to_cp, ch)
            lines.append("=== %s %s  (%s)" % (ch.kind, ch.path, x.summary))
            body = list(x.lines) if x.lines else ([x.note] if x.note else [])
            total += len(body)
            room = max_lines - sum(1 for _ in lines if not _.startswith("==="))
            lines.extend(body[:max(0, room)])
        shown = sum(1 for ln in lines if not ln.startswith("==="))
        if total > shown:
            lines.append("... %d more diff line(s) hidden (max_lines=%d)" % (total - shown, max_lines))
            data["truncated"] = True
        return "\n".join(lines), data

    def t_log(self, args):
        limit = _opt_int(args, "limit", 20, 0)
        repo = self.repo()
        cps = list(reversed(repo.checkpoints()))
        total = len(cps)
        if limit:
            cps = cps[:limit]
        from .cli import _iso
        rows = [{"ref": "@" if i == 0 else "@~%d" % i, "id": cp.id, "time": _iso(cp.time_ns), "source": cp.source,
                 "label": cp.label, "stats": dict(cp.stats)} for i, cp in enumerate(cps)]
        if not rows:
            return "No checkpoints yet.", {"checkpoints": [], "total": 0}
        text = "\n".join("%s  %s  %s  %s  %s" % (r["ref"].ljust(5), r["id"], r["time"], r["source"].ljust(8), r["label"])
                         for r in rows)
        if total > len(rows):
            text += "\n... %d older" % (total - len(rows))
        return text, {"checkpoints": rows, "total": total}

    def t_restore(self, args):
        from .cli import _action, implicit_undo_target, record_undo
        ref = _opt_str(args, "ref")
        paths = _paths(args)
        dry = _opt_bool(args, "dry_run", True)
        repo = self.repo()
        current = repo.scan(store=False)
        _require_tracked(repo, current, paths)
        target = repo.resolve(ref) if ref else implicit_undo_target(repo, current, paths)
        if target is None:
            return "Nothing to restore: the files already match every earlier checkpoint.", \
                {"dry_run": dry, "restored": [], "target": None}
        changes, kept = repo.plan_restore(target, current, paths)
        plan = [{"path": ch.path, "action": _action(ch)} for ch in changes]
        data = {"dry_run": dry, "target": _cp_dict(repo, target), "plan": plan, "kept": [ch.path for ch in kept]}
        if not changes:
            return "Nothing to restore: already matches checkpoint %s." % target.id, data
        head = "%s %d file(s) to checkpoint %s" % ("Would restore" if dry else "Restoring", len(changes), target.id)
        lines = [head] + ["  %s %s" % (p["action"], p["path"]) for p in plan]
        if dry:
            lines.append("Dry run: nothing was changed. Call again with dry_run=false to restore.")
            return "\n".join(lines), data
        res = repo.restore(target, paths=paths)
        record_undo(repo, res["safety"], target, res.get("landed"), paths, [ch.path for ch in res["changes"]])
        errors = [{"path": p, "error": e} for p, e in res["errors"]]
        blocked = {e["path"] for e in errors}
        done = sorted({ch.path for ch in res["changes"]} - blocked)
        data.update({"restored": done, "errors": errors, "safety": res["safety"].id if res["safety"] else None})
        text = "Restored %d file(s) to checkpoint %s. Undo_redo reverts this." % (len(done), target.id)
        if errors:
            text += "\nNot restored:\n" + "\n".join("  %s: %s" % (e["path"], e["error"]) for e in errors)
            raise _Partial(text, data)
        return text, data

    def t_redo(self, args):
        from .cli import _stack, _stale
        dry = _opt_bool(args, "dry_run", True)
        repo = self.repo()
        stack = _stack(repo)
        if not stack:
            return "Nothing to redo.", {"dry_run": dry, "redone": []}
        entry = stack.pop()
        paths = entry.get("paths") or []
        if _stale(repo, entry):
            if not dry:
                repo.set_state(undone=[])
            raise ToolError("new checkpoints were made after that undo, so redo would discard them. "
                            "To get that state back: undo_restore with ref=%s" % entry.get("safety"))
        target = repo.by_id(entry.get("safety"))
        undone = repo.by_id(entry.get("to"))
        landed = repo.by_id(entry.get("landed"))
        if dry:
            changes, _ = repo.plan_restore(target, repo.scan(store=False), paths, set(entry.get("changed") or []))
            plan = [{"path": ch.path} for ch in changes]
            text = "Would redo %d file(s):\n%s\nDry run: call again with dry_run=false." % (
                len(plan), "\n".join("  " + p["path"] for p in plan))
            return text, {"dry_run": True, "plan": plan}
        res = repo.restore(target, paths=paths, label="before redo", exact=set(entry.get("changed") or []),
                           undone=undone.snapshot if undone else None, landed=landed.snapshot if landed else None)
        repo.set_state(undone=stack)
        errors = [{"path": p, "error": e} for p, e in res["errors"]]
        done = sorted({ch.path for ch in res["changes"]} - {e["path"] for e in errors})
        data = {"dry_run": False, "redone": done, "errors": errors}
        if not res["changes"] and not errors:
            return "Already at the state before that undo.", data
        text = "Redone: %d file(s) restored." % len(done)
        if errors:
            text += "\nNot restored:\n" + "\n".join("  %s: %s" % (e["path"], e["error"]) for e in errors)
            raise _Partial(text, data)
        return text, data


class _Partial(ToolError):
    """Failure that still carries structured data."""

    def __init__(self, text: str, data: dict):
        ToolError.__init__(self, text)
        self.data = data


# ----------------------------------------------------------------------------- protocol
class Server:
    def __init__(self, root: Optional[str] = None):
        self.root = os.path.abspath(root or os.getcwd())
        self.tools = Tools(self.root)

    # returns a response dict, or None (notification)
    def handle(self, msg: Any) -> Optional[dict]:
        if not isinstance(msg, dict):
            return _err(None, -32600, "Invalid Request: expected a JSON object")
        has_id = "id" in msg
        rid = msg.get("id")
        if has_id and (isinstance(rid, bool) or not (rid is None or isinstance(rid, (str, int)))):
            return _err(None, -32600, "Invalid Request: bad id")
        method = msg.get("method")
        if not isinstance(method, str):
            if has_id and ("result" in msg or "error" in msg):
                return None            # a response from the client (we send no requests)
            return _err(rid if has_id else None, -32600, "Invalid Request: missing method")
        params = msg.get("params")
        try:
            if params is not None and not isinstance(params, dict):
                raise RpcError(-32602, "Invalid params: expected an object")
            result = self.dispatch(method, params or {}, has_id)
        except RpcError as exc:
            return _err(rid, exc.code, exc.message) if has_id else None
        except Exception as exc:      # noqa: BLE001  a server must not die on one bad request
            log("internal error in %s: %r" % (method, exc))
            return _err(rid, -32603, "Internal error") if has_id else None
        if not has_id:
            return None
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def dispatch(self, method: str, params: dict, has_id: bool) -> Any:
        if method.startswith("notifications/"):
            return {}
        if not has_id:
            raise RpcError(-32601, "Method not found")      # unknown notification: ignored by caller
        if method == "initialize":
            want = params.get("protocolVersion")
            if want is not None and not isinstance(want, str):
                raise RpcError(-32602, "Invalid params: protocolVersion must be a string")
            ver = want if want in SUPPORTED_VERSIONS else PROTOCOL_VERSION
            return {"protocolVersion": ver, "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": __version__}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            return self.call_tool(params)
        raise RpcError(-32601, "Method not found: %s" % method)

    def call_tool(self, params: dict) -> dict:
        name = params.get("name")
        if not isinstance(name, str):
            raise RpcError(-32602, "Invalid params: 'name' (string) is required")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise RpcError(-32602, "Invalid params: 'arguments' must be an object")
        if name not in {t["name"] for t in TOOLS}:
            raise RpcError(-32602, "Unknown tool: %s" % name)
        try:
            text, data = self.tools.call(name, args)
            return {"content": [{"type": "text", "text": text}], "structuredContent": data}
        except _Partial as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "structuredContent": exc.data, "isError": True}
        except ToolError as exc:
            return {"content": [{"type": "text", "text": "Error: %s" % exc}], "isError": True}
        except OSError as exc:
            return {"content": [{"type": "text", "text": "Error: %s" % (exc.strerror or exc)}], "isError": True}

    def handle_line(self, line: str) -> Optional[str]:
        line = line.strip()
        if not line:
            return None
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return json.dumps(_err(None, -32700, "Parse error"))
        resp = self.handle(msg)
        if resp is None:
            return None
        try:
            return json.dumps(resp, ensure_ascii=True)
        except (ValueError, TypeError, RecursionError) as exc:
            log("cannot encode reply: %r" % exc)
            rid = resp.get("id") if isinstance(resp.get("id"), (str, int)) else None
            return json.dumps(_err(rid, -32603, "Internal error"))


def _err(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _salvage_id(line: str):
    try:
        rid = json.loads(line).get("id")
    except Exception:      # noqa: BLE001
        return None
    return rid if isinstance(rid, (str, int)) and not isinstance(rid, bool) else None


def serve(root: Optional[str] = None, stdin=None, stdout=None) -> int:
    """Run the stdio loop until EOF."""
    server = Server(root)
    stdin = stdin or getattr(sys.stdin, "buffer", None) or sys.stdin
    real_out = stdout or getattr(sys.stdout, "buffer", None) or sys.stdout
    log("serving %s" % server.root)
    while True:
        raw = stdin.readline()
        if not raw:
            return 0
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        # anything a library prints must not corrupt the protocol stream
        try:
            with contextlib.redirect_stdout(sys.stderr):
                reply = server.handle_line(line)
        except Exception as exc:      # noqa: BLE001  one bad request must never end the loop
            log("internal error: %r" % (exc,))
            reply = json.dumps(_err(_salvage_id(line), -32603, "Internal error"))
        if reply is not None:
            try:
                _write(real_out, reply + "\n")
            except BrokenPipeError:
                return 0
            except (UnicodeError, ValueError) as exc:
                log("cannot write reply: %r" % (exc,))


def _write(stream, text: str) -> None:
    if isinstance(stream, (io.TextIOBase,)):
        stream.write(text)
    else:
        stream.write(text.encode("utf-8"))
    stream.flush()


# ----------------------------------------------------------------------------- install / remove
SERVER_ENTRY = {"command": "undo-ai", "args": ["mcp"]}
MCP_AGENTS = ("claude", "cursor", "gemini", "codex", "kiro")
_JSON_FILES = {
    "claude": (".mcp.json",),
    "cursor": (".cursor", "mcp.json"),
    "gemini": (".gemini", "settings.json"),
    "kiro": (".kiro", "settings", "mcp.json"),
}
_TOML_FILE = (".codex", "config.toml")
_TOML_HEADER = re.compile(r"^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*(?:undo-ai|\"undo-ai\")[ \t]*(?:\.[^\]\n]*)?\][ \t]*(?:#.*?)?[ \t]*\r?$",
                          re.M)
_ANY_TABLE = re.compile(r"^[ \t]*\[.*$", re.M)


def mcp_path(root: str, agent: str) -> str:
    if agent == "codex":
        return os.path.join(root, *_TOML_FILE)
    if agent in _JSON_FILES:
        return os.path.join(root, *_JSON_FILES[agent])
    raise UndoAIError("unknown agent '%s' (supported: %s)" % (agent, ", ".join(MCP_AGENTS)))


def _read_text(path: str) -> Optional[str]:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return fh.read()


def _toml_check(text: str, path: str) -> None:
    try:
        import tomllib      # Python 3.11+
    except ImportError:
        return
    try:
        tomllib.loads(text)
    except Exception as exc:      # noqa: BLE001
        raise UndoAIError("%s is not valid TOML (%s); undo-ai will not modify it" % (path, exc))


def _toml_blocks(text: str) -> List[Tuple[int, int]]:
    """(start, end) character spans of our table and its sub-tables."""
    spans = []
    headers = [(m.start(), m.group(0)) for m in _ANY_TABLE.finditer(text)]
    for i, (pos, line) in enumerate(headers):
        if _TOML_HEADER.match(line):
            end = headers[i + 1][0] if i + 1 < len(headers) else len(text)
            spans.append((pos, end))
    return spans


def _toml_installed(text: str) -> bool:
    return any(_TOML_HEADER.match(m.group(0)) for m in _ANY_TABLE.finditer(text))


def _toml_text_block(nl: str) -> str:
    return nl.join(["[mcp_servers.undo-ai]", 'command = "undo-ai"', 'args = ["mcp"]', ""])


# OZ-013
def install(root: str, agent: str) -> Tuple[str, bool]:
    path = mcp_path(root, agent)
    if agent == "codex":
        text = _read_text(path)
        if text is not None:
            _toml_check(text, path)
            if _toml_installed(text):
                return path, False
        nl = "\r\n" if text and "\r\n" in text else "\n"
        base = text or ""
        if base and not base.endswith("\n"):
            base += nl
        if base.strip():
            base += nl
        new = base + _toml_text_block(nl)
        _toml_check(new, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _atomic_write(path, new.encode("utf-8"))
        return path, True
    data = hooks._load(path)
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise UndoAIError("%s: 'mcpServers' is not an object" % path)
    if SERVER_NAME in servers:
        return path, False
    servers[SERVER_NAME] = dict(SERVER_ENTRY, args=list(SERVER_ENTRY["args"]))
    hooks._save(path, data)
    return path, True


# OZ-013
def remove(root: str, agent: str) -> Tuple[str, bool]:
    path = mcp_path(root, agent)
    if not os.path.exists(path):
        return path, False
    if agent == "codex":
        text = _read_text(path) or ""
        _toml_check(text, path)
        spans = _toml_blocks(text)
        if not spans:
            return path, False
        new = text
        for s, e in reversed(spans):
            new = new[:s] + new[e:]
        nl = "\r\n" if "\r\n" in text else "\n"
        new = re.sub(r"(\r?\n){3,}$", lambda m: nl, new) if new.strip() else ""
        _toml_check(new, path)
        _atomic_write(path, new.encode("utf-8"))
        return path, True
    data = hooks._load(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or SERVER_NAME not in servers:
        return path, False
    del servers[SERVER_NAME]
    if not servers:
        del data["mcpServers"]
    hooks._save(path, data)
    return path, True


# OZ-013
def status(root: str) -> Dict[str, str]:
    """agent -> 'installed' | 'not installed' | 'unreadable'."""
    out = {}
    for agent in MCP_AGENTS:
        path = mcp_path(root, agent)
        try:
            if agent == "codex":
                text = _read_text(path)
                on = bool(text) and _toml_installed(text)
            else:
                servers = hooks._load(path).get("mcpServers")
                on = isinstance(servers, dict) and SERVER_NAME in servers
            out[agent] = "installed" if on else "not installed"
        except (UndoAIError, OSError, UnicodeError):
            out[agent] = "unreadable"
    return out
