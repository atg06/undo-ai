"""OZ-012: local web interface (``undo-ai ui``).

A tiny JSON API plus a single-page front end, served by the standard library only and bound to
127.0.0.1. Security model (see ofis/spec/v1.1-spec.md):

* a random token is minted at every start; it travels in the URL once, then in an HttpOnly,
  SameSite=Strict cookie (or the ``X-Undo-Token`` header);
* ``Host`` must be 127.0.0.1:PORT or localhost:PORT (DNS rebinding);
* state-changing requests are POST only, JSON only, and a foreign ``Origin`` is refused (CSRF);
* only manifest paths are accepted; no stack traces ever leave the server;
* strict CSP, no inline script or style.

Actions go through the very same code as the CLI (``Repo.restore`` + ``cli.record_undo``; redo
runs ``cli.cmd_redo``).
"""
from __future__ import annotations

import contextlib
import hmac
import io
import json
import re
import secrets
import signal
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from . import cli, ui_assets
from .store import Repo, Snapshot, UndoAIError, compare, valid_rel

BIND_HOST = "127.0.0.1"          # OZ-012: never anything else
MAX_BODY = 64 * 1024
MAX_PATHS = 2000
MAX_DIFF_LINES = 4000
MAX_SUMMARIES = 300              # same cap as the CLI
MAX_LISTED = 5000
TOKEN_HEADER = "X-Undo-Token"
REQUEST_TIMEOUT = 10             # OZ-012: seconds a socket may stall (half-sent requests)

# OZ-012: sent with every response
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "frame-ancestors 'none'")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


class UIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, repo: Repo, port: int = 0, token: Optional[str] = None):
        self.repo = repo
        self.token = token or secrets.token_urlsafe(32)      # OZ-012
        self.lock = threading.Lock()                         # one mutating action at a time
        ThreadingHTTPServer.__init__(self, (BIND_HOST, port), Handler)
        self.port = self.server_address[1]
        self.cookie_name = "undo_ai_%d" % self.port          # cookies are not isolated per port

    @property
    def url(self) -> str:
        return "http://%s:%d/" % (BIND_HOST, self.port)

    @property
    def start_url(self) -> str:
        return "%s?t=%s" % (self.url, self.token)

    def allowed_hosts(self) -> Tuple[str, str]:
        return ("127.0.0.1:%d" % self.port, "localhost:%d" % self.port)


# ------------------------------------------------------------------ API logic
def _iso(time_ns: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time_ns / 1e9))


def _cp_json(repo: Repo, cps: list, cp) -> dict:
    i = len(cps) - 1 - next(k for k, c in enumerate(cps) if c.name == cp.name)
    st = cp.stats
    return {"id": cp.id, "ref": "@" if i == 0 else "@~%d" % i, "label": cp.label, "source": cp.source,
            "time": _iso(cp.time_ns), "time_ns": cp.time_ns, "stats": dict(st),
            "added": st.get("A", 0), "modified": st.get("M", 0) + st.get("T", 0), "deleted": st.get("D", 0)}


def api_log(repo: Repo, query: Dict[str, List[str]]) -> dict:
    cps = repo.checkpoints()
    try:
        limit = int(query.get("limit", ["500"])[0])
    except ValueError:
        raise HttpError(400, "limit must be a number")
    rows = list(reversed(cps))
    if limit > 0:
        rows = rows[:limit]
    return {"schema": cli.JSON_SCHEMA, "total": len(cps),
            "checkpoints": [_cp_json(repo, cps, cp) for cp in rows]}


def _redo_state(repo: Repo) -> dict:
    stack = cli._stack(repo)
    if not stack:
        return {"available": False, "stale": False}
    return {"available": True, "stale": bool(cli._stale(repo, stack[-1]))}


def api_status(repo: Repo, query: Dict[str, List[str]]) -> dict:
    latest = repo.latest()
    cps = repo.checkpoints()
    base = {"schema": cli.JSON_SCHEMA, "project": repo.root.replace("\\", "/").rstrip("/").split("/")[-1],
            "redo": _redo_state(repo)}
    if latest is None:
        base.update({"checkpoint": None, "changes": [], "untracked": []})
        return base
    current = repo.scan(store=False)
    changes = compare(latest.snapshot, current)
    base.update({"checkpoint": _cp_json(repo, cps, latest), "changes": _changes_rows(repo, latest, None, changes),
                 "untracked": list(current.untracked)[:200]})
    return base


def _side(repo: Repo, name: Optional[str], default: str):
    """ref string -> (checkpoint or None, snapshot). 'working' = scan; 'root' = empty tree."""
    name = default if name is None else name
    if name == "working":
        return None, repo.scan(store=False)
    if name == "root":
        return None, Snapshot()
    cp = repo.resolve(name)
    return cp, cp.snapshot


def _changes_rows(repo: Repo, frm, to, changes) -> List[dict]:
    rows = []
    for ch in changes[:MAX_LISTED]:
        summ = cli.explain_change(repo, frm, to, ch).summary if len(changes) <= MAX_SUMMARIES else ""
        rows.append({"path": ch.path, "kind": ch.kind, "summary": summ})
    return rows


def _one(query: Dict[str, List[str]], key: str) -> Optional[str]:
    v = query.get(key)
    return v[0] if v else None


def _range(repo: Repo, query: Dict[str, List[str]]):
    frm_cp, a = _side(repo, _one(query, "from"), "@")
    to_cp, b = _side(repo, _one(query, "to"), "working")
    return frm_cp, to_cp, compare(a, b)


def _name(repo: Repo, cp) -> str:
    return repo.ref_name(cp) if cp is not None else "working"


def api_changes(repo: Repo, query: Dict[str, List[str]]) -> dict:
    frm, to, changes = _range(repo, query)
    return {"schema": cli.JSON_SCHEMA, "from": _name(repo, frm) if frm else _one(query, "from") or "@",
            "to": _name(repo, to) if to else _one(query, "to") or "working", "count": len(changes),
            "truncated": len(changes) > MAX_LISTED, "changes": _changes_rows(repo, frm, to, changes)}


def api_diff(repo: Repo, query: Dict[str, List[str]]) -> dict:
    path = _one(query, "path")
    if not path:
        raise HttpError(400, "path is required")
    frm, to, changes = _range(repo, query)
    by_path = {ch.path: ch for ch in changes}
    ch = by_path.get(path)          # OZ-012: manifest paths only
    if ch is None:
        raise HttpError(404, "path is not part of this comparison")
    x = cli.explain_change(repo, frm, to, ch)
    lines = [str(s) for s in x.lines[:MAX_DIFF_LINES]]
    return {"schema": cli.JSON_SCHEMA, "path": ch.path, "change": ch.kind,
            "explanation": {"kind": x.kind, "summary": x.summary, "lines": lines, "added": x.added,
                            "removed": x.removed, "note": x.note, "truncated": len(x.lines) > MAX_DIFF_LINES}}


# ---- actions
def _bool(body: dict, key: str, default: bool) -> bool:
    v = body.get(key, default)
    if not isinstance(v, bool):
        raise HttpError(400, "%s must be true or false" % key)
    return v


def _check_paths(repo: Repo, target, current: Snapshot, raw: Any) -> List[str]:
    """OZ-012: accept only paths that exist in the manifest of the target or of the working tree."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_PATHS or not all(isinstance(p, str) for p in raw):
        raise HttpError(400, "paths must be a list of strings")
    known = set(target.snapshot.files) | set(current.files)
    out: List[str] = []
    for p in raw:
        if not valid_rel(p) or p not in known:
            raise HttpError(400, "path is not tracked by undo-ai: %s" % p[:200])
        out.append(p)
    return out


def _plan_rows(changes, kept) -> dict:
    return {"changes": [{"path": ch.path, "kind": ch.kind, "action": cli._action(ch)} for ch in changes[:MAX_LISTED]],
            "kept": [ch.path for ch in kept[:MAX_LISTED]], "count": len(changes)}


def api_undo(repo: Repo, body: dict) -> dict:
    dry = _bool(body, "dry_run", True)               # safe default: preview
    ref = body.get("ref")
    if ref is not None and not isinstance(ref, str):
        raise HttpError(400, "ref must be a string")
    current = repo.scan(store=False)
    if ref:
        target = repo.resolve(ref)
        paths = _check_paths(repo, target, current, body.get("paths"))
    else:
        # same "go back one step" the CLI uses; paths validated against the working tree + latest
        latest = repo.latest()
        if latest is None:
            raise UndoAIError("no checkpoints yet. Run 'undo-ai snap' first.")
        paths = _check_paths(repo, latest, current, body.get("paths"))
        target = cli.implicit_undo_target(repo, current, paths)
        if target is None:
            return {"schema": cli.JSON_SCHEMA, "dry_run": dry, "target": None, "changes": [], "kept": [],
                    "count": 0, "message": "Nothing to undo: the files already match every earlier checkpoint."}
    changes, kept = repo.plan_restore(target, current, paths)
    cps = repo.checkpoints()
    res_json = {"schema": cli.JSON_SCHEMA, "dry_run": dry, "target": _cp_json(repo, cps, target),
                "skipped": list(current.untracked)[:20]}
    res_json.update(_plan_rows(changes, kept))
    if not changes:
        res_json["message"] = "Nothing to undo: already matches checkpoint %s." % target.id
        return res_json
    if dry:
        return res_json
    res = repo.restore(target, paths=paths)          # rescans: edits made meanwhile are respected
    cli.record_undo(repo, res["safety"], target, res.get("landed"), paths, [ch.path for ch in res["changes"]])
    failed = [{"path": p, "error": str(e)} for p, e in res["errors"]]
    done = len({ch.path for ch in res["changes"]} - {p for p, _ in res["errors"]})
    res_json.update({"restored": done, "errors": failed, "safety": res["safety"].id if res["safety"] else None,
                     "redo": _redo_state(repo)})
    return res_json


def _redo_preview(repo: Repo) -> dict:
    stack = cli._stack(repo)
    if not stack:
        return {"schema": cli.JSON_SCHEMA, "dry_run": True, "nothing": True, "changes": [], "kept": [], "count": 0,
                "message": "Nothing to redo."}
    entry = stack[-1]
    if cli._stale(repo, entry):
        raise HttpError(409, "new checkpoints were made after that undo, so redo would discard them")
    target = repo.by_id(entry.get("safety"))
    if target is None:
        raise HttpError(409, "the checkpoint to redo from was removed")
    undone = repo.by_id(entry.get("to"))
    landed = repo.by_id(entry.get("landed"))
    res = repo.restore(target, paths=entry.get("paths") or [], dry_run=True, label="before redo",
                       exact=set(entry.get("changed") or []), undone=undone.snapshot if undone else None,
                       landed=landed.snapshot if landed else None)
    out = {"schema": cli.JSON_SCHEMA, "dry_run": True, "nothing": False}
    out.update(_plan_rows(res["changes"], res["kept"]))
    if not res["changes"]:
        out["message"] = "Already at the state before that undo."
    return out


def api_redo(repo: Repo, body: dict) -> dict:
    if _bool(body, "dry_run", True):
        return _redo_preview(repo)
    buf = io.StringIO()
    orig = cli.repo_here
    cli.repo_here = lambda args: repo        # run the CLI's own redo against this server's repo
    try:
        with contextlib.redirect_stdout(buf):
            code = cli.cmd_redo(None)
    except UndoAIError as exc:
        raise HttpError(409, str(exc))
    finally:
        cli.repo_here = orig
    return {"schema": cli.JSON_SCHEMA, "dry_run": False, "ok": code == 0,
            "message": ANSI.sub("", buf.getvalue()).strip(), "redo": _redo_state(repo)}


def api_snap(repo: Repo, body: dict) -> dict:
    label = body.get("label", "")
    if not isinstance(label, str) or len(label) > 200 or "\x00" in label:
        raise HttpError(400, "label must be a short string")
    cp, made, snap = repo.snap(label.strip(), source="manual")
    cps = repo.checkpoints()
    return {"schema": cli.JSON_SCHEMA, "created": bool(made), "checkpoint": _cp_json(repo, cps, cp) if cp else None,
            "files": len(snap.files)}


GET_ROUTES = {"/api/log": api_log, "/api/status": api_status, "/api/changes": api_changes, "/api/diff": api_diff}
POST_ROUTES = {"/api/undo": api_undo, "/api/redo": api_redo, "/api/snap": api_snap}
ASSETS = {"/": ("text/html; charset=utf-8", ui_assets.INDEX_HTML),
          "/app.js": ("application/javascript; charset=utf-8", ui_assets.APP_JS),
          "/app.css": ("text/css; charset=utf-8", ui_assets.APP_CSS)}


# --------------------------------------------------------------------- handler
class Handler(BaseHTTPRequestHandler):
    server_version = "undo-ai-ui"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = REQUEST_TIMEOUT

    def log_message(self, fmt, *args):      # keep the terminal quiet
        pass

    # ---- plumbing
    def _send(self, status: int, body: bytes, ctype: str, headers: Optional[List[Tuple[str, str]]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)                 # OZ-012
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in headers or []:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj: dict, headers=None) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", headers)

    def _fail(self, status: int, message: str, headers=None) -> None:
        self._json(status, {"error": message}, headers)

    def _authed(self) -> bool:
        srv: UIServer = self.server           # type: ignore[assignment]
        got = self.headers.get(TOKEN_HEADER)
        if not got:
            try:
                jar = SimpleCookie(self.headers.get("Cookie", ""))
                got = jar[srv.cookie_name].value if srv.cookie_name in jar else None
            except Exception:
                got = None
        return bool(got) and hmac.compare_digest(got.encode("utf-8", "replace"), srv.token.encode("utf-8"))

    def _host_ok(self) -> bool:
        srv: UIServer = self.server           # type: ignore[assignment]
        return (self.headers.get("Host") or "").lower() in srv.allowed_hosts()

    def _origin_ok(self) -> bool:
        srv: UIServer = self.server           # type: ignore[assignment]
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ["http://" + h for h in srv.allowed_hosts()]:
            return False
        site = self.headers.get("Sec-Fetch-Site")
        return site is None or site in ("same-origin", "none")

    # ---- dispatch
    def _handle(self) -> None:
        srv: UIServer = self.server           # type: ignore[assignment]
        method = self.command
        try:
            if not self._host_ok():                          # DNS rebinding
                return self._fail(403, "forbidden: bad Host header")
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query, keep_blank_values=True)
            # entry point: /?t=TOKEN -> cookie -> clean URL
            if path == "/" and method == "GET" and "t" in query:
                if not hmac.compare_digest(query["t"][0].encode("utf-8", "replace"), srv.token.encode("utf-8")):
                    return self._fail(403, "forbidden: bad token")
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (srv.cookie_name, srv.token)
                return self._send(HTTPStatus.FOUND, b"", "text/plain; charset=utf-8",
                                  [("Location", "/"), ("Set-Cookie", cookie)])
            if not self._authed():
                return self._fail(403, "forbidden: open the URL printed by 'undo-ai ui'")
            if path in ASSETS:
                if method != "GET":
                    return self._fail(405, "method not allowed", [("Allow", "GET")])
                ctype, text = ASSETS[path]
                return self._send(200, text.encode("utf-8"), ctype)
            if path in GET_ROUTES or path in POST_ROUTES:
                want = "GET" if path in GET_ROUTES else "POST"
                if method != want:                           # OZ-012: state changes are POST only
                    return self._fail(405, "use %s for this endpoint" % want, [("Allow", want)])
                if method == "POST":
                    return self._post(srv, path)
                with srv.lock:
                    return self._json(200, GET_ROUTES[path](srv.repo, query))
            return self._fail(404, "not found")
        except HttpError as exc:
            self._fail(exc.status, exc.message)
        except UndoAIError as exc:
            self._fail(400, str(exc))
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception:                                    # OZ-012: never leak a stack trace
            try:
                self._fail(500, "internal error")
            except Exception:
                pass

    def _post(self, srv: UIServer, path: str) -> None:
        if not self._origin_ok():                            # CSRF
            return self._fail(403, "forbidden: cross-origin request")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._fail(415, "Content-Type must be application/json")
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._fail(400, "bad Content-Length")
        if n < 0 or n > MAX_BODY:
            return self._fail(413, "request too large")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._fail(400, "body must be valid JSON")
        if not isinstance(body, dict):
            return self._fail(400, "body must be a JSON object")
        with srv.lock:
            self._json(200, POST_ROUTES[path](srv.repo, body))

    do_GET = do_POST = _handle

    def _other(self) -> None:
        if not self._host_ok():
            return self._fail(403, "forbidden: bad Host header")
        if not self._authed():
            return self._fail(403, "forbidden")
        self._fail(405, "method not allowed", [("Allow", "GET, POST")])

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _other


# ------------------------------------------------------------------------ run
def make_server(repo: Repo, port: int = 0, token: Optional[str] = None) -> UIServer:
    return UIServer(repo, port, token)


def serve(repo: Repo, port: int = 0, open_browser: bool = True, out=print) -> int:
    try:
        srv = make_server(repo, port)
    except OSError as exc:
        raise UndoAIError("cannot listen on %s:%d: %s" % (BIND_HOST, port, exc.strerror or exc))

    def say(text: str) -> None:
        out(text)
        try:
            sys.stdout.flush()
        except Exception:
            pass
    say("undo-ai ui: %s" % srv.start_url)
    say("Listening on %s:%d only. Press Ctrl+C to stop." % (BIND_HOST, srv.port))
    if open_browser:
        try:
            webbrowser.open(srv.start_url)
        except Exception:
            pass
    try:                                     # SIGTERM stops as cleanly as Ctrl+C
        signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    except (ValueError, OSError, AttributeError):
        pass
    try:
        srv.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    say("Stopped.")
    return 0
