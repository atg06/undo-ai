import os
import time
import shutil
import subprocess

import pytest

from conftest import read, run_cli, tree, write
from undo_ai.patch import PHunk, PLine, apply_hunks, parse_patch
from undo_ai.store import UndoAIError

HAVE_GIT = shutil.which("git") is not None


def _states(repo, proj):
    """State A is checkpointed; the tree is then changed into state B (text only)."""
    write(proj, "keep.txt", "same\n")
    write(proj, "mod.py", "".join("line %d\n" % i for i in range(1, 21)))
    write(proj, "crlf.txt", b"a\r\nb\r\nc\r\n")
    write(proj, "nonl.txt", "one\ntwo")
    write(proj, "gone.txt", "bye\nbye\n")
    write(proj, "sub/dir/old.txt", "x\n")
    write(proj, "run.sh", "#!/bin/sh\necho 1\n")
    write(proj, "empty.txt", "")
    write(proj, "sp ace.txt", "s\n")
    repo.snap("A")
    a = tree(proj)
    write(proj, "mod.py", "".join(("line %d CHANGED\n" % i) if i in (2, 18) else "line %d\n" % i
                                  for i in range(1, 21) if i != 10))
    write(proj, "crlf.txt", b"a\r\nB\r\nc\r\nd\r\n")
    write(proj, "nonl.txt", "one\ntwo\nthree")
    os.remove(str(proj / "gone.txt"))
    os.remove(str(proj / "sub/dir/old.txt"))
    write(proj, "new/deep/file.txt", "n1\nn2\n")
    write(proj, "newempty.txt", "")
    write(proj, "ünï.txt", "unicode name\n")
    write(proj, "sp ace.txt", "s\nt\n")
    write(proj, "run.sh", "#!/bin/sh\necho 2\n")
    os.chmod(str(proj / "run.sh"), 0o755)
    return a


@pytest.mark.oz("OZ-017")
def test_export_format(repo, proj, capsys):
    write(proj, "a.txt", "1\n2\n3\n")
    write(proj, "del.txt", "d\n")
    write(proj, "img.bin", b"\x00\x01\x02")
    repo.snap("A")
    write(proj, "a.txt", "1\nTWO\n3\n")
    os.remove(str(proj / "del.txt"))
    write(proj, "new.txt", "hello\n")
    write(proj, "img.bin", b"\x00\x09\x02")
    write(proj, "img2.bin", b"\x00\x09")
    code, out, err = run_cli(capsys, "export")
    assert code == 0, err
    assert "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n 1\n-2\n+TWO\n 3\n" in out
    assert "diff --git a/del.txt b/del.txt\ndeleted file mode 100644\n--- a/del.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-d\n" in out
    assert "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1 @@\n+hello\n" in out
    assert "Binary files a/img.bin and b/img.bin differ" in out
    assert "Binary files /dev/null and b/img2.bin differ" in out
    assert "img.bin (binary)" in err and "img2.bin (binary)" in err
    code, out2, err = run_cli(capsys, "export", "new.txt")
    assert "a.txt" not in out2 and "new.txt" in out2


@pytest.mark.oz("OZ-017")
def test_export_apply_roundtrip_exact(repo, proj, capsys, tmp_path):
    a = _states(repo, proj)
    b = tree(proj)
    patch = str(tmp_path / "x.patch")
    code, out, err = run_cli(capsys, "export", "-o", patch)
    assert code == 0, err
    assert os.path.getsize(patch) > 0
    run_cli(capsys, "undo", "@", "-y")                 # back to state A
    assert tree(proj) == a
    code, out, err = run_cli(capsys, "apply", patch, "--check")
    assert code == 0, err
    assert tree(proj) == a
    code, out, err = run_cli(capsys, "apply", patch, "-y")
    assert code == 0, err
    assert tree(proj) == b
    assert os.access(str(proj / "run.sh"), os.X_OK)
    # reverse takes us back to A
    code, out, err = run_cli(capsys, "apply", patch, "--reverse", "-y")
    assert code == 0, err
    assert tree(proj) == a
    assert not os.path.exists(str(proj / "new"))
    assert not os.access(str(proj / "run.sh"), os.X_OK)


@pytest.mark.oz("OZ-017")
@pytest.mark.skipif(not HAVE_GIT, reason="git not installed")
def test_git_accepts_our_patch(repo, proj, capsys, tmp_path):
    a = _states(repo, proj)
    b = tree(proj)
    patch = str(tmp_path / "x.patch")
    assert run_cli(capsys, "export", "-o", patch)[0] == 0
    work = tmp_path / "gitside"
    work.mkdir()
    for rel, data in a.items():
        write(work, rel, data)
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=str(tmp_path))
    chk = subprocess.run(["git", "apply", "--check", patch], cwd=str(work), capture_output=True, text=True, env=env)
    assert chk.returncode == 0, chk.stderr
    subprocess.run(["git", "apply", patch], cwd=str(work), check=True, capture_output=True, env=env)
    assert tree(work) == b


@pytest.mark.oz("OZ-017")
def test_broken_patch_changes_nothing(repo, proj, capsys, tmp_path):
    write(proj, "a.txt", "1\n2\n3\n")
    write(proj, "b.txt", "x\ny\nz\n")
    repo.snap("A")
    before = tree(proj)
    n_cps = len(repo.checkpoints())
    bad = (
        "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n 1\n-2\n+TWO\n 3\n"
        "diff --git a/b.txt b/b.txt\n--- a/b.txt\n+++ b/b.txt\n@@ -1,3 +1,3 @@\n x\n-WRONG\n+Y\n z\n")
    p = tmp_path / "bad.patch"
    p.write_text(bad)
    code, out, err = run_cli(capsys, "apply", str(p), "-y")
    assert code == 2 and "b.txt" in err and "does not apply" in err
    assert tree(proj) == before and len(repo.checkpoints()) == n_cps
    p.write_text(bad.split("diff --git a/b.txt")[0] + "diff --git a/b.txt b/b.txt\n--- a/b.txt\n+++ b/b.txt\n@@ -1,3 +1,3 @@\n x\n")
    code, out, err = run_cli(capsys, "apply", str(p), "-y")
    assert code == 2 and "corrupt" in err
    assert tree(proj) == before
    p.write_text("this is not a patch\n")
    code, out, err = run_cli(capsys, "apply", str(p), "-y")
    assert code == 2 and "no patch" in err
    p.write_bytes(b"--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-1\n+9")        # truncated, no final newline
    assert run_cli(capsys, "apply", str(p), "-y")[0] == 2
    assert tree(proj) == before


@pytest.mark.oz("OZ-017")
@pytest.mark.parametrize("name", ["../evil.txt", "a/../../evil.txt", "/tmp/undoai-evil.txt", ".undo-ai/config.json"])
def test_path_attack_refused(repo, proj, capsys, tmp_path, name):
    write(proj, "ok.txt", "1\n")
    repo.snap("A")
    before = tree(proj)
    target = "b/" + name if not name.startswith("/") else name
    p = tmp_path / "evil.patch"
    p.write_text("diff --git a/x b/x\n--- /dev/null\n+++ %s\n@@ -0,0 +1 @@\n+pwned\n" % target)
    code, out, err = run_cli(capsys, "apply", str(p), "-y")
    assert code == 2
    assert tree(proj) == before
    assert not os.path.exists(os.path.join(os.path.dirname(str(proj)), "evil.txt"))
    assert not os.path.exists("/tmp/undoai-evil.txt")


@pytest.mark.oz("OZ-017")
def test_link_and_ignored_targets_refused(repo, proj, capsys, tmp_path):
    write(proj, ".gitignore", "secret.txt\nbuild/\n")
    write(proj, "ok.txt", "1\n")
    repo.snap("A")
    write(proj, "secret.txt", "s\n")
    p = tmp_path / "p.patch"
    p.write_text("--- a/secret.txt\n+++ b/secret.txt\n@@ -1 +1 @@\n-s\n+hacked\n")
    code, out, err = run_cli(capsys, "apply", str(p), "-y")
    assert code == 2 and "ignored" in err and read(proj, "secret.txt") == b"s\n"
    p.write_text("--- /dev/null\n+++ b/build/out.txt\n@@ -0,0 +1 @@\n+x\n")
    assert run_cli(capsys, "apply", str(p), "-y")[0] == 2 and not os.path.exists(str(proj / "build"))
    if hasattr(os, "symlink"):
        os.makedirs(str(tmp_path / "outside"))
        try:
            os.symlink(str(tmp_path / "outside"), str(proj / "lnk"))
        except OSError:
            return
        p.write_text("--- /dev/null\n+++ b/lnk/f.txt\n@@ -0,0 +1 @@\n+x\n")
        assert run_cli(capsys, "apply", str(p), "-y")[0] == 2
        assert not os.path.exists(str(tmp_path / "outside" / "f.txt"))


@pytest.mark.oz("OZ-017")
def test_apply_is_undoable_with_redo_and_one_safety_checkpoint(repo, proj, capsys, tmp_path):
    a = _states(repo, proj)
    b = tree(proj)
    patch = str(tmp_path / "x.patch")
    run_cli(capsys, "export", "-o", patch)
    run_cli(capsys, "undo", "@", "-y")
    n = len(repo.checkpoints())
    code, out, err = run_cli(capsys, "apply", patch, "-y")
    assert code == 0, err
    assert tree(proj) == b
    cps = repo.checkpoints()
    assert len(cps) <= n + 1                       # landed only: the safety is the existing latest state
    assert cps[-1].source == "undo"
    code, out, err = run_cli(capsys, "redo")       # redo reverts the apply
    assert code == 0, err
    assert tree(proj) == a
    code, out, err = run_cli(capsys, "apply", patch, "-y")
    assert code == 0 and tree(proj) == b
    code, out, err = run_cli(capsys, "undo", "-y")  # plain undo also reverts it
    assert code == 0, err
    assert tree(proj) == a


@pytest.mark.oz("OZ-017")
def test_reverse_on_unapplied_tree_fails(repo, proj, capsys, tmp_path):
    write(proj, "a.txt", "1\n2\n")
    repo.snap("A")
    p = tmp_path / "p.patch"
    p.write_text("--- a/a.txt\n+++ b/a.txt\n@@ -1,2 +1,2 @@\n 1\n-2\n+3\n")
    assert run_cli(capsys, "apply", str(p), "--reverse", "-y")[0] == 2
    assert read(proj, "a.txt") == b"1\n2\n"
    assert run_cli(capsys, "apply", str(p), "-y")[0] == 0 and read(proj, "a.txt") == b"1\n3\n"
    assert run_cli(capsys, "apply", str(p), "-y")[0] == 2                     # already applied


@pytest.mark.oz("OZ-017")
def test_strict_context_offset_and_ambiguity():
    base = b"".join(b"l%d\n" % i for i in range(1, 11))
    hunk = parse_patch(b"--- a/f\n+++ b/f\n@@ -5,3 +5,3 @@\n l5\n-l6\n+X\n l7\n")[0].hunks
    assert apply_hunks("f", base, hunk) == base.replace(b"l6\n", b"X\n")
    shifted = b"new\nnew2\n" + base                       # unique offset is fine
    assert apply_hunks("f", shifted, hunk) == shifted.replace(b"l6\n", b"X\n")
    with pytest.raises(UndoAIError, match="does not apply"):
        apply_hunks("f", base.replace(b"l5\n", b"L5\n"), hunk)       # no fuzz on context
    with pytest.raises(UndoAIError, match="ambiguous"):
        apply_hunks("f", base + base, parse_patch(b"--- a/f\n+++ b/f\n@@ -50,1 +50,1 @@\n-l6\n+X\n")[0].hunks)
    with pytest.raises(UndoAIError, match="does not apply"):
        apply_hunks("f", b"l1\nl2", parse_patch(b"--- a/f\n+++ b/f\n@@ -2 +2 @@\n-l2\n+x\n")[0].hunks)  # newline at end differs


@pytest.mark.oz("OZ-017")
def test_no_newline_marker_in_and_out(repo, proj, capsys, tmp_path):
    write(proj, "n.txt", "a\nb")
    repo.snap("A")
    write(proj, "n.txt", "a\nb\n")
    patch = str(tmp_path / "n.patch")
    run_cli(capsys, "export", "-o", patch)
    with open(patch, "rb") as fh:
        txt = fh.read()
    assert b"-b\n\\ No newline at end of file\n+b\n" in txt
    run_cli(capsys, "undo", "@", "-y")
    assert read(proj, "n.txt") == b"a\nb"
    assert run_cli(capsys, "apply", patch, "-y")[0] == 0
    assert read(proj, "n.txt") == b"a\nb\n"


@pytest.mark.oz("OZ-017")
def test_export_between_two_refs_and_stdin_apply(repo, proj, capsys, tmp_path, monkeypatch):
    import io
    write(proj, "a.txt", "1\n")
    repo.snap("one")
    write(proj, "a.txt", "1\n2\n")
    repo.snap("two")
    write(proj, "a.txt", "1\n2\n3\n")
    code, out, err = run_cli(capsys, "export", "@~1", "@")
    assert "+2" in out and "+3" not in out
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(out.encode())))
    run_cli(capsys, "undo", "@~1", "-y")
    assert read(proj, "a.txt") == b"1\n"
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(out.encode())))
    assert run_cli(capsys, "apply", "-", "-y")[0] == 0
    assert read(proj, "a.txt") == b"1\n2\n"


def _hunk(start, old, new):
    lines = [PLine("-", x) for x in old] + [PLine("+", x) for x in new]
    return PHunk(start, len(old), start, len(new), lines)


@pytest.mark.oz("OZ-017")
def test_apply_hunks_large_context_mismatch_search_is_fast():
    lines = [b"line %d\n" % i for i in range(100_000)]
    orig = b"".join(lines)
    h = _hunk(1, lines[50_000:60_000], [b"X\n"])        # stated line is wrong -> offset search
    t0 = time.time()
    out = apply_hunks("f", orig, [h])
    assert time.time() - t0 < 1.0                        # was ~10 s
    assert out == b"".join(lines[:50_000] + [b"X\n"] + lines[60_000:])


@pytest.mark.oz("OZ-017")
def test_apply_hunks_offset_search_semantics_unchanged():
    orig = b"a\nb\nc\nb\nc\nz\n"
    # unique elsewhere: found by offset
    assert apply_hunks("f", orig, [_hunk(1, [b"c\n", b"z\n"], [b"Q\n"])]) == b"a\nb\nc\nb\nQ\n"
    # ambiguous and not at the stated line -> error
    with pytest.raises(UndoAIError, match="ambiguous"):
        apply_hunks("f", orig, [_hunk(1, [b"b\n", b"c\n"], [b"Q\n"])])
    # ambiguous but stated line is right -> accepted
    assert apply_hunks("f", orig, [_hunk(2, [b"b\n", b"c\n"], [b"Q\n"])]) == b"a\nQ\nb\nc\nz\n"
    # missing -> error; match only before the cursor does not count
    with pytest.raises(UndoAIError, match="does not apply"):
        apply_hunks("f", orig, [_hunk(1, [b"nope\n"], [b"Q\n"])])
    with pytest.raises(UndoAIError, match="does not apply"):
        apply_hunks("f", orig, [_hunk(5, [b"z\n"], [b"Z\n"]), _hunk(1, [b"a\n"], [b"A\n"])])
