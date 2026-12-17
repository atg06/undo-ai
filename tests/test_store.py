import json
import os
import stat
import sys
import threading
import zlib

import pytest

from conftest import read, requires_symlinks, tree, write
from undo_ai.store import Repo, UndoAIError, compare


@pytest.mark.oz("OZ-001")
def test_init_idempotent(repo):
    assert repo.init() is False
    assert os.path.exists(os.path.join(repo.dir, ".gitignore"))


@pytest.mark.oz("OZ-001")
def test_find_from_subdir(repo, proj):
    sub = proj / "a" / "b"
    sub.mkdir(parents=True)
    assert Repo.find(str(sub)).root == repo.root


@pytest.mark.oz("OZ-001")
def test_find_missing(tmp_path):
    with pytest.raises(UndoAIError):
        Repo.find(str(tmp_path))


@pytest.mark.oz("OZ-001")
def test_snap_dedupes(repo, proj):
    write(proj, "a.txt", "1")
    cp1, made1, _ = repo.snap("one")
    cp2, made2, _ = repo.snap("two")
    assert made1 and not made2 and cp1.id == cp2.id
    write(proj, "a.txt", "2")
    cp3, made3, _ = repo.snap("three")
    assert made3 and cp3.stats == {"files": 1, "M": 1}


@pytest.mark.oz("OZ-001")
def test_objects_compressed_and_verified(repo, proj):
    write(proj, "a.txt", "hello " * 1000)
    cp, _, _ = repo.snap()
    h = cp.snapshot.files["a.txt"]["h"]
    p = repo._obj_path(h)
    assert os.path.getsize(p) < 200
    assert repo.get_object(h) == b"hello " * 1000
    with open(p, "wb") as fh:
        fh.write(zlib.compress(b"tampered"))
    with pytest.raises(UndoAIError, match="corrupted"):
        repo.get_object(h)


@pytest.mark.oz("OZ-001", "OZ-004")
def test_full_restore_cycle(repo, proj):
    write(proj, "keep.txt", "same")
    write(proj, "mod.txt", "original")
    write(proj, "gone.txt", "will be deleted by agent")
    write(proj, "dir/deep/file.py", "print(1)\n")
    base, _, _ = repo.snap("base")
    before = tree(proj)
    # the "agent" does things
    write(proj, "mod.txt", "changed by agent")
    os.remove(os.path.join(str(proj), "gone.txt"))
    write(proj, "new/nested/created.md", "# new")
    os.remove(os.path.join(str(proj), "dir", "deep", "file.py"))
    res = repo.restore(base)
    assert not res["errors"]
    assert tree(proj) == before
    assert not os.path.exists(os.path.join(str(proj), "new"))   # emptied dirs pruned
    # the safety checkpoint lets us go forward again
    safety = res["safety"]
    assert safety is not None
    repo.restore(safety)
    assert read(proj, "mod.txt") == b"changed by agent"
    assert read(proj, "new/nested/created.md") == b"# new"


@pytest.mark.oz("OZ-004")
def test_restore_is_idempotent(repo, proj):
    write(proj, "a.txt", "1")
    base, _, _ = repo.snap()
    write(proj, "a.txt", "2")
    write(proj, "b.txt", "x")
    repo.restore(base)
    t = tree(proj)
    res = repo.restore(base)
    assert res["changes"] == [] and tree(proj) == t


@pytest.mark.oz("OZ-004")
def test_restore_subset_of_paths(repo, proj):
    write(proj, "a.txt", "1")
    write(proj, "src/b.txt", "1")
    base, _, _ = repo.snap()
    write(proj, "a.txt", "2")
    write(proj, "src/b.txt", "2")
    write(proj, "src/c.txt", "new")
    repo.restore(base, paths=["src"])
    assert read(proj, "a.txt") == b"2"
    assert read(proj, "src/b.txt") == b"1"
    assert not os.path.exists(os.path.join(str(proj), "src", "c.txt"))


@pytest.mark.oz("OZ-004", "OZ-009")
def test_large_files_never_deleted(repo, proj):
    repo.set_config("max_file_mb", 0.001)       # ~1 KB
    write(proj, "small.txt", "a")
    base, _, snap = repo.snap()
    write(proj, "huge.bin", b"x" * 5000)        # created after the checkpoint but too big to track
    write(proj, "small.txt", "b")
    res = repo.restore(base)
    assert os.path.exists(os.path.join(str(proj), "huge.bin"))
    assert [c.path for c in res["changes"]] == ["small.txt"]


@pytest.mark.oz("OZ-002", "OZ-009")
def test_ignored_files_untouched(repo, proj):
    write(proj, ".gitignore", "secret.env\nbuild/\n")
    base, _, snap = repo.snap()
    assert "secret.env" not in snap.files
    write(proj, "secret.env", "TOKEN=1")
    write(proj, "build/out.o", b"\x00\x01")
    repo.restore(base)
    assert read(proj, "secret.env") == b"TOKEN=1"
    assert read(proj, "build/out.o") == b"\x00\x01"


@pytest.mark.oz("OZ-002")
def test_undoaiignore_and_nested_gitignore(repo, proj):
    write(proj, ".undoaiignore", "*.cache\n")
    write(proj, "sub/.gitignore", "local.txt\n")
    write(proj, "sub/local.txt", "x")
    write(proj, "local.txt", "x")
    write(proj, "a.cache", "x")
    snap = repo.scan()
    assert "sub/local.txt" not in snap.files and "local.txt" in snap.files and "a.cache" not in snap.files


@pytest.mark.oz("OZ-004")
@pytest.mark.skipif(sys.platform == "win32", reason="posix modes")
def test_exec_bit_restored(repo, proj):
    p = write(proj, "run.sh", "#!/bin/sh\n")
    os.chmod(p, 0o755)
    base, _, _ = repo.snap()
    os.chmod(p, 0o644)
    ch = compare(base.snapshot, repo.scan())
    assert [c.kind for c in ch] == ["T"]
    repo.restore(base)
    assert os.stat(p).st_mode & 0o111


@pytest.mark.oz("OZ-004")
def test_readonly_file_restored(repo, proj):
    p = write(proj, "ro.txt", "v1")
    base, _, _ = repo.snap()
    os.chmod(p, stat.S_IREAD)
    try:
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        write(proj, "ro.txt", "v2")
        os.chmod(p, stat.S_IREAD)
        res = repo.restore(base)
        assert not res["errors"]
        assert read(proj, "ro.txt") == b"v1"
    finally:
        os.chmod(p, stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.oz("OZ-009")
@requires_symlinks
def test_symlinks_not_followed(repo, proj, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("outside")
    os.symlink(str(outside), os.path.join(str(proj), "link"))
    snap = repo.scan()
    assert snap.files["link"] == {"l": str(outside)}
    assert not any(k.startswith("link/") for k in snap.files)
    base, _, _ = repo.snap()
    os.unlink(os.path.join(str(proj), "link"))
    repo.restore(base)
    assert os.readlink(os.path.join(str(proj), "link")) == str(outside)
    assert (outside / "x.txt").read_text() == "outside"


@pytest.mark.oz("OZ-009")
def test_malicious_manifest_cannot_escape(repo, proj, tmp_path):
    write(proj, "a.txt", "1")
    cp, _, _ = repo.snap()
    mp = repo._manifest_path(cp.name)
    with open(mp) as fh:
        data = json.load(fh)
    data["files"]["../escaped.txt"] = data["files"]["a.txt"]
    with open(mp, "w") as fh:
        json.dump(data, fh)
    cp = repo.resolve("@")
    assert "../escaped.txt" not in cp.snapshot.files      # invalid paths are dropped on load
    repo.restore(cp)
    assert not (tmp_path / "escaped.txt").exists()
    with pytest.raises(UndoAIError, match="outside project"):
        repo._abs("../escaped.txt")


@pytest.mark.oz("OZ-001", "OZ-003")
def test_resolve_refs(repo, proj):
    ids = []
    for i in range(3):
        write(proj, "a.txt", str(i))
        ids.append(repo.snap()[0].id)
    assert repo.resolve("@").id == ids[2]
    assert repo.resolve("@~2").id == ids[0]
    assert repo.resolve(ids[1][:5]).id == ids[1]
    with pytest.raises(UndoAIError):
        repo.resolve("@~9")
    with pytest.raises(UndoAIError):
        repo.resolve("zzzz")


@pytest.mark.oz("OZ-001")
def test_unicode_and_spaces_in_names(repo, proj):
    write(proj, "Çiftlik Planı/şükrü ğüşİ.txt", "merhaba")
    base, _, _ = repo.snap()
    os.remove(os.path.join(str(proj), "Çiftlik Planı", "şükrü ğüşİ.txt"))
    repo.restore(base)
    assert read(proj, "Çiftlik Planı/şükrü ğüşİ.txt") == b"merhaba"


@pytest.mark.oz("OZ-001")
def test_empty_file_and_binary(repo, proj):
    write(proj, "empty", b"")
    write(proj, "bin.dat", bytes(range(256)) * 10)
    base, _, _ = repo.snap()
    write(proj, "empty", b"now full")
    write(proj, "bin.dat", b"\x00")
    repo.restore(base)
    assert read(proj, "empty") == b""
    assert read(proj, "bin.dat") == bytes(range(256)) * 10


@pytest.mark.oz("OZ-001")
def test_concurrent_snaps_are_safe(repo, proj):
    """Agent hooks can fire at the same time; the store must stay consistent."""
    for i in range(30):
        write(proj, "f%d.txt" % i, "x" * i)
    errors = []

    def worker(n):
        try:
            for _ in range(5):
                Repo(str(proj)).snap("t%d" % n, allow_empty=True)
        except Exception as exc:     # pragma: no cover
            errors.append(exc)

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    cps = repo.checkpoints()
    assert len(cps) == 30
    for cp in cps:
        for e in cp.snapshot.files.values():
            repo.get_object(e["h"])     # every object present and valid
    leftovers = [n for dp, dn, fn in os.walk(repo.dir) for n in fn if n.endswith(".tmp.undo-ai")]
    assert not leftovers


@pytest.mark.oz("OZ-001")
def test_crash_before_meta_is_invisible(repo, proj):
    write(proj, "a.txt", "1")
    repo.snap()
    # simulate a crash after the manifest but before the commit marker
    with open(repo._manifest_path("99999999999999999999-deadbeef"), "w") as fh:
        json.dump({"files": {}}, fh)
    assert len(repo.checkpoints()) == 1


@pytest.mark.oz("OZ-001")
def test_gc_keeps_recent_and_redo(repo, proj, monkeypatch):
    import undo_ai.store as st
    monkeypatch.setattr(st, "GC_GRACE_SECONDS", -10)
    for i in range(10):
        write(proj, "a.txt", "version %d" % i)
        repo.snap()
    first = repo.checkpoints()[0]
    repo.set_state(undone=[{"safety": first.id, "to": first.id, "paths": []}])
    r = repo.gc(keep=3)
    ids = [c.id for c in repo.checkpoints()]
    assert len(ids) == 4 and first.id in ids
    assert r["objects_removed"] == 6
    for c in repo.checkpoints():
        for e in c.snapshot.files.values():
            repo.get_object(e["h"])


@pytest.mark.oz("OZ-001")
def test_cache_detects_same_size_edit(repo, proj):
    write(proj, "a.txt", "aaaa")
    base, _, _ = repo.snap()
    write(proj, "a.txt", "bbbb")      # same size, mtime within racy window -> must rehash
    assert [c.kind for c in compare(base.snapshot, repo.scan())] == ["M"]


@pytest.mark.oz("OZ-004", "OZ-009")
def test_folder_in_place_of_file_is_not_destroyed(repo, proj):
    write(proj, "thing", "file")
    base, _, _ = repo.snap()
    os.remove(os.path.join(str(proj), "thing"))
    write(proj, "thing/node_modules/x.js", "ignored content")
    res = repo.restore(base)
    assert res["errors"]                         # reported, not silently clobbered
    assert read(proj, "thing/node_modules/x.js") == b"ignored content"
