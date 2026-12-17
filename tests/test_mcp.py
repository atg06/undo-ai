import json
import os
import subprocess
import sys

import pytest

from conftest import read, write
from undo_ai import mcp as core
from undo_ai.cli import main

pytestmark = pytest.mark.oz("OZ-013")


class Client:
    def __init__(self, root):
        self.srv = core.Server(str(root))
        self.n = 0

    def raw(self, line):
        out = self.srv.handle_line(line)
        return None if out is None else json.loads(out)

    def req(self, method, params=None):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        return self.raw(json.dumps(msg))

    def tool(self, name, **args):
        r = self.req("tools/call", {"name": name, "arguments": args})
        assert "result" in r, r
        return r["result"]


@pytest.fixture
def cl(repo, proj):
    write(proj, "a.txt", "one\n")
    repo.snap("base")
    return Client(proj)


def test_initialize_and_list(cl):
    r = cl.req("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})["result"]
    assert r["protocolVersion"] == "2025-11-25"
    assert r["serverInfo"]["name"] == "undo-ai"
    assert r["capabilities"] == {"tools": {}}
    assert cl.raw('{"jsonrpc":"2.0","method":"notifications/initialized"}') is None
    assert cl.req("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-11-25"
    assert cl.req("initialize", {"protocolVersion": "2025-03-26"})["result"]["protocolVersion"] == "2025-03-26"
    assert cl.req("ping")["result"] == {}
    tools = cl.req("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["undo_checkpoint", "undo_status", "undo_diff", "undo_log",
                                          "undo_restore", "undo_redo"]
    for t in tools:
        assert t["inputSchema"]["type"] == "object" and t["description"]


def test_every_tool(cl, proj):
    r = cl.tool("undo_checkpoint", label="x")
    assert not r.get("isError") and r["structuredContent"]["created"] is False
    write(proj, "a.txt", "one\ntwo\n")
    write(proj, "b.txt", "new\n")
    st = cl.tool("undo_status")
    assert {c["path"] for c in st["structuredContent"]["changes"]} == {"a.txt", "b.txt"}
    assert "a.txt" in st["content"][0]["text"] and st["content"][0]["type"] == "text"
    d = cl.tool("undo_diff", paths=["a.txt"])
    assert "+two" in d["content"][0]["text"]
    d = cl.tool("undo_diff", max_lines=1)
    assert "hidden" in d["content"][0]["text"] or d["structuredContent"]["changes"]
    r = cl.tool("undo_checkpoint", label="second")
    assert r["structuredContent"]["created"] is True
    d = cl.tool("undo_diff", ref="@~1", to="@")
    assert len(d["structuredContent"]["changes"]) == 2
    lg = cl.tool("undo_log", limit=1)
    assert len(lg["structuredContent"]["checkpoints"]) == 1 and lg["structuredContent"]["total"] == 2
    assert cl.tool("undo_redo")["content"][0]["text"] == "Nothing to redo."


def test_restore_dry_run_then_real_and_redo(cl, proj):
    write(proj, "a.txt", "changed\n")
    write(proj, "n.txt", "extra\n")
    r = cl.tool("undo_restore")                      # default: dry run
    assert r["structuredContent"]["dry_run"] is True and r["structuredContent"]["plan"]
    assert read(proj, "a.txt") == b"changed\n" and os.path.exists(str(proj / "n.txt"))
    r = cl.tool("undo_restore", dry_run=False)
    assert not r.get("isError"), r
    assert read(proj, "a.txt") == b"one\n" and not os.path.exists(str(proj / "n.txt"))
    r = cl.tool("undo_redo")                         # dry run
    assert "Would redo" in r["content"][0]["text"] and read(proj, "a.txt") == b"one\n"
    r = cl.tool("undo_redo", dry_run=False)
    assert not r.get("isError"), r
    assert read(proj, "a.txt") == b"changed\n" and read(proj, "n.txt") == b"extra\n"


def test_restore_paths_and_errors(cl, proj):
    write(proj, "a.txt", "x\n")
    write(proj, "b.txt", "y\n")
    cl.tool("undo_restore", paths=["a.txt"], dry_run=False)
    assert read(proj, "a.txt") == b"one\n" and read(proj, "b.txt") == b"y\n"
    bad = cl.tool("undo_restore", ref="nope")
    assert bad["isError"] is True and "unknown checkpoint" in bad["content"][0]["text"]
    assert cl.tool("undo_restore", dry_run="yes")["isError"] is True
    assert cl.tool("undo_log", limit=-1)["isError"] is True


def test_protocol_errors(cl):
    assert cl.raw("{not json")["error"]["code"] == -32700
    assert cl.raw("{not json")["id"] is None
    assert cl.req("nope/method")["error"]["code"] == -32601
    assert cl.req("tools/call", {"name": "undo_nothing"})["error"]["code"] == -32602
    assert cl.req("tools/call", {})["error"]["code"] == -32602
    assert cl.req("tools/call", {"name": "undo_log", "arguments": []})["error"]["code"] == -32602
    assert cl.req("tools/call", "str")["error"]["code"] == -32602
    assert cl.raw("[1]")["error"]["code"] == -32600
    assert cl.raw("") is None
    # notifications never get an answer, even unknown ones
    assert cl.raw('{"jsonrpc":"2.0","method":"tools/list"}') is None
    assert cl.raw('{"jsonrpc":"2.0","method":"whatever/else"}') is None
    assert cl.raw('{"jsonrpc":"2.0","id":9,"method":"ping"}')["id"] == 9


def test_no_project_is_a_tool_error(tmp_path):
    c = Client(tmp_path)
    r = c.tool("undo_status")
    assert r["isError"] is True and "undo-ai" in r["content"][0]["text"]
    assert c.req("ping")["result"] == {}


def test_serve_loop_in_process(cl, proj):
    import io
    inp = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\nbroken\n')
    out = io.BytesIO()
    assert core.serve(str(proj), stdin=inp, stdout=out) == 0
    lines = out.getvalue().decode().splitlines()
    assert [json.loads(x).get("id") for x in lines] == [1, None]


def test_real_subprocess(repo, proj):
    write(proj, "a.txt", "hi\n")
    env = dict(os.environ)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "undo_checkpoint", "arguments": {"label": "s"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "undo_status", "arguments": {}}}]
    stdin = "\n".join(json.dumps(m) for m in msgs) + "\nnot json\n"
    p = subprocess.run([sys.executable, "-m", "undo_ai", "mcp", "-C", str(proj)], input=stdin.encode(),
                       capture_output=True, timeout=60, env=env)
    assert p.returncode == 0, p.stderr
    lines = [ln for ln in p.stdout.decode().splitlines()]
    parsed = [json.loads(ln) for ln in lines]                 # every stdout line is valid JSON
    assert [m.get("id") for m in parsed] == [1, 2, 3, 4, None]
    assert parsed[0]["result"]["protocolVersion"] == "2025-11-25"
    assert parsed[4]["error"]["code"] == -32700
    assert "Clean" in parsed[3]["result"]["content"][0]["text"]


# ------------------------------------------------------------------ install / remove
AGENT_FILES = {"claude": ".mcp.json", "cursor": ".cursor/mcp.json", "gemini": ".gemini/settings.json",
               "kiro": ".kiro/settings/mcp.json", "codex": ".codex/config.toml"}


def run(capsys, *a):
    code = main(list(a))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


@pytest.mark.parametrize("agent", ["claude", "cursor", "gemini", "kiro"])
def test_install_json_merge_idempotent(repo, proj, capsys, agent):
    rel = AGENT_FILES[agent]
    write(proj, rel, json.dumps({"keep": 1, "mcpServers": {"other": {"command": "x"}}}))
    for _ in range(2):
        code, o, e = run(capsys, "mcp", "install", agent)
        assert code == 0
    data = json.loads(read(proj, rel))
    assert data["keep"] == 1 and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["undo-ai"] == {"command": "undo-ai", "args": ["mcp"]}
    assert "already installed" in o
    assert run(capsys, "mcp", "status")[1].count("installed") >= 1
    line = [ln for ln in run(capsys, "mcp", "status")[1].splitlines() if ln.split()[0] == agent][0]
    assert line.split(None, 1)[1] == "installed"
    run(capsys, "mcp", "remove", agent)
    run(capsys, "mcp", "remove", agent)
    data = json.loads(read(proj, rel))
    assert "undo-ai" not in data["mcpServers"] and data["mcpServers"]["other"] == {"command": "x"}


@pytest.mark.parametrize("agent", ["claude", "cursor", "gemini", "kiro"])
def test_install_creates_and_remove_cleans(repo, proj, capsys, agent):
    run(capsys, "mcp", "install", agent)
    assert json.loads(read(proj, AGENT_FILES[agent]))["mcpServers"]["undo-ai"]["args"] == ["mcp"]
    run(capsys, "mcp", "remove", agent)
    assert "mcpServers" not in json.loads(read(proj, AGENT_FILES[agent]))


@pytest.mark.parametrize("agent", ["claude", "cursor", "gemini", "kiro"])
def test_broken_json_untouched(repo, proj, capsys, agent):
    rel = AGENT_FILES[agent]
    write(proj, rel, "{ broken,")
    code, o, e = run(capsys, "mcp", "install", agent)
    assert code == 2 and "not valid JSON" in e
    assert read(proj, rel) == b"{ broken,"
    assert run(capsys, "mcp", "remove", agent)[0] == 2
    assert read(proj, rel) == b"{ broken,"
    assert "unreadable" in run(capsys, "mcp", "status")[1]


def test_codex_toml(repo, proj, capsys):
    original = '# my config\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "o"\nargs = ["a"]\n\n[profiles.p]\nk = 1\n'
    write(proj, ".codex/config.toml", original)
    for _ in range(2):
        assert run(capsys, "mcp", "install", "codex")[0] == 0
    text = read(proj, ".codex/config.toml").decode()
    assert text.startswith(original) and text.count("[mcp_servers.undo-ai]") == 1
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib:
        d = tomllib.loads(text)
        assert d["mcp_servers"]["undo-ai"] == {"command": "undo-ai", "args": ["mcp"]}
        assert d["mcp_servers"]["other"]["command"] == "o" and d["profiles"]["p"]["k"] == 1
    assert "codex   installed" in run(capsys, "mcp", "status")[1]
    run(capsys, "mcp", "remove", "codex")
    assert read(proj, ".codex/config.toml").decode().strip() == original.strip()
    assert "codex   not installed" in run(capsys, "mcp", "status")[1]


def test_codex_toml_middle_and_subtable_and_new_file(repo, proj, capsys):
    text = '[a]\nx = 1\n\n[mcp_servers.undo-ai]\ncommand = "undo-ai"\n\n[mcp_servers.undo-ai.env]\nK = "v"\n\n[b]\ny = 2\n'
    write(proj, ".codex/config.toml", text)
    assert "already installed" in run(capsys, "mcp", "install", "codex")[1]
    run(capsys, "mcp", "remove", "codex")
    left = read(proj, ".codex/config.toml").decode()
    assert "undo-ai" not in left and "[a]" in left and "[b]" in left
    os.remove(str(proj / ".codex" / "config.toml"))
    run(capsys, "mcp", "install", "codex")
    assert read(proj, ".codex/config.toml").decode().startswith("[mcp_servers.undo-ai]")


def test_codex_broken_toml_untouched(repo, proj, capsys):
    pytest.importorskip("tomllib")
    write(proj, ".codex/config.toml", "this is = = broken\n")
    assert run(capsys, "mcp", "install", "codex")[0] == 2
    assert read(proj, ".codex/config.toml") == b"this is = = broken\n"


def test_unknown_agent_rejected(repo, capsys):
    with pytest.raises(SystemExit):
        main(["mcp", "install", "vim"])


# ---- QA regressions (OZ-013)
def test_lone_surrogate_label_does_not_kill_server(cl, proj):
    import io
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "undo_checkpoint", "arguments": {"label": "\ud800x"}}}
    ping = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
    write(proj, "a.txt", "changed\n")
    inp = io.BytesIO((json.dumps(msg) + "\n" + json.dumps(ping) + "\n").encode())
    out = io.BytesIO()
    assert core.serve(str(proj), stdin=inp, stdout=out) == 0
    ids = [json.loads(x).get("id") for x in out.getvalue().decode().splitlines()]
    assert ids == [1, 2]


@pytest.mark.skipif(os.name != "posix", reason="non-UTF-8 file names need posix")
def test_non_utf8_filename_does_not_kill_server(cl, proj):
    import io
    with open(os.path.join(os.fsencode(str(proj)), b"bad\xff.txt"), "wb") as fh:
        fh.write(b"x\n")
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "undo_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"}]
    inp = io.BytesIO(("\n".join(json.dumps(m) for m in msgs) + "\n").encode())
    out = io.BytesIO()
    assert core.serve(str(proj), stdin=inp, stdout=out) == 0
    ids = [json.loads(x).get("id") for x in out.getvalue().decode().splitlines()]
    assert ids == [1, 2]


def test_serve_survives_unexpected_error_with_32603(cl, proj, monkeypatch):
    import io

    def boom(self, line):
        raise UnicodeEncodeError("utf-8", "x", 0, 1, "boom")
    calls = {"n": 0}
    orig = core.Server.handle_line

    def flaky(self, line):
        calls["n"] += 1
        return boom(self, line) if calls["n"] == 1 else orig(self, line)
    monkeypatch.setattr(core.Server, "handle_line", flaky)
    inp = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    out = io.BytesIO()
    assert core.serve(str(proj), stdin=inp, stdout=out) == 0
    rows = [json.loads(x) for x in out.getvalue().decode().splitlines()]
    assert rows[0]["error"]["code"] == -32603 and rows[1]["result"] == {}


def test_codex_crlf_idempotent(tmp_path):
    p = tmp_path / ".codex"
    p.mkdir()
    cfg = p / "config.toml"
    cfg.write_bytes(b'model = "x"\r\n\r\n[other]\r\na = 1\r\n')
    path, changed = core.install(str(tmp_path), "codex")
    assert changed
    first = cfg.read_bytes()
    assert b"\n" not in first.replace(b"\r\n", b"")
    assert core.status(str(tmp_path))["codex"] == "installed"
    _, changed = core.install(str(tmp_path), "codex")
    assert not changed and cfg.read_bytes() == first
    _, removed = core.remove(str(tmp_path), "codex")
    assert removed
    after = cfg.read_bytes()
    assert b"undo-ai" not in after and b"\n" not in after.replace(b"\r\n", b"")
    assert core.status(str(tmp_path))["codex"] == "not installed"
    assert after.startswith(b'model = "x"\r\n')


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "never-tracked.txt"])
@pytest.mark.parametrize("tool", ["undo_restore", "undo_diff"])
def test_invalid_paths_are_errors(cl, proj, tool, bad):
    write(proj, "a.txt", "two\n")
    r = cl.tool(tool, paths=[bad])
    assert r["isError"] is True
    assert "not tracked" in r["content"][0]["text"]
