import builtins
import io
import itertools

import pytest

from conftest import make_xlsx, read, run_cli, write
from undo_ai.partial import compute, parse_selection, split_lines
from undo_ai.store import UndoAIError

BASE = "".join("line %d\n" % i for i in range(1, 31))


def edited(base):
    """three separated edits: change line 3, delete line 15, insert after line 27."""
    lines = base.split("\n")
    lines[2] = "line 3 CHANGED"
    del lines[14]
    lines.insert(27, "inserted")
    return "\n".join(lines)


@pytest.mark.oz("OZ-014")
def test_split_lines_roundtrip():
    for t in ["", "a", "a\n", "a\r\nb\r\n", "a\r\nb\n\nc", "\n\n", "x\ry\n"]:
        assert "".join(split_lines(t)) == t


@pytest.mark.oz("OZ-014")
@pytest.mark.parametrize("chosen", [c for r in range(0, 4) for c in itertools.combinations([1, 2, 3], r)])
def test_every_hunk_combination(chosen):
    cur = edited(BASE).encode()
    plan = compute("f.txt", cur, BASE.encode())
    assert len(plan.hunks) == 3
    got = plan.apply(chosen).decode()
    lines = edited(BASE).split("\n")
    out = list(lines)
    # revert in reverse order so indexes stay valid
    if 3 in chosen:
        del out[27]
    if 2 in chosen:
        out.insert(14, "line 15")
    if 1 in chosen:
        out[2] = "line 3"
    assert got == "\n".join(out)
    if len(chosen) == 3:
        assert got == BASE
    if not chosen:
        assert got == edited(BASE)


@pytest.mark.oz("OZ-014")
def test_crlf_and_no_trailing_newline_preserved():
    tgt = b"a\r\nb\r\nc\r\nd"                  # no final newline
    cur = b"a\r\nB\r\nc\r\nD\r\nextra\r\n"
    plan = compute("f.txt", cur, tgt)
    assert plan.apply([h.index for h in plan.hunks]) == tgt
    only_first = plan.apply([1])
    assert only_first == b"a\r\nb\r\nc\r\nD\r\nextra\r\n"
    # mixed endings stay byte-exact for untouched lines
    cur2 = b"1\r\n2\n3\r\n4\n"
    tgt2 = b"1\r\nTWO\n3\r\nFOUR\n"
    p2 = compute("f.txt", cur2, tgt2)
    assert p2.apply([2]) == b"1\r\n2\n3\r\nFOUR\n"
    assert p2.apply([]) == cur2


@pytest.mark.oz("OZ-014")
def test_bom_utf8_utf16_and_legacy_bytes_preserved():
    bom = b"\xef\xbb\xbf"
    cur = bom + "merhaba\nd\u00fcnya\n".encode()
    tgt = bom + "merhaba\nevren\n".encode()
    assert compute("f.txt", cur, tgt).apply([1]) == tgt
    u16c = "\ufeffa\nb\n".encode("utf-16")
    u16t = "\ufeffa\nB\n".encode("utf-16")
    assert compute("f.txt", u16c, u16t).apply([1]) == u16t
    legacy_cur = b"ba\xfe\xfe\nsat\xfdr 2\n"          # cp1254-ish bytes, not valid utf-8
    legacy_tgt = b"ba\xfe\xfe\nsat\xfdr 1\n"
    assert compute("f.txt", legacy_cur, legacy_tgt).apply([1]) == legacy_tgt
    with pytest.raises(UndoAIError):
        compute("f.txt", u16c, b"plain\n")


@pytest.mark.oz("OZ-014")
def test_binary_and_office_rejected():
    with pytest.raises(UndoAIError, match="binary"):
        compute("a.bin", b"\x00\x01\x02", b"\x00\x01\x03")
    with pytest.raises(UndoAIError, match="Office"):
        compute("a.xlsx", b"x", b"y")


@pytest.mark.oz("OZ-014")
def test_parse_selection():
    assert parse_selection("1,3", 3) == {1, 3}
    assert parse_selection("2-3", 3) == {2, 3}
    assert parse_selection("all", 4) == {1, 2, 3, 4}
    for bad in ["0", "4", "x", ""]:
        with pytest.raises(UndoAIError):
            parse_selection(bad, 3)


def _setup(repo, proj, data_old, data_new, name="f.txt"):
    write(proj, name, data_old)
    repo.snap("old")
    write(proj, name, data_new)


@pytest.mark.oz("OZ-014")
def test_cli_hunks_redo_and_json_free(repo, proj, capsys):
    _setup(repo, proj, BASE.encode(), edited(BASE).encode())
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt", "--hunks", "1,3", "-y")
    assert code == 0, err
    model = compute("f.txt", edited(BASE).encode(), BASE.encode()).apply([1, 3])
    assert read(proj, "f.txt") == model
    assert b"line 15\n" not in read(proj, "f.txt") and b"inserted" not in read(proj, "f.txt")
    code, out, err = run_cli(capsys, "redo")
    assert code == 0, err
    assert read(proj, "f.txt") == edited(BASE).encode()


@pytest.mark.oz("OZ-014")
def test_cli_alias_from_ref_and_crlf_roundtrip(repo, proj, capsys):
    old = b"a\r\nb\r\nc\r\nd"
    write(proj, "f.txt", old)
    repo.snap("one")
    write(proj, "f.txt", b"a\r\nB\r\nc\r\nD\r\n")
    repo.snap("two")
    write(proj, "f.txt", b"a\r\nB\r\nc\r\nD\r\nnew\r\n")
    code, out, err = run_cli(capsys, "uh", "f.txt", "--from", "@~1", "--hunks", "all", "-y")
    assert code == 0, err
    assert read(proj, "f.txt") == old


@pytest.mark.oz("OZ-014")
def test_cli_noninteractive_needs_hunks_and_lists(repo, proj, capsys):
    _setup(repo, proj, BASE.encode(), edited(BASE).encode())
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt")
    assert code == 2 and "--hunks" in err and "[1]" in out
    assert read(proj, "f.txt") == edited(BASE).encode()
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt", "--hunks", "9", "-y")
    assert code == 2 and "no such hunk" in err
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt", "--hunks", "1", "-n")
    assert code == 0 and read(proj, "f.txt") == edited(BASE).encode()


@pytest.mark.oz("OZ-014")
def test_cli_rejects_binary_and_office(repo, proj, capsys):
    _setup(repo, proj, b"\x00\x01\x02\x03", b"\x00\x01\x09\x03", "d.bin")
    code, out, err = run_cli(capsys, "undo-hunks", "d.bin", "--hunks", "1", "-y")
    assert code == 2 and "binary" in err
    write(proj, "b.xlsx", make_xlsx({"S": {"A1": 1}}))
    repo.snap("x")
    write(proj, "b.xlsx", make_xlsx({"S": {"A1": 2}}))
    code, out, err = run_cli(capsys, "undo-hunks", "b.xlsx", "--hunks", "1", "-y")
    assert code == 2 and "Office" in err


class _TTY(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.oz("OZ-014")
@pytest.mark.parametrize("answers,expect", [
    (["y", "n", "y"], [1, 3]),
    (["n", "a"], [2, 3]),
    (["y", "d"], [1]),
    (["n", "y", "q"], [2]),
])
def test_cli_interactive_prompts(repo, proj, capsys, monkeypatch, answers, expect):
    _setup(repo, proj, BASE.encode(), edited(BASE).encode())
    monkeypatch.setattr("sys.stdin", _TTY())
    it = iter(answers)
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(it))
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt")
    assert code == 0, err
    model = compute("f.txt", edited(BASE).encode(), BASE.encode()).apply(expect)
    assert read(proj, "f.txt") == model


@pytest.mark.oz("OZ-014")
def test_cli_ignored_file_refused_and_missing_in_target(repo, proj, capsys):
    write(proj, ".gitignore", "secret.txt\n")
    write(proj, "keep.txt", "x\n")
    repo.snap("a")
    write(proj, "secret.txt", "1\n")
    code, out, err = run_cli(capsys, "undo-hunks", "secret.txt", "--hunks", "all", "-y")
    assert code == 2
    write(proj, "newfile.txt", "1\n")
    code, out, err = run_cli(capsys, "undo-hunks", "newfile.txt", "--hunks", "all", "-y")
    assert code == 2 and "does not exist" in err


@pytest.mark.oz("OZ-014")
def test_undo_dash_p_delegates_to_hunks(repo, proj, capsys):
    _setup(repo, proj, BASE.encode(), edited(BASE).encode())
    code, out, err = run_cli(capsys, "undo", "-p", "f.txt", "--hunks", "1,3", "-y")
    assert code == 0, err
    assert read(proj, "f.txt") == compute("f.txt", edited(BASE).encode(), BASE.encode()).apply([1, 3])
    assert run_cli(capsys, "redo")[0] == 0
    assert read(proj, "f.txt") == edited(BASE).encode()


@pytest.mark.oz("OZ-014")
def test_undo_dash_p_argument_errors(repo, proj, capsys):
    _setup(repo, proj, BASE.encode(), edited(BASE).encode())
    assert run_cli(capsys, "undo", "-p", "--hunks", "1")[0] == 2
    assert run_cli(capsys, "undo", "--patch", "f.txt", "other.txt", "--hunks", "1")[0] == 2
    assert run_cli(capsys, "undo", "f.txt", "--hunks", "1")[0] == 2
    assert read(proj, "f.txt") == edited(BASE).encode()


BOM8 = b"\xef\xbb\xbf"


@pytest.mark.oz("OZ-014")
def test_bom_difference_is_hunk_zero_and_selecting_all_equals_target():
    cases = [
        (b"a\nb\n", BOM8 + b"a\nb\n"),                     # BOM only, added by the target
        (BOM8 + b"a\nb\n", b"a\nb\n"),                     # BOM only, removed by the target
        (b"a\nb\n", BOM8 + b"a\nB\n"),                     # BOM plus a text change
        (b"\xff\xfe" + "a\n".encode("utf-16-le"), b"\xfe\xff" + "a\n".encode("utf-16-be")),   # LE -> BE
    ]
    for cur, tgt in cases:
        plan = compute("f.txt", cur, tgt)
        assert plan.bom is not None and plan.bom.index == 0 and plan.bom.kind == "bom"
        assert plan.all_hunks[0] is plan.bom
        every = [h.index for h in plan.all_hunks]
        assert plan.apply(every) == tgt                  # all hunks -> byte-identical to the target
        assert plan.apply([]) == cur
    plan = compute("f.txt", b"a\nb\n", BOM8 + b"a\nB\n")
    assert plan.apply([0]) == BOM8 + b"a\nb\n"           # only the BOM comes back
    assert plan.apply([1]) == b"a\nB\n"                  # only the text comes back
    assert "BOM" in plan.bom.header and plan.bom.diff_lines()[1:] == ["-(no BOM)", "+UTF-8 BOM"]


@pytest.mark.oz("OZ-014")
def test_same_bom_has_no_hunk_zero_and_selection_rules():
    assert compute("f.txt", BOM8 + b"a\n", BOM8 + b"b\n").bom is None
    assert compute("f.txt", b"a\n", b"a\n").all_hunks == []
    assert parse_selection("all", 2, has_bom=True) == {0, 1, 2}
    assert parse_selection("0,2", 2, has_bom=True) == {0, 2}
    with pytest.raises(UndoAIError):
        parse_selection("0", 2)
    with pytest.raises(UndoAIError):
        compute("f.txt", b"a\n", BOM8 + b"a\n").apply([1])


@pytest.mark.oz("OZ-014")
def test_cli_bom_only_difference_is_listed_and_revertible(repo, proj, capsys):
    _setup(repo, proj, BOM8 + b"x\ny\n", b"x\ny\n")
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt", "--hunks", "0", "-n")
    assert code == 0, err
    assert "Nothing to undo" not in out and "hunk 0: BOM" in out
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt", "--hunks", "0", "-y")
    assert code == 0, err
    assert read(proj, "f.txt") == BOM8 + b"x\ny\n"
    code, out, err = run_cli(capsys, "redo")
    assert code == 0, err
    assert read(proj, "f.txt") == b"x\ny\n"
    code, out, err = run_cli(capsys, "undo-hunks", "f.txt", "--hunks", "all", "-y")
    assert code == 0, err
    assert read(proj, "f.txt") == BOM8 + b"x\ny\n"
