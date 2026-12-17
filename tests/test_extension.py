"""OZ-011: command plugins, format registry, Repo.write_content, --json output."""
import json
import os
import sys

import pytest

from undo_ai import commands, explain as ex
from undo_ai.cli import record_undo
from undo_ai.store import UndoAIError

from conftest import read, requires_symlinks, run_cli, write

pytestmark = pytest.mark.oz("OZ-011")


# ------------------------------------------------------------- command plugins
def _plugin_dir(tmp_path, monkeypatch, files):
    d = tmp_path / "plugins"
    d.mkdir()
    for name, src in files.items():
        (d / (name + ".py")).write_text(src, encoding="utf-8")
    monkeypatch.setattr(commands, "__path__", list(commands.__path__) + [str(d)])
    monkeypatch.syspath_prepend(str(tmp_path))
    return d


@pytest.fixture
def clean_modules():
    before = set(sys.modules)
    yield
    for name in set(sys.modules) - before:
        if name.startswith("undo_ai.commands."):
            del sys.modules[name]


def test_command_plugin_loads(proj, tmp_path, monkeypatch, capsys, clean_modules):
    _plugin_dir(tmp_path, monkeypatch, {"hello": (
        "def register(sub):\n"
        "    s = sub.add_parser('hello')\n"
        "    s.set_defaults(fn=lambda a: print('hello plugin') or 0)\n")})
    code, o, e = run_cli(capsys, "hello")
    assert code == 0 and "hello plugin" in o


def test_broken_plugin_does_not_crash_cli(proj, tmp_path, monkeypatch, capsys, clean_modules):
    _plugin_dir(tmp_path, monkeypatch, {
        "bad_import": "raise RuntimeError('boom')\n",
        "bad_register": "def register(sub):\n    raise ValueError('nope')\n",
        "good": "def register(sub):\n    sub.add_parser('good').set_defaults(fn=lambda a: 0)\n"})
    code, o, e = run_cli(capsys, "good")
    assert code == 0
    warns = [ln for ln in e.splitlines() if "plugin" in ln]
    assert len(warns) == 2 and any("boom" in w for w in warns)
    from undo_ai.store import Repo
    Repo(str(proj)).init()
    code, o, e = run_cli(capsys, "info")      # builtin commands still work
    assert code == 0 and "checkpoints" in o


# ------------------------------------------------------------- format registry
@pytest.fixture
def formats_registry(monkeypatch):
    monkeypatch.setattr(ex, "_FORMATS", dict(ex._FORMATS))
    return ex


def test_register_format_takes_priority(formats_registry):
    seen = []

    def fn(path, old, new):
        seen.append(path)
        return ex.Explanation("custom", "custom summary")

    ex.register_format([".csv", "TXT"], "custom", fn)
    assert ex.explain("a.csv", b"a", b"b").summary == "custom summary"
    assert ex.explain("b.txt", b"a", b"b").kind == "custom"       # overrides the builtin text path
    assert seen == ["a.csv", "b.txt"]
    assert ex.explain("c.py", b"a\n", b"b\n").kind == "text"


def test_register_format_error_falls_back(formats_registry):
    def boom(path, old, new):
        raise RuntimeError("bad parser")

    ex.register_format([".txt"], "custom", boom)
    res = ex.explain("x.txt", b"one\n", b"two\n")
    assert res.kind == "text" and res.added == 1 and res.removed == 1


def test_formats_package_is_lazy_and_tolerant(formats_registry):
    import undo_ai.formats as pkg
    assert callable(getattr(pkg, "_load"))
    ex._formats_loaded = False
    assert ex.explain("x.bin", b"\0a", b"\0b").kind == "binary"
    assert ex._formats_loaded is True


# ------------------------------------------------------------- write_content
def test_write_content_safety_and_redo(proj, repo, capsys):
    write(proj, "a.txt", "one\n")
    repo.snap("base")
    write(proj, "a.txt", "agent edit\n")
    res = repo.write_content("a.txt", b"mine\n", "hunk")
    assert res["errors"] == [] and res["safety"] is not None and res["landed"] is not None
    assert read(proj, "a.txt") == b"mine\n"
    # the pre-write state (the agent's edit) is in the safety checkpoint
    assert repo.entry_bytes(res["safety"].snapshot.files["a.txt"]) == b"agent edit\n"
    assert repo.entry_bytes(res["landed"].snapshot.files["a.txt"]) == b"mine\n"
    record_undo(repo, res["safety"], res["landed"], res["landed"], ["a.txt"], ["a.txt"])
    code, o, e = run_cli(capsys, "redo")
    assert code == 0
    assert read(proj, "a.txt") == b"agent edit\n"


def test_write_content_creates_new_file(proj, repo):
    write(proj, "a.txt", "x\n")
    repo.snap("base")
    res = repo.write_content("sub/new.txt", b"hi", "create")
    assert res["errors"] == [] and read(proj, "sub/new.txt") == b"hi"


def test_write_content_rejects_ignored_and_large(proj, repo):
    write(proj, ".gitignore", "secret.txt\n")
    write(proj, "secret.txt", "s\n")
    repo.snap("base")
    with pytest.raises(UndoAIError):
        repo.write_content("secret.txt", b"changed", "x")
    assert read(proj, "secret.txt") == b"s\n"
    repo.set_config("max_file_mb", 0.001)
    with pytest.raises(UndoAIError):
        repo.write_content("big.txt", b"x" * 5000, "x")
    assert not os.path.exists(os.path.join(str(proj), "big.txt"))


@requires_symlinks
def test_write_content_rejects_links(proj, repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    write(proj, "a.txt", "x\n")
    os.symlink(str(outside), os.path.join(str(proj), "lnk"))
    os.symlink(str(tmp_path / "t.txt"), os.path.join(str(proj), "flink.txt"))
    repo.snap("base")
    with pytest.raises(UndoAIError):
        repo.write_content("lnk/f.txt", b"x", "x")
    with pytest.raises(UndoAIError):
        repo.write_content("flink.txt", b"x", "x")
    assert not (outside / "f.txt").exists() and not (tmp_path / "t.txt").exists()
    with pytest.raises(UndoAIError):
        repo.write_content("../escape.txt", b"x", "x")


# ------------------------------------------------------------- --json
def test_status_json(proj, repo, capsys):
    write(proj, "a.txt", "one\n")
    repo.snap("first")
    write(proj, "a.txt", "two\n")
    write(proj, "b.txt", "new\n")
    code, o, e = run_cli(capsys, "status", "--json")
    d = json.loads(o)
    assert code == 0 and d["schema"] == 1 and "\x1b" not in o and "undo-ai diff" not in o
    assert set(d["checkpoint"]) == {"id", "ref", "label", "source", "time"}
    assert d["checkpoint"]["ref"] == "@" and d["checkpoint"]["label"] == "first"
    kinds = {c["path"]: c["kind"] for c in d["changes"]}
    assert kinds == {"a.txt": "M", "b.txt": "A"}
    assert all(set(c) == {"path", "kind", "summary"} for c in d["changes"])
    assert d["untracked"] == []


def test_status_json_without_checkpoints(proj, capsys):
    from undo_ai.store import Repo
    Repo(str(proj)).init()
    import shutil
    for n in os.listdir(os.path.join(str(proj), ".undo-ai")):
        if n in ("checkpoints", "manifests"):
            shutil.rmtree(os.path.join(str(proj), ".undo-ai", n), ignore_errors=True)
    code, o, e = run_cli(capsys, "status", "--json")
    d = json.loads(o)
    assert d["schema"] == 1 and "changes" in d and "untracked" in d


def test_log_json(proj, repo, capsys):
    write(proj, "a.txt", "one\n")
    repo.snap("first")
    write(proj, "a.txt", "two\n")
    repo.snap("second")
    code, o, e = run_cli(capsys, "log", "--json", "-n", "5")
    d = json.loads(o)
    assert code == 0 and d["schema"] == 1
    cps = d["checkpoints"]
    assert cps[0]["ref"] == "@" and cps[0]["label"] == "second" and cps[1]["ref"] == "@~1"
    assert all(set(c) == {"ref", "id", "time", "source", "label", "stats"} for c in cps)
    assert isinstance(cps[0]["stats"], dict)
    code, o, e = run_cli(capsys, "log", "--json", "-n", "1")
    assert len(json.loads(o)["checkpoints"]) == 1


def test_diff_stat_json(proj, repo, capsys):
    write(proj, "a.txt", "one\n")
    repo.snap("first")
    write(proj, "a.txt", "two\n")
    code, o, e = run_cli(capsys, "diff", "--stat", "--json")
    d = json.loads(o)
    assert code == 0 and d["schema"] == 1 and d["from"] == "@" and d["to"] == "working tree"
    assert d["changes"] == [{"path": "a.txt", "kind": "M", "summary": "+1 -1 lines"}]
    repo.snap("second")
    code, o, e = run_cli(capsys, "diff", "--stat", "--json", "@~1", "@")
    d = json.loads(o)
    assert d["from"] == "@~1" and d["to"] == "@" and len(d["changes"]) == 1
    code, o, e = run_cli(capsys, "diff", "--json")
    assert json.loads(o)["schema"] == 1
