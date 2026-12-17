"""OZ-012: local web interface (undo-ai ui)."""
import http.client
import json
import os
import re
import shutil
import subprocess
import threading

import pytest

from undo_ai import ui, ui_assets

from conftest import make_xlsx, read, run_cli, tree, write

pytestmark = pytest.mark.oz("OZ-012")


class Client:
    def __init__(self, srv):
        self.srv = srv

    def req(self, method, path, body=None, token=True, headers=None, host=None, raw=None):
        h = {"Host": "127.0.0.1:%d" % self.srv.port if host is None else host}
        if token:
            h["X-Undo-Token"] = self.srv.token
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            payload = r.read()
            return r.status, dict((k.lower(), v) for k, v in r.getheaders()), payload
        finally:
            conn.close()

    def get(self, path, **kw):
        s, h, b = self.req("GET", path, **kw)
        return s, (json.loads(b) if b and h.get("content-type", "").startswith("application/json") else b)

    def post(self, path, body=None, **kw):
        s, h, b = self.req("POST", path, body=body if body is not None else {}, **kw)
        return s, (json.loads(b) if b else None)


@pytest.fixture
def app(repo, proj):
    write(proj, "a.txt", "one\n")
    write(proj, "src/b.py", "x = 1\n")
    write(proj, "keep.txt", "keep\n")
    repo.snap("first", source="claude")
    write(proj, "a.txt", "two\n")
    write(proj, "src/b.py", "x = 2\n")
    os.remove(os.path.join(str(proj), "keep.txt"))
    write(proj, "new.txt", "new\n")
    repo.snap("second", source="cursor")
    srv = ui.make_server(repo, 0)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    yield Client(srv)
    srv.shutdown()
    srv.server_close()
    t.join(5)


# ------------------------------------------------------------------ security
def test_binds_loopback_only(app):
    assert app.srv.server_address[0] == "127.0.0.1"
    assert app.srv.port > 0 and app.srv.url.startswith("http://127.0.0.1:")


def test_token_is_random_and_long(repo):
    a, b = ui.make_server(repo, 0), ui.make_server(repo, 0)
    try:
        assert a.token != b.token and len(a.token) >= 40
    finally:
        a.server_close()
        b.server_close()


def test_no_token_is_403(app):
    for path in ("/", "/app.js", "/app.css", "/api/log", "/api/status"):
        s, _, _ = app.req("GET", path, token=False)
        assert s == 403, path
    s, _, _ = app.req("POST", "/api/snap", body={}, token=False)
    assert s == 403
    s, _, _ = app.req("GET", "/api/log", headers={"X-Undo-Token": "wrong"})
    assert s == 403


def test_wrong_host_is_403(app):
    for host in ("evil.example.com", "evil.example.com:%d" % app.srv.port, "127.0.0.1:1", "127.0.0.1", ""):
        s, _, _ = app.req("GET", "/api/log", host=host)
        assert s == 403, host
    s, _, _ = app.req("GET", "/api/log", host="localhost:%d" % app.srv.port)
    assert s == 200


def test_foreign_origin_post_is_403(app):
    before = len(app.srv.repo.checkpoints())
    for origin in ("http://evil.example.com", "null", "http://127.0.0.1:1", "https://127.0.0.1:%d" % app.srv.port):
        s, _ = app.post("/api/snap", {"label": "x"}, headers={"Origin": origin})
        assert s == 403, origin
    s, _ = app.post("/api/undo", {"ref": "@~1", "dry_run": False}, headers={"Sec-Fetch-Site": "cross-site"})
    assert s == 403
    assert len(app.srv.repo.checkpoints()) == before
    s, _ = app.post("/api/snap", {"label": "x"}, headers={"Origin": "http://127.0.0.1:%d" % app.srv.port})
    assert s == 200


def test_get_cannot_change_state(app, proj):
    snap = tree(proj)
    for path in ("/api/undo", "/api/redo", "/api/snap"):
        s, h, _ = app.req("GET", path)
        assert s == 405, path
        s, _, _ = app.req("PUT", path, body={})
        assert s == 405
    s, _, _ = app.req("GET", "/api/undo?ref=@~1&dry_run=false")
    assert s == 405
    s, _, _ = app.req("POST", "/api/log", body={})
    assert s == 405
    assert tree(proj) == snap


def test_post_needs_json(app):
    s, _, _ = app.req("POST", "/api/snap", raw=b"{}", headers={"Content-Type": "text/plain"})
    assert s == 415
    s, _, b = app.req("POST", "/api/snap", raw=b"{nope", headers={"Content-Type": "application/json"})
    assert s == 400 and b"Traceback" not in b
    s, _, _ = app.req("POST", "/api/snap", raw=b"[]", headers={"Content-Type": "application/json"})
    assert s == 400
    s, _, _ = app.req("POST", "/api/snap", raw=b"x" * 70000, headers={"Content-Type": "application/json"})
    assert s == 413


def test_token_url_sets_cookie_and_redirects(app):
    srv = app.srv
    s, h, _ = app.req("GET", "/?t=%s" % srv.token, token=False)
    assert s == 302 and h["location"] == "/"
    cookie = h["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and srv.token in cookie
    s, _, _ = app.req("GET", "/?t=bad", token=False)
    assert s == 403
    jar = cookie.split(";")[0]
    s, h, b = app.req("GET", "/", token=False, headers={"Cookie": jar})
    assert s == 200 and b"<title>undo-ai</title>" in b
    s, h, b = app.req("GET", "/api/log", token=False, headers={"Cookie": jar})
    assert s == 200


def test_security_headers_everywhere(app):
    paths = [("/", 200), ("/app.js", 200), ("/app.css", 200), ("/api/log", 200), ("/nope", 404)]
    for path, want in paths:
        s, h, _ = app.req("GET", path)
        assert s == want, path
        assert h["content-security-policy"] == (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        assert h["x-content-type-options"] == "nosniff"
        assert h["referrer-policy"] == "no-referrer"
    s, h, _ = app.req("GET", "/api/log", token=False)       # also on errors
    assert s == 403 and "content-security-policy" in h


def test_page_has_no_inline_script_or_style(app):
    html = ui_assets.INDEX_HTML
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\sstyle\s*=|\son[a-z]+\s*=|<style", html, re.I)
    assert "http://" not in html and "https://" not in html and "//cdn" not in html
    assert "innerHTML" not in ui_assets.APP_JS and "insertAdjacentHTML" not in ui_assets.APP_JS
    assert "eval(" not in ui_assets.APP_JS and "document.write" not in ui_assets.APP_JS
    assert "prefers-color-scheme:dark" in ui_assets.APP_CSS


def test_errors_never_leak_a_traceback(app, monkeypatch):
    def boom(repo, query):
        raise RuntimeError("secret internals")
    monkeypatch.setitem(ui.GET_ROUTES, "/api/log", boom)
    s, h, b = app.req("GET", "/api/log")
    assert s == 500 and b"secret" not in b and b"Traceback" not in b
    s, _, b = app.req("GET", "/api/diff")
    assert s == 400 and b"Traceback" not in b


# ----------------------------------------------------------------------- API
def test_log_content(app):
    s, d = app.get("/api/log")
    assert s == 200 and d["schema"] == 1 and d["total"] == 2
    new, old = d["checkpoints"]
    assert (new["ref"], new["source"], new["label"]) == ("@", "cursor", "second")
    assert (old["ref"], old["source"], old["label"]) == ("@~1", "claude", "first")
    assert new["added"] == 1 and new["modified"] == 2 and new["deleted"] == 1
    assert old["added"] == 3 and old["time"].endswith("Z")
    assert [c["id"] for c in d["checkpoints"]] == [c.id for c in reversed(app.srv.repo.checkpoints())]


def test_status_and_changes(app, proj):
    write(proj, "a.txt", "three\n")
    s, d = app.get("/api/status")
    assert s == 200 and d["checkpoint"]["ref"] == "@" and d["redo"]["available"] is False
    assert [c["path"] for c in d["changes"]] == ["a.txt"] and d["changes"][0]["kind"] == "M"
    s, d = app.get("/api/changes?from=@~1&to=@")
    assert s == 200 and d["count"] == 4
    kinds = {c["path"]: c["kind"] for c in d["changes"]}
    assert kinds == {"a.txt": "M", "src/b.py": "M", "keep.txt": "D", "new.txt": "A"}
    s, d = app.get("/api/changes?from=root&to=@~1")
    assert d["count"] == 3 and {c["kind"] for c in d["changes"]} == {"A"}
    s, d = app.get("/api/changes?from=nonsense")
    assert s == 400 and "unknown checkpoint" in d["error"]


def test_diff_text_and_injection(app):
    s, d = app.get("/api/diff?from=@~1&to=@&path=a.txt")
    assert s == 200
    x = d["explanation"]
    assert x["kind"] == "text" and any(ln.startswith("-one") for ln in x["lines"]) and any(ln.startswith("+two") for ln in x["lines"])
    for bad in ("../outside.txt", "..%2F..%2Fetc%2Fpasswd", "/etc/passwd", "not-in-manifest.txt", "a.txt/../a.txt", ""):
        s, d = app.get("/api/diff?from=@~1&to=@&path=" + bad)
        assert s in (400, 404), bad


def test_diff_xlsx_cells(app, proj):
    write(proj, "t.xlsx", make_xlsx({"S": {"A1": "x", "B2": 5}}))
    app.srv.repo.snap("x1")
    write(proj, "t.xlsx", make_xlsx({"S": {"A1": "y", "B2": 5}}))
    s, d = app.get("/api/diff?from=@&to=working&path=t.xlsx")
    assert s == 200 and d["explanation"]["kind"] == "xlsx"
    assert any(ln.startswith("~ S!A1") for ln in d["explanation"]["lines"])


def test_snap_via_api(app, proj):
    write(proj, "z.txt", "z\n")
    s, d = app.post("/api/snap", {"label": "from ui"})
    assert s == 200 and d["created"] and d["checkpoint"]["label"] == "from ui" and d["checkpoint"]["source"] == "manual"
    s, d = app.post("/api/snap", {"label": "again"})
    assert s == 200 and d["created"] is False
    s, d = app.post("/api/snap", {"label": 5})
    assert s == 400


# ------------------------------------------------------------------- actions
def test_undo_dry_run_changes_nothing(app, proj):
    before = tree(proj)
    cps = len(app.srv.repo.checkpoints())
    s, d = app.post("/api/undo", {"ref": "@~1", "paths": [], "dry_run": True})
    assert s == 200 and d["dry_run"] is True and d["count"] == 4
    actions = {c["path"]: c["action"] for c in d["changes"]}
    assert actions == {"a.txt": "revert", "src/b.py": "revert", "keep.txt": "recreate", "new.txt": "delete"}
    s, d = app.post("/api/undo", {"ref": "@~1"})            # dry-run is the default
    assert s == 200 and d["dry_run"] is True
    s, d = app.post("/api/redo", {"dry_run": True})
    assert s == 200 and d["nothing"] is True
    assert tree(proj) == before
    assert len(app.srv.repo.checkpoints()) == cps


def test_undo_restores_tree_then_cli_redo_brings_it_back(app, proj, capsys):
    after = tree(proj)
    s, d = app.post("/api/undo", {"ref": "@~1", "paths": [], "dry_run": False})
    assert s == 200 and d["restored"] == 4 and d["errors"] == [] and d["redo"]["available"] is True
    assert read(proj, "a.txt") == b"one\n" and read(proj, "keep.txt") == b"keep\n"
    assert not os.path.exists(os.path.join(str(proj), "new.txt"))
    code, o, e = run_cli(capsys, "redo")                        # the CLI sees the UI's undo
    assert code == 0, o + e
    assert tree(proj) == after


def test_undo_one_file_and_redo_through_ui(app, proj):
    after = tree(proj)
    s, d = app.post("/api/undo", {"ref": "@~1", "paths": ["a.txt"], "dry_run": False})
    assert s == 200 and d["restored"] == 1
    assert read(proj, "a.txt") == b"one\n" and read(proj, "src/b.py") == b"x = 2\n"
    s, st = app.get("/api/status")
    assert st["redo"] == {"available": True, "stale": False}
    s, d = app.post("/api/redo", {"dry_run": True})
    assert s == 200 and [c["path"] for c in d["changes"]] == ["a.txt"]
    assert read(proj, "a.txt") == b"one\n"                      # preview did not write
    s, d = app.post("/api/redo", {"dry_run": False})
    assert s == 200 and d["ok"] is True and "Redone" in d["message"] and "\x1b" not in d["message"]
    assert tree(proj) == after
    s, st = app.get("/api/status")
    assert st["redo"]["available"] is False


def test_undo_takes_safety_checkpoint(app, proj):
    write(proj, "a.txt", "unsaved work\n")
    n = len(app.srv.repo.checkpoints())
    s, d = app.post("/api/undo", {"ref": "@~1", "dry_run": False})
    assert s == 200 and d["safety"]
    cps = app.srv.repo.checkpoints()
    assert len(cps) > n
    safety = next(c for c in cps if c.id == d["safety"])
    assert safety.source == "undo" and app.srv.repo.entry_bytes(safety.snapshot.files["a.txt"]) == b"unsaved work\n"


def test_undo_rejects_bad_paths_and_refs(app, proj):
    before = tree(proj)
    for bad in (["../outside.txt"], ["/etc/passwd"], ["nope.txt"], ["src/../../x"], ["src"], [""], ["a.txt", "../x"], "a.txt", [1]):
        s, d = app.post("/api/undo", {"ref": "@~1", "paths": bad, "dry_run": False})
        assert s == 400, bad
        assert "Traceback" not in json.dumps(d)
    s, d = app.post("/api/undo", {"ref": "zzzz", "dry_run": False})
    assert s == 400
    s, d = app.post("/api/undo", {"ref": "@~1", "dry_run": "false"})
    assert s == 400
    s, d = app.post("/api/undo", {"ref": 5})
    assert s == 400
    assert tree(proj) == before


def test_undo_without_ref_uses_cli_rule(app, proj):
    write(proj, "a.txt", "dirty\n")
    s, d = app.post("/api/undo", {"dry_run": True})          # same target the CLI would pick: newest checkpoint that differs
    assert s == 200 and d["target"]["ref"] == "@" and [c["path"] for c in d["changes"]] == ["a.txt"]
    s, d = app.post("/api/undo", {"dry_run": False})
    assert s == 200 and d["restored"] == 1 and read(proj, "a.txt") == b"two\n"


def test_concurrent_requests(app):
    results = []

    def hit():
        results.append(app.get("/api/log")[0])
    ts = [threading.Thread(target=hit) for _ in range(12)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert results == [200] * 12


# ------------------------------------------------------------------ front end
def test_frontend_js_syntax():
    src = ui_assets.APP_JS
    node = shutil.which("node")
    if node:
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "app.js")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(src)
            r = subprocess.run([node, "--check", p], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        return
    stripped = re.sub(r"//[^\n]*|/\*.*?\*/", "", src, flags=re.S)
    stripped = re.sub(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', '""', stripped)
    stack = []
    pairs = {")": "(", "]": "[", "}": "{"}
    for ch in stripped:
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            assert stack and stack.pop() == pairs[ch]
    assert not stack


def test_frontend_references_known_endpoints_and_ids():
    js, html = ui_assets.APP_JS, ui_assets.INDEX_HTML
    for ep in list(ui.GET_ROUTES) + list(ui.POST_ROUTES):
        assert ep in js, ep
    for m in re.finditer(r'\$\("([a-z-]+)"\)', js):
        assert 'id="%s"' % m.group(1) in html, m.group(1)
    for label in ("Restore to this checkpoint", "Undo this file", "Redo"):
        assert label in html or label in js


def test_command_registered(proj, capsys):
    with pytest.raises(SystemExit) as ei:
        run_cli(capsys, "ui", "--help")
    assert ei.value.code == 0
    o = capsys.readouterr().out
    assert "--no-open" in o and "--port" in o
    with pytest.raises(SystemExit) as ei:
        run_cli(capsys, "ui", "--port", "99999")
    assert ei.value.code == 2


# ---- QA regressions (OZ-012)
def test_port_in_use_clean_error(repo, proj, capsys):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        code, out, err = run_cli(capsys, "-C", str(proj), "ui", "--port", str(port), "--no-open")
    finally:
        s.close()
    assert code == 2
    assert "Traceback" not in err and "Traceback" not in out
    assert str(port) in err


def test_stalled_connection_times_out(repo, proj, monkeypatch):
    import socket
    import time
    monkeypatch.setattr(ui.Handler, "timeout", 0.5)
    srv = ui.make_server(repo)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        before = threading.active_count()
        sk = socket.create_connection(("127.0.0.1", srv.port))
        sk.sendall(b"POST /api/snap HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nContent-Length: 50\r\n" % srv.port)
        time.sleep(0.2)
        assert threading.active_count() > before
        deadline = time.time() + 5
        while time.time() < deadline and threading.active_count() > before:
            time.sleep(0.1)
        assert threading.active_count() <= before
        sk.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_default_handler_timeout_set():
    assert ui.Handler.timeout == ui.REQUEST_TIMEOUT == 10
