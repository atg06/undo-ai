import json

import pytest

from conftest import run_cli, write
from undo_ai.history import grep, line_stats, timeline
from undo_ai.store import Repo


def _history(repo, proj):
    """f.txt: A(2 lines) -> M(+1) -> M(-1) -> D, then comes back in the working tree with gamma."""
    write(proj, "f.txt", "alpha\nbeta\n")
    write(proj, "other.txt", "same\n")
    c1, *_ = repo.snap("first", source="claude")
    write(proj, "f.txt", "alpha\nbeta\ngamma\n")
    c2, *_ = repo.snap("add gamma", source="cursor")
    write(proj, "other.txt", "same\nmore\n")
    c3, *_ = repo.snap("unrelated", source="manual")  # f.txt untouched: no timeline row
    write(proj, "f.txt", "alpha\ngamma\n")
    c4, *_ = repo.snap("drop beta", source="claude")
    import os
    os.remove(str(proj / "f.txt"))
    c5, *_ = repo.snap("delete", source="manual")
    return [c1, c2, c3, c4, c5]


@pytest.mark.oz("OZ-016")
def test_line_stats():
    assert line_stats(None, b"a\nb\n") == (2, 0)
    assert line_stats(b"a\nb\n", b"a\nc\nd\n") == (2, 1)
    assert line_stats(b"\x00\x01", b"x") is None


@pytest.mark.oz("OZ-016")
def test_timeline_rows(repo, proj):
    cps = _history(repo, proj)
    rows = timeline(repo, "f.txt")
    assert [r["kind"] for r in rows] == ["A", "M", "M", "D"]
    assert [r["id"] for r in rows] == [cps[i].id for i in (0, 1, 3, 4)]
    assert [(r["added"], r["removed"]) for r in rows] == [(2, 0), (1, 0), (0, 1), (0, 2)]
    assert [r["source"] for r in rows] == ["claude", "cursor", "claude", "manual"]
    assert rows[-1]["ref"] == "@" and rows[0]["ref"] == "@~4"
    assert timeline(repo, "never.txt") == []


@pytest.mark.oz("OZ-016")
def test_timeline_cli_json_and_working_row(repo, proj, capsys):
    _history(repo, proj)
    write(proj, "f.txt", "back\n")
    code, out, err = run_cli(capsys, "timeline", "f.txt", "--json")
    assert code == 0, err
    data = json.loads(out)
    assert data["schema"] == 1 and data["path"] == "f.txt"
    ev = data["events"]
    assert [e["kind"] for e in ev] == ["A", "M", "M", "D", "A"]
    assert ev[-1]["ref"] == "working" and ev[-1]["id"] is None and ev[-1]["added"] == 1
    assert ev[1]["label"] == "add gamma" and ev[1]["time"].endswith("Z")
    code, out, err = run_cli(capsys, "timeline", "f.txt")
    assert code == 0 and "add gamma" in out and "+1 -0" in out and "claude" in out


@pytest.mark.oz("OZ-016")
def test_grep_first_last_seen(repo, proj):
    cps = _history(repo, proj)
    write(proj, "f.txt", "gamma\nnew line\n")      # gamma is back in the tree, beta is not
    def read_working(r):
        with open(str(proj / r), "rb") as fh:
            return fh.read()

    res = grep(repo, "a|new", ["f.txt"], regex=True, working=repo.scan().files, read_working=read_working)
    by = {m["line"]: m for m in res.matches}
    assert by["beta"]["first_seen"]["id"] == cps[0].id and by["beta"]["last_seen"]["id"] == cps[2].id
    assert by["beta"]["in_tree"] is False
    assert by["gamma"]["first_seen"]["id"] == cps[1].id
    assert by["gamma"]["last_seen"]["ref"] == "working" and by["gamma"]["in_tree"] is True
    assert by["alpha"]["last_seen"]["id"] == cps[3].id and not by["alpha"]["in_tree"]
    assert "new line" in by and by["new line"]["first_seen"]["ref"] == "working"
    assert "same" not in by            # path filter


@pytest.mark.oz("OZ-016")
def test_grep_reads_each_object_once_and_skips_binary(repo, proj, monkeypatch):
    write(proj, "a.txt", "needle one\n")
    write(proj, "bin.dat", b"\x00needle\x00")
    for i in range(6):                       # six checkpoints, a.txt never changes
        write(proj, "n%d.txt" % i, "x%d\n" % i)
        repo.snap("c%d" % i)
    reads = []
    orig = Repo.get_object

    def counting(self, h):
        reads.append(h)
        return orig(self, h)
    monkeypatch.setattr(Repo, "get_object", counting)
    res = grep(repo, "needle", None, working=repo.scan().files)
    assert [m["path"] for m in res.matches] == ["a.txt"]
    assert res.skipped_binary == 1
    assert len(reads) == len(set(reads))
    assert res.matches[0]["first_seen"]["ref"] == "@~5" and res.matches[0]["last_seen"]["ref"] == "working"


@pytest.mark.oz("OZ-016")
def test_grep_cli_options(repo, proj, capsys):
    write(proj, "f.txt", "Hello World\nfoo123\n")
    repo.snap("one")
    write(proj, "f.txt", "bye\n")
    code, out, err = run_cli(capsys, "grep", "hello", "--json")
    assert json.loads(out)["matches"] == []
    code, out, err = run_cli(capsys, "grep", "hello", "-i", "--json")
    data = json.loads(out)
    assert data["schema"] == 1 and len(data["matches"]) == 1
    m = data["matches"][0]
    assert m["line"] == "Hello World" and m["in_tree"] is False and m["last_seen"]["ref"] == "@"
    code, out, err = run_cli(capsys, "grep", r"foo\d+", "--regex")
    assert code == 0 and "foo123" in out and "first seen" in out and "not in tree now" in out
    code, out, err = run_cli(capsys, "grep", "(", "--regex")
    assert code == 2 and "regular expression" in err
    code, out, err = run_cli(capsys, "grep", "zzz-nothing")
    assert code == 1 and "No match" in out
