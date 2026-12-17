import io
import json
import os
import subprocess
import sys

import pytest

from conftest import make_xlsx, read, run_cli, tree, write
from undo_ai.store import Repo


@pytest.mark.oz("OZ-010")
def test_help_and_version(capsys):
    code, out, _ = run_cli(capsys)
    assert code == 0 and "undo" in out
    with pytest.raises(SystemExit):
        run_cli(capsys, "--version")


@pytest.mark.oz("OZ-010")
def test_not_initialized(proj, capsys):
    code, out, err = run_cli(capsys, "status")
    assert code == 2 and "undo-ai init" in err


@pytest.mark.oz("OZ-001", "OZ-009")
def test_init_refuses_home(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    code, _, err = run_cli(capsys, "init")
    assert code == 2 and "refusing" in err


@pytest.mark.oz("OZ-003", "OZ-004")
def test_agent_session_end_to_end(proj, capsys):
    write(proj, "app.py", "print('hi')\n")
    write(proj, "budget.xlsx", make_xlsx({"Sheet1": {"A1": "Rent", "B1": 100}}))
    assert run_cli(capsys, "init")[0] == 0
    original = tree(proj)

    # simulate an agent turn
    write(proj, "app.py", "print('hello world')\n")
    write(proj, "budget.xlsx", make_xlsx({"Sheet1": {"A1": "Rent", "B1": 999}}))
    write(proj, "junk/tmp.txt", "agent scratch")

    code, out, _ = run_cli(capsys, "status")
    assert code == 0 and "3 changes" in out
    assert "Sheet1!B1: 100 -> 999" in out
    code, out, _ = run_cli(capsys, "diff")
    assert "+print('hello world')" in out
    code, out, _ = run_cli(capsys, "diff", "--stat")
    assert "app.py" in out
    code, out, _ = run_cli(capsys, "undo", "--dry-run")
    assert "Would restore 3 files" in out and tree(proj) != original
    code, out, _ = run_cli(capsys, "undo", "-y")
    assert code == 0 and tree(proj) == original
    code, out, _ = run_cli(capsys, "redo")
    assert code == 0 and read(proj, "junk/tmp.txt") == b"agent scratch"


@pytest.mark.oz("OZ-004")
def test_repeated_undo_walks_back(proj, capsys):
    run_cli(capsys, "init")
    states = []
    for i in range(3):
        write(proj, "doc.txt", "v%d" % i)
        run_cli(capsys, "snap", "-m", "step %d" % i)
        states.append(tree(proj))
    write(proj, "doc.txt", "uncommitted")
    run_cli(capsys, "undo", "-y")
    assert read(proj, "doc.txt") == b"v2"
    run_cli(capsys, "undo", "-y")
    assert read(proj, "doc.txt") == b"v1"
    run_cli(capsys, "undo", "-y")
    assert read(proj, "doc.txt") == b"v0"
    run_cli(capsys, "undo", "-y")
    assert "doc.txt" not in tree(proj)       # init checkpoint had no doc.txt
    code, out, _ = run_cli(capsys, "undo", "-y")
    assert "Nothing to undo" in out
    run_cli(capsys, "redo")
    assert read(proj, "doc.txt") == b"v0"


@pytest.mark.oz("OZ-004", "OZ-007")
def test_hook_turn_then_undo(proj, capsys, monkeypatch):
    """Claude-style: snapshot before prompt and after turn; 'undo' reverts the turn."""
    run_cli(capsys, "init")
    write(proj, "a.txt", "mine")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(proj), "hook_event_name": "UserPromptSubmit"})))
    assert run_cli(capsys, "snap", "--hook", "claude", "-m", "before-prompt")[1] == ""   # no stdout for Claude
    write(proj, "a.txt", "agent edit")
    write(proj, "b.txt", "agent new")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(proj)})))
    run_cli(capsys, "snap", "--hook", "claude", "-m", "after-agent-turn")
    code, out, _ = run_cli(capsys, "undo", "-y")
    assert read(proj, "a.txt") == b"mine" and not os.path.exists(os.path.join(str(proj), "b.txt"))


@pytest.mark.oz("OZ-007")
def test_cursor_hook_output(proj, capsys, monkeypatch):
    run_cli(capsys, "init")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"hook_event_name": "beforeSubmitPrompt", "workspace_roots": [str(proj)]})))
    code, out, _ = run_cli(capsys, "snap", "--hook", "cursor", "-m", "before-prompt")
    assert code == 0 and json.loads(out) == {"continue": True}


@pytest.mark.oz("OZ-007")
def test_hook_never_fails(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)          # not initialized
    monkeypatch.setattr(sys, "stdin", io.StringIO("garbage{"))
    code, out, err = run_cli(capsys, "snap", "--hook", "claude")
    assert code == 0 and out == "" and err == ""


@pytest.mark.oz("OZ-004")
def test_undo_single_path(proj, capsys):
    write(proj, "a.txt", "a1")
    write(proj, "b.txt", "b1")
    run_cli(capsys, "init")
    write(proj, "a.txt", "a2")
    write(proj, "b.txt", "b2")
    run_cli(capsys, "snap", "-m", "agent turn")
    run_cli(capsys, "undo", "b.txt", "-y")
    assert read(proj, "a.txt") == b"a2" and read(proj, "b.txt") == b"b1"


@pytest.mark.oz("OZ-004")
def test_undo_explicit_ref(proj, capsys):
    run_cli(capsys, "init")
    write(proj, "a.txt", "1")
    run_cli(capsys, "snap")
    write(proj, "a.txt", "2")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "@~1", "-y")
    assert read(proj, "a.txt") == b"1"


@pytest.mark.oz("OZ-003", "OZ-010")
def test_log_show_info_config(proj, capsys, tmp_path):
    write(proj, "a.txt", "first")
    run_cli(capsys, "init")
    write(proj, "a.txt", "second")
    run_cli(capsys, "snap", "-m", "my label")
    code, out, _ = run_cli(capsys, "log")
    assert "my label" in out and "@~1" in out
    code, out, _ = run_cli(capsys, "show", "@~1", "a.txt")
    assert out == "first"
    target = tmp_path / "copy.txt"
    run_cli(capsys, "show", "@", "a.txt", "-o", str(target))
    assert target.read_text() == "second"
    code, out, _ = run_cli(capsys, "info")
    assert "checkpoints  2" in out
    assert run_cli(capsys, "config", "keep", "50")[0] == 0
    assert Repo(str(proj)).config["keep"] == 50
    code, _, err = run_cli(capsys, "config", "keep", "abc")
    assert code == 2


@pytest.mark.oz("OZ-006")
def test_report_html(proj, capsys):
    run_cli(capsys, "init")
    write(proj, "x.py", "<script>alert(1)</script>\n")
    out_file = proj / "r.html"
    code, out, _ = run_cli(capsys, "report", "-o", str(out_file))
    html = out_file.read_text(encoding="utf-8")
    assert code == 0 and "&lt;script&gt;" in html and "<script>alert" not in html
    assert "files changed" in html


@pytest.mark.oz("OZ-007", "OZ-010")
def test_hooks_install_merge_idempotent(proj, capsys):
    run_cli(capsys, "init")
    settings = proj / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}))
    run_cli(capsys, "hooks", "install", "claude")
    run_cli(capsys, "hooks", "install", "claude")
    data = json.loads(settings.read_text())
    assert data["model"] == "opus"
    cmds = [h["command"] for g in data["hooks"]["Stop"] for h in g["hooks"]]
    assert cmds.count("echo hi") == 1 and sum("undo-ai snap --hook" in c for c in cmds) == 1
    assert len(data["hooks"]["UserPromptSubmit"]) == 1
    run_cli(capsys, "hooks", "install", "cursor")
    cur = json.loads((proj / ".cursor" / "hooks.json").read_text())
    assert cur["version"] == 1 and len(cur["hooks"]["beforeSubmitPrompt"]) == 1
    code, out, _ = run_cli(capsys, "hooks", "status")
    st = dict(l.split() for l in out.splitlines() if l.strip())
    assert st == {"claude": "on", "cursor": "on", "gemini": "off", "codex": "off"}
    run_cli(capsys, "hooks", "remove")
    code, out, _ = run_cli(capsys, "hooks", "status")
    assert set(dict(l.split() for l in out.splitlines() if l.strip()).values()) == {"off"}
    data = json.loads(settings.read_text())
    assert data == {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}
    assert json.loads((proj / ".cursor" / "hooks.json").read_text()) == {"version": 1}


@pytest.mark.oz("OZ-007")
def test_hooks_refuse_invalid_json(proj, capsys):
    run_cli(capsys, "init")
    (proj / ".claude").mkdir()
    (proj / ".claude" / "settings.json").write_text("{broken")
    code, _, err = run_cli(capsys, "hooks", "install", "claude")
    assert code == 2 and "not valid JSON" in err
    assert (proj / ".claude" / "settings.json").read_text() == "{broken"


@pytest.mark.oz("OZ-008")
def test_run_wraps_command(proj, capsys):
    run_cli(capsys, "init")
    script = "open('made.txt','w').write('by command')"
    code, out, _ = run_cli(capsys, "run", "--", sys.executable, "-c", script)
    assert code == 0 and "changed 1 file" in out and "made.txt" in out
    code, out, _ = run_cli(capsys, "run", "--", sys.executable, "-c", "import sys; sys.exit(3)")
    assert code == 3
    run_cli(capsys, "undo", "-y")       # last real step = before the exit-3 run (no changes) ... walk back
    run_cli(capsys, "undo", "-y")
    assert not os.path.exists(os.path.join(str(proj), "made.txt"))


@pytest.mark.oz("OZ-001", "OZ-010")
def test_gc_command(proj, capsys):
    run_cli(capsys, "init")
    for i in range(5):
        write(proj, "a.txt", str(i))
        run_cli(capsys, "snap")
    code, out, _ = run_cli(capsys, "gc", "--keep", "2")
    assert code == 0 and "Removed 4 checkpoints" in out


@pytest.mark.oz("OZ-008")
def test_watch_once(proj, capsys):
    run_cli(capsys, "init")
    import threading, time

    def agent():
        time.sleep(0.3)
        write(proj, "w.txt", "written by background app")

    threading.Thread(target=agent).start()
    code, out, _ = run_cli(capsys, "watch", "--interval", "0.1", "--settle", "0.3", "--once")
    assert code == 0 and "checkpoint" in out
    assert len(Repo(str(proj)).checkpoints()) == 2   # init (watch start deduped), auto


@pytest.mark.oz("OZ-010")
def test_module_entrypoint(proj):
    r = subprocess.run([sys.executable, "-m", "undo_ai", "--version"], capture_output=True, text=True)
    assert r.returncode == 0 and "undo-ai" in r.stdout
