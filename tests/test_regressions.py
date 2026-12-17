"""Regression tests for issues found by independent QA (adversarial fuzzing + code review)."""
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

import pytest

from conftest import read, requires_symlinks, run_cli, tree, write
from undo_ai import store as st
from undo_ai.explain import explain, is_binary
from undo_ai.store import Repo, UndoAIError

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="posix behaviour")


# ---------------------------------------------------------------- path safety
@pytest.mark.oz("OZ-009")
@requires_symlinks
def test_restore_never_writes_through_symlinked_parent(proj, tmp_path, capsys):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.py").write_text("precious")
    write(proj, "src/a.py", "old")
    run_cli(capsys, "init")
    base = Repo(str(proj)).latest().id
    shutil.rmtree(str(proj / "src"))
    os.symlink(str(outside), str(proj / "src"))
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", base, "src/a.py", "-y")
    assert (outside / "a.py").read_text() == "precious"
    run_cli(capsys, "undo", base, "-y")             # full restore: link replaced by the real folder
    assert (outside / "a.py").read_text() == "precious"
    assert not os.path.islink(str(proj / "src")) and read(proj, "src/a.py") == b"old"


@pytest.mark.oz("OZ-009")
@requires_symlinks
def test_tampered_manifest_link_then_child_cannot_escape(repo, proj, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    write(proj, "x.txt", "x")
    cp, _, _ = repo.snap()
    mp = repo._manifest_path(cp.name)
    with open(mp) as fh:
        data = json.load(fh)
    data["files"]["a"] = {"l": str(victim)}
    data["files"]["a/evil.txt"] = data["files"]["x.txt"]
    with open(mp, "w") as fh:
        json.dump(data, fh)
    os.remove(str(proj / "x.txt"))
    repo.restore(repo.resolve("@"))
    assert not (victim / "evil.txt").exists()


@pytest.mark.oz("OZ-009")
@pytest.mark.parametrize("bad", ["../x", "/etc/x", "a/../../x", "a//b", "./a", ""])
def test_invalid_manifest_paths_rejected(repo, bad):
    with pytest.raises(UndoAIError):
        repo._abs(bad)


# -------------------------------------------------------- ignored files safe
@pytest.mark.oz("OZ-004", "OZ-009")
def test_now_ignored_file_is_backed_up_before_overwrite(proj, capsys):
    write(proj, ".env", "SECRET=old")
    run_cli(capsys, "init")
    write(proj, ".gitignore", ".env\n")
    write(proj, ".env", "SECRET=new")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "-y")
    assert read(proj, ".env") == b"SECRET=old"
    run_cli(capsys, "redo")
    assert read(proj, ".env") == b"SECRET=new"            # nothing lost


@pytest.mark.oz("OZ-004", "OZ-009")
def test_agent_deleting_gitignore_does_not_make_undo_delete_ignored_files(proj, capsys):
    write(proj, ".gitignore", ".env\n*.log\n")
    write(proj, ".env", "TOKEN=1")
    write(proj, "app.log", "log")
    write(proj, "main.py", "v1")
    run_cli(capsys, "init")
    os.remove(str(proj / ".gitignore"))                  # agent removes .gitignore
    write(proj, "main.py", "v2")
    run_cli(capsys, "snap")                              # hook snapshot now tracks .env and app.log
    code, out, _ = run_cli(capsys, "undo", "-y")
    assert read(proj, ".env") == b"TOKEN=1" and read(proj, "app.log") == b"log"
    assert read(proj, "main.py") == b"v1" and os.path.exists(str(proj / ".gitignore"))
    assert "ignored by that checkpoint" in out


@pytest.mark.oz("OZ-004", "OZ-009")
def test_redo_does_not_delete_files_ignored_by_its_target(proj, capsys):
    write(proj, "main.py", "code")
    run_cli(capsys, "init")
    write(proj, ".gitignore", "*.log\n")
    write(proj, "app.log", "log")
    write(proj, "main.py", "code2")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "-y")
    assert read(proj, "app.log") == b"log"
    run_cli(capsys, "redo")
    assert read(proj, "app.log") == b"log" and read(proj, "main.py") == b"code2"


# ------------------------------------------------------- edits during undo
@pytest.mark.oz("OZ-004")
def test_edit_while_confirming_is_not_lost(proj, capsys, monkeypatch):
    import undo_ai.cli as cli
    write(proj, "f.txt", "v1")
    run_cli(capsys, "init")
    write(proj, "f.txt", "v2")

    def fake_confirm(prompt):
        write(proj, "f.txt", "v3-typed-while-asking")
        return True

    monkeypatch.setattr(cli, "confirm", fake_confirm)
    run_cli(capsys, "undo")
    assert read(proj, "f.txt") == b"v1"
    run_cli(capsys, "redo")
    assert read(proj, "f.txt") == b"v3-typed-while-asking"


@pytest.mark.oz("OZ-004")
def test_file_changed_between_scan_and_write_is_left_alone(repo, proj, monkeypatch):
    write(proj, "f.txt", "v1")
    base, _, _ = repo.snap()
    write(proj, "f.txt", "v2")
    real_save = repo.save_checkpoint

    def save_then_edit(*a, **kw):
        r = real_save(*a, **kw)
        write(proj, "f.txt", "v3-racing")
        return r

    monkeypatch.setattr(repo, "save_checkpoint", save_then_edit)
    res = repo.restore(base)
    assert read(proj, "f.txt") == b"v3-racing"
    assert res["errors"] and "changed while undoing" in res["errors"][0][1]


@pytest.mark.oz("OZ-004")
def test_confirm_without_terminal_requires_yes(proj, capsys, monkeypatch):
    write(proj, "f.txt", "v1")
    run_cli(capsys, "init")
    write(proj, "f.txt", "v2")
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))
    code, _, err = run_cli(capsys, "undo")
    assert code == 2 and "-y" in err and read(proj, "f.txt") == b"v2"


# --------------------------------------------------------------- stat cache
@pytest.mark.oz("OZ-001")
@posix_only
def test_same_size_edit_with_preserved_mtime_is_detected(repo, proj, monkeypatch):
    p = write(proj, "a.txt", "aaaa")
    os.utime(p, ns=(1_000_000_000, 1_000_000_000))     # old mtime, like tar/unzip/cp -p
    base, _, _ = repo.snap()
    time.sleep(0.01)
    write(proj, "a.txt", "bbbb")
    os.utime(p, ns=(1_000_000_000, 1_000_000_000))     # same size, same mtime
    assert [c.kind for c in st.compare(base.snapshot, repo.scan())] == ["M"]   # ctime gives it away


@pytest.mark.oz("OZ-001")
def test_cache_window_is_relative_to_cached_scan(repo, proj, monkeypatch):
    p = write(proj, "a.txt", "aaaa")
    base, _, _ = repo.snap()
    # simulate a coarse filesystem: the edit lands in the same timestamp tick
    mt = os.stat(p).st_mtime_ns
    write(proj, "a.txt", "bbbb")
    os.utime(p, ns=(mt, mt))
    monkeypatch.setattr(st, "IS_WINDOWS", True)          # no ctime safety net
    assert [c.kind for c in st.compare(base.snapshot, repo.scan())] == ["M"]


# ------------------------------------------------------------- undo / redo
def _states(proj, capsys):
    run_cli(capsys, "init")                          # Z (empty)
    write(proj, "f.txt", "A")
    run_cli(capsys, "snap", "-m", "A")
    write(proj, "f.txt", "B")
    run_cli(capsys, "snap", "-m", "B")


@pytest.mark.oz("OZ-004")
def test_undo_undo_redo_undo(proj, capsys):
    _states(proj, capsys)
    run_cli(capsys, "undo", "-y")
    assert read(proj, "f.txt") == b"A"
    run_cli(capsys, "undo", "-y")
    assert not os.path.exists(str(proj / "f.txt"))
    run_cli(capsys, "redo")
    assert read(proj, "f.txt") == b"A"
    run_cli(capsys, "undo", "-y")
    assert not os.path.exists(str(proj / "f.txt"))


@pytest.mark.oz("OZ-004")
def test_multi_level_redo(proj, capsys):
    _states(proj, capsys)
    run_cli(capsys, "undo", "-y")
    run_cli(capsys, "undo", "-y")
    run_cli(capsys, "redo")
    run_cli(capsys, "redo")
    assert read(proj, "f.txt") == b"B"
    code, out, _ = run_cli(capsys, "redo")
    assert "Nothing to redo" in out and read(proj, "f.txt") == b"B"


@pytest.mark.oz("OZ-004")
def test_undo_after_manual_edit_does_not_resurrect_agent_state(proj, capsys):
    _states(proj, capsys)
    run_cli(capsys, "undo", "-y")                   # B -> A
    write(proj, "f.txt", "A plus my manual edit")
    run_cli(capsys, "undo", "-y")                   # back to where the undo landed, not to B
    assert read(proj, "f.txt") == b"A"


@pytest.mark.oz("OZ-004")
def test_redo_refuses_after_new_work(proj, capsys):
    _states(proj, capsys)
    run_cli(capsys, "undo", "-y")
    write(proj, "f.txt", "new agent work")
    run_cli(capsys, "snap", "-m", "next turn")
    code, _, err = run_cli(capsys, "redo")
    assert code == 2 and "redo would discard" in err
    assert read(proj, "f.txt") == b"new agent work"


@pytest.mark.oz("OZ-004")
def test_path_undo_then_redo_only_touches_that_path(proj, capsys):
    write(proj, "a.txt", "a1")
    write(proj, "b.txt", "b1")
    run_cli(capsys, "init")
    write(proj, "a.txt", "a2")
    write(proj, "b.txt", "b2")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "a.txt", "-y")
    write(proj, "b.txt", "b3 unsaved")
    run_cli(capsys, "redo")
    assert read(proj, "a.txt") == b"a2" and read(proj, "b.txt") == b"b3 unsaved"


# ------------------------------------------------------------------ gc/race
@pytest.mark.oz("OZ-001")
def test_reused_object_is_touched(repo, proj, monkeypatch):
    write(proj, "a.txt", "same")
    cp, _, _ = repo.snap()
    h = cp.snapshot.files["a.txt"]["h"]
    os.utime(repo._obj_path(h), (1, 1))
    repo.put_object(b"same")
    assert os.path.getmtime(repo._obj_path(h)) > time.time() - 60


@pytest.mark.oz("OZ-001", "OZ-004")
def test_restore_does_not_trigger_gc_of_its_target(proj, capsys, monkeypatch):
    monkeypatch.setattr(st, "GC_GRACE_SECONDS", -10)
    run_cli(capsys, "init")
    run_cli(capsys, "config", "keep", "3")
    for i in range(25):
        write(proj, "f%d.txt" % i, str(i))
        run_cli(capsys, "snap")
    repo = Repo(str(proj))
    target = repo.checkpoints()[0]
    expected = set(target.snapshot.files)
    code, out, _ = run_cli(capsys, "undo", target.id, "-y")
    assert code == 0 and set(tree(proj)) == expected and len(expected) < 25


@pytest.mark.oz("OZ-001")
def test_same_clock_tick_keeps_creation_order(repo, proj, monkeypatch):
    monkeypatch.setattr(st.time, "time_ns", lambda: 1_700_000_000_000_000_000)
    ids = []
    for i in range(6):
        write(proj, "a.txt", str(i))
        ids.append(repo.snap()[0].id)
    assert [c.id for c in repo.checkpoints()] == ids


@pytest.mark.oz("OZ-004")
def test_long_file_name_can_be_restored(repo, proj):
    name = "n" * 240 + ".txt"
    write(proj, name, "v1")
    base, _, _ = repo.snap()
    write(proj, name, "v2")
    res = repo.restore(base)
    assert not res["errors"] and read(proj, name) == b"v1"


@pytest.mark.oz("OZ-009")
@posix_only
def test_non_utf8_file_name(repo, proj):
    raw = os.path.join(os.fsencode(str(proj)), b"bad\xffname.txt")
    with open(raw, "wb") as fh:
        fh.write(b"v1")
    base, made, _ = repo.snap()
    assert made
    with open(raw, "wb") as fh:
        fh.write(b"v2")
    repo.snap()
    repo.restore(repo.resolve("@~1"))
    with open(raw, "rb") as fh:
        assert fh.read() == b"v1"


@pytest.mark.oz("OZ-004")
def test_empty_folder_from_checkpoint_survives_undo(proj, capsys):
    (proj / "logs").mkdir()
    run_cli(capsys, "init")
    write(proj, "logs/x.log", "x")
    run_cli(capsys, "undo", "-y")
    assert (proj / "logs").is_dir() and not (proj / "logs" / "x.log").exists()


@pytest.mark.oz("OZ-004", "OZ-009")
@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs a non-root posix user")
def test_unreadable_folder_is_left_alone(proj, capsys):
    write(proj, "sec/a", "d")
    run_cli(capsys, "init")
    os.chmod(str(proj / "sec"), 0)
    try:
        run_cli(capsys, "snap")
    finally:
        os.chmod(str(proj / "sec"), 0o755)
    run_cli(capsys, "undo", "-y")
    assert read(proj, "sec/a") == b"d"


@pytest.mark.oz("OZ-001")
def test_growing_file_is_not_stored_truncated(repo, proj):
    repo.set_config("max_file_mb", 0.001)
    write(proj, "big", b"x" * 2000)
    snap = repo.scan(store=True)
    assert "big" in snap.untracked and "big" not in snap.files


@pytest.mark.oz("OZ-001", "OZ-009")
def test_nested_store_is_never_tracked(repo, proj):
    repo.set_config("respect_gitignore", False)
    write(proj, "inner/.undo-ai/objects/ab/cd", b"x")
    write(proj, "inner/code.py", "x")
    files = repo.scan().files
    assert "inner/code.py" in files and not any(".undo-ai" in f for f in files)


# ------------------------------------------------------------------ CLI args
@pytest.mark.oz("OZ-003")
def test_file_names_that_look_like_refs(proj, capsys):
    write(proj, "HEADER.md", "v1")
    run_cli(capsys, "init")
    write(proj, "HEADER.md", "v2")
    run_cli(capsys, "undo", "HEADER.md", "-y")
    assert read(proj, "HEADER.md") == b"v1"


@pytest.mark.oz("OZ-003")
def test_deleted_hex_named_file_is_a_path(proj, capsys):
    run_cli(capsys, "init")
    cid = Repo(str(proj)).latest().id
    name = cid[:4]
    write(proj, name, "data")
    write(proj, "other.txt", "x")
    run_cli(capsys, "snap")
    os.remove(str(proj / name))
    write(proj, "other.txt", "changed")
    code, out, _ = run_cli(capsys, "undo", name, "-y")
    assert read(proj, name) == b"data" and read(proj, "other.txt") == b"changed"


@pytest.mark.oz("OZ-010")
def test_dash_C(proj, capsys, tmp_path, monkeypatch):
    write(proj, "f.txt", "v1")
    run_cli(capsys, "init")
    write(proj, "f.txt", "v2")
    monkeypatch.chdir(tmp_path)
    code, out, _ = run_cli(capsys, "-C", "proj", "undo", "f.txt", "-y")
    assert code == 0 and read(proj, "f.txt") == b"v1"


@pytest.mark.oz("OZ-004")
def test_untracked_path_gives_clear_error(proj, capsys):
    run_cli(capsys, "init")
    code, _, err = run_cli(capsys, "undo", "nope.txt", "-y")
    assert code == 2 and "not tracked" in err


@pytest.mark.oz("OZ-007")
def test_hook_uses_project_dir_when_cwd_is_elsewhere(proj, capsys, monkeypatch, tmp_path):
    run_cli(capsys, "init")
    write(proj, "a.txt", "new")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(elsewhere)})))
    run_cli(capsys, "snap", "--hook", "claude")
    assert len(Repo(str(proj)).checkpoints()) == 2


# ------------------------------------------------------------------- explain
def _zip(parts):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in parts.items():
            z.writestr(n, d)
    return buf.getvalue()


@pytest.mark.oz("OZ-005", "OZ-009")
def test_doctype_rejected_even_after_padding_and_utf16():
    body = '<w:document xmlns:w="x"><w:body><w:p><w:r><w:t>&e;</w:t></w:r></w:p></w:body></w:document>'
    late = '<?xml version="1.0"?><!--' + "x" * 8000 + '--><!DOCTYPE d [<!ENTITY e "EXPANDED">]>' + body
    u16 = ('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE d [<!ENTITY e "EXPANDED">]>' + body).encode("utf-16")
    for xml in (late.encode(), u16):
        x = explain("e.docx", None, _zip({"word/document.xml": xml}))
        assert x.kind == "binary" and "EXPANDED" not in "\n".join(x.lines)


@pytest.mark.oz("OZ-005", "OZ-009")
def test_zip_bomb_is_capped(monkeypatch):
    import undo_ai.explain as ex
    monkeypatch.setattr(ex, "MAX_ARCHIVE_BYTES", 1000)
    big = '<w:document xmlns:w="x"><w:body>' + "<w:p><w:r><w:t>aaaa</w:t></w:r></w:p>" * 500 + "</w:body></w:document>"
    x = explain("bomb.docx", None, _zip({"word/document.xml": big}))
    assert x.kind == "binary"


@pytest.mark.oz("OZ-005")
def test_docx_header_change_is_explained():
    docx = pytest.importorskip("docx")

    def build(h):
        d = docx.Document()
        d.add_paragraph("body")
        d.sections[0].header.paragraphs[0].text = h
        b = io.BytesIO()
        d.save(b)
        return b.getvalue()

    x = explain("r.docx", build("Draft"), build("FINAL"))
    assert "+FINAL" in x.lines


@pytest.mark.oz("OZ-005")
def test_pptx_reorder_and_notes():
    pptx = pytest.importorskip("pptx")

    def build(order, note):
        prs = pptx.Presentation()
        for t in order:
            s = prs.slides.add_slide(prs.slide_layouts[5])
            s.shapes.title.text = t
            s.notes_slide.notes_text_frame.text = note + t
        b = io.BytesIO()
        prs.save(b)
        return b.getvalue()

    a = build(["One", "Two"], "say ")
    prs = pptx.Presentation(io.BytesIO(a))
    lst = prs.slides._sldIdLst
    first = lst[0]
    lst.remove(first)
    lst.append(first)                    # reorder only
    b = io.BytesIO()
    prs.save(b)
    x = explain("d.pptx", a, b.getvalue())
    assert x.lines, "reorder must be visible"
    y = explain("d.pptx", a, build(["One", "Two"], "whisper "))
    assert any("[notes] whisper One" in l for l in y.lines)


@pytest.mark.oz("OZ-005")
def test_legacy_encodings_are_text():
    old = "Merhaba dünya\nşeker\n".encode("cp1254")
    new = "Merhaba dünya\nşekerli\n".encode("cp1254")
    assert not is_binary(old)
    x = explain("tr.txt", old, new)
    assert x.kind == "text" and x.added == 1
    u = explain("ps.txt", "a\nb\n".encode("utf-16"), "a\nc\n".encode("utf-16"))
    assert u.kind == "text" and "+c" in u.lines


@pytest.mark.parametrize("nb", [b"[1]", b'{"cells":null}', b'{"cells":[1]}', b'{"cells":[{"source":5}]}',
                                b"[" * 100000 + b"]" * 100000])
@pytest.mark.oz("OZ-005")
def test_malformed_notebooks_never_crash(nb):
    explain("x.ipynb", nb, nb + b" ")


@pytest.mark.oz("OZ-005")
def test_corrupt_deflate_never_crashes():
    good = _zip({"word/document.xml": "<a>" + "x" * 5000 + "</a>"})
    bad = bytearray(good)
    i = bad.find(b"word/document.xml") + 40
    bad[i:i + 50] = b"\xff" * 50
    explain("x.docx", None, bytes(bad))


# ------------------------------------------------------------- ignore vs git
GIT_CASES = [
    ("[]a]", ["]", "a", "b"]),
    ("[[:digit:]]x", ["1x", "ax"]),
    ("a**b", ["ab", "axxb", "a/b", "ax/yb"]),
    ("a/**/b", ["a/b", "a/x/b", "a/x/y/b"]),
    ("a/**b", ["a/b", "a/xb", "a/x/b"]),
    ("*.txt\n!keep.txt", ["x.txt", "keep.txt", "d/keep.txt"]),
    ("/root.txt", ["root.txt", "d/root.txt"]),
    ("\ufeff*.bom", ["x.bom"]),
]


@pytest.mark.oz("OZ-002")
@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize("patterns,paths", GIT_CASES)
def test_ignore_matches_git(tmp_path, patterns, paths):
    from undo_ai.ignore import Ignorer
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(patterns + "\n", encoding="utf-8")
    ig = Ignorer()
    ig.add_text(patterns)
    for p in paths:
        r = subprocess.run(["git", "-C", str(tmp_path), "check-ignore", "-q", "--no-index", p])
        assert ig.is_ignored(p, False) == (r.returncode == 0), (patterns, p)


# ---------------------------------------------------------- QA round 2
def _unignore_scenario(proj, capsys):
    write(proj, "a.txt", "base")
    run_cli(capsys, "init")
    write(proj, "a.txt", "agent")
    write(proj, ".gitignore", "*.log\n")
    write(proj, "debug.log", "LOG")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "-y")
    assert read(proj, "a.txt") == b"base" and read(proj, "debug.log") == b"LOG"


@pytest.mark.oz("OZ-004", "OZ-009")
def test_second_undo_after_unignore_does_not_delete_kept_file(proj, capsys):
    _unignore_scenario(proj, capsys)
    code, out, _ = run_cli(capsys, "undo", "-y")
    assert read(proj, "debug.log") == b"LOG" and "Nothing to undo" in out


@pytest.mark.oz("OZ-004", "OZ-007")
def test_hook_after_unignoring_undo_keeps_stack_valid(proj, capsys, monkeypatch):
    _unignore_scenario(proj, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(proj)})))
    run_cli(capsys, "snap", "--hook", "claude", "-m", "before-prompt")
    run_cli(capsys, "undo", "-y")
    assert read(proj, "a.txt") == b"base"              # did not jump forward to the agent state
    code, _, err = run_cli(capsys, "redo")
    assert code == 0 and read(proj, "a.txt") == b"agent"


@pytest.mark.oz("OZ-004", "OZ-009")
def test_redo_removes_file_the_undo_recreated_even_if_ignored(proj, capsys):
    write(proj, "f.bin", "v1")
    run_cli(capsys, "init")
    os.remove(str(proj / "f.bin"))
    write(proj, ".gitignore", "f.bin\n")
    run_cli(capsys, "snap")
    before = tree(proj)
    run_cli(capsys, "undo", "-y")
    assert read(proj, "f.bin") == b"v1"
    run_cli(capsys, "redo")
    assert tree(proj) == before


@pytest.mark.oz("OZ-004")
def test_plain_undo_after_path_undo_does_not_touch_other_files(proj, capsys):
    write(proj, "a.txt", "a1")
    write(proj, "b.txt", "b1")
    run_cli(capsys, "init")
    write(proj, "a.txt", "a2")
    write(proj, "b.txt", "b2")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "a.txt", "-y")
    write(proj, "a.txt", "manual")
    run_cli(capsys, "undo", "-y")
    assert read(proj, "a.txt") == b"a1" and read(proj, "b.txt") == b"b2"


@pytest.mark.oz("OZ-009")
@requires_symlinks
def test_home_guard_through_symlink(tmp_path, capsys, monkeypatch):
    real = tmp_path / "homereal"
    real.mkdir()
    link = tmp_path / "homelink"
    os.symlink(str(real), str(link))
    monkeypatch.setenv("HOME", str(link))
    monkeypatch.chdir(str(link))
    code, _, err = run_cli(capsys, "init")
    assert code == 2 and "refusing" in err


@pytest.mark.oz("OZ-003", "OZ-004")
def test_ref_after_path(proj, capsys):
    write(proj, "a.txt", "1")
    run_cli(capsys, "init")
    write(proj, "a.txt", "2")
    run_cli(capsys, "snap")
    run_cli(capsys, "undo", "a.txt", "@~1", "-y")
    assert read(proj, "a.txt") == b"1"


@pytest.mark.oz("OZ-007")
def test_large_hook_payload(proj, capsys, monkeypatch, tmp_path):
    run_cli(capsys, "init")
    write(proj, "x.txt", "new")
    monkeypatch.chdir(tmp_path)
    payload = json.dumps({"cwd": str(proj), "prompt": "x" * 2_000_000, "hook_event_name": "beforeSubmitPrompt"})
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
    code, out, _ = run_cli(capsys, "snap", "--hook", "cursor")
    assert json.loads(out) == {"continue": True}
    assert len(Repo(str(proj)).checkpoints()) == 2


@pytest.mark.oz("OZ-009")
def test_remove_empty_tree_never_removes_files_or_links(tmp_path):
    d = tmp_path / "d"
    (d / "a" / "b").mkdir(parents=True)
    assert Repo._remove_empty_tree(str(d)) and not d.exists()
    (d / "a").mkdir(parents=True)
    (d / "a" / "f").write_text("x")
    assert not Repo._remove_empty_tree(str(d)) and (d / "a" / "f").exists()


# ---------------------------------------------------------------- OZ-004: redo of an undo that restored an ignored file
def _undo_target_with_ignored_log(proj, capsys):
    """Checkpoint whose tree has c.log AND a .gitignore with '*.log' (c.log is ignored by its own rules)."""
    write(proj, ".gitignore", "")
    run_cli(capsys, "init")
    write(proj, "c.log", "log-data")
    repo = Repo(str(proj))
    cp, _, _ = repo.snap()
    mp = repo._manifest_path(cp.name)
    with open(mp) as fh:
        data = json.load(fh)
    ent = dict(data["files"][".gitignore"])
    ent["h"] = repo.put_object(b"*.log\n")
    ent["s"] = 6
    data["files"][".gitignore"] = ent
    with open(mp, "w") as fh:
        json.dump(data, fh)
    os.remove(str(proj / "c.log"))
    write(proj, ".gitignore", "")
    run_cli(capsys, "snap")
    return cp.id


@pytest.mark.oz("OZ-004")
def test_redo_removes_ignored_file_that_undo_wrote(proj, capsys):
    ref = _undo_target_with_ignored_log(proj, capsys)
    before = tree(proj)
    code, _, _ = run_cli(capsys, "undo", ref, "-y")
    assert code == 0 and read(proj, "c.log") == b"log-data" and read(proj, ".gitignore") == b"*.log\n"
    code, _, _ = run_cli(capsys, "redo")
    assert code == 0
    assert tree(proj) == before


@pytest.mark.oz("OZ-004")
def test_redo_keeps_ignored_file_edited_after_undo(proj, capsys):
    ref = _undo_target_with_ignored_log(proj, capsys)
    run_cli(capsys, "undo", ref, "-y")
    write(proj, "c.log", "edited by hand")
    code, out, err = run_cli(capsys, "redo")
    assert code != 0
    assert read(proj, "c.log") == b"edited by hand"
