"""Extra coverage for OZ-006 (HTML report) and OZ-008 (run / watch)."""
import os
import sys
import threading
import time

import pytest

from conftest import make_xlsx, read, run_cli, tree, write
from undo_ai.store import Repo


def _report_between(proj, capsys, *extra):
    out_file = proj.parent / "r.html"    # outside the project so later snaps do not pick it up
    code, out, err = run_cli(capsys, "report", *extra, "-o", str(out_file))
    assert code == 0, err
    return out_file.read_text(encoding="utf-8"), out


# ---------------------------------------------------------------- OZ-006

@pytest.mark.oz("OZ-006")
def test_report_between_two_refs_shows_badges(proj, capsys):
    write(proj, "keep.txt", "one\n")
    write(proj, "gone.txt", "bye\n")
    run_cli(capsys, "init")
    write(proj, "keep.txt", "one\ntwo\n")
    write(proj, "new.txt", "hello\n")
    os.remove(os.path.join(str(proj), "gone.txt"))
    run_cli(capsys, "snap")
    html, out = _report_between(proj, capsys, "@~1", "@")
    assert "<span class='badge A'>added</span><span class='path'>new.txt" in html
    assert "<span class='badge M'>modified</span><span class='path'>keep.txt" in html
    assert "<span class='badge D'>deleted</span><span class='path'>gone.txt" in html
    assert "<b>3</b><span>files changed" in html
    assert "(3 files)" in out


@pytest.mark.oz("OZ-006")
def test_report_shows_xlsx_cell_change(proj, capsys):
    write(proj, "book.xlsx", make_xlsx({"Sheet1": {"A1": "alpha", "B1": 5}}))
    run_cli(capsys, "init")
    write(proj, "book.xlsx", make_xlsx({"Sheet1": {"A1": "omega", "B1": 5}}))
    run_cli(capsys, "snap")
    html, _ = _report_between(proj, capsys, "@~1", "@")
    assert "book.xlsx" in html
    assert "Sheet1" in html and "A1" in html
    assert "alpha" in html and "omega" in html


@pytest.mark.oz("OZ-006")
def test_report_no_changes(proj, capsys):
    write(proj, "a.txt", "same\n")
    run_cli(capsys, "init")
    html, out = _report_between(proj, capsys)
    assert "No changes." in html
    assert "<details" not in html
    assert "(0 files)" in out


@pytest.mark.oz("OZ-006")
def test_report_many_files_collapsed(proj, capsys):
    run_cli(capsys, "init")
    for i in range(13):
        write(proj, "f%02d.txt" % i, "x%d\n" % i)
    html, _ = _report_between(proj, capsys)
    assert html.count("<details>") == 13 and "<details open>" not in html


@pytest.mark.oz("OZ-006")
def test_report_few_files_open(proj, capsys):
    run_cli(capsys, "init")
    for i in range(12):
        write(proj, "f%02d.txt" % i, "x%d\n" % i)
    html, _ = _report_between(proj, capsys)
    assert html.count("<details open>") == 12


@pytest.mark.oz("OZ-006")
def test_report_escapes_filenames(proj, capsys):
    run_cli(capsys, "init")
    write(proj, "a<b&c.txt", "x\n")
    write(proj, "d\u00fc\u015f\u011f\u4e2d.txt", "y\n")
    html, _ = _report_between(proj, capsys)
    assert "a&lt;b&amp;c.txt" in html and "a<b&c.txt" not in html
    assert "d\u00fc\u015f\u011f\u4e2d.txt" in html


@pytest.mark.oz("OZ-006")
def test_report_output_path_and_default_dir(proj, capsys):
    run_cli(capsys, "init")
    write(proj, "a.txt", "x\n")
    custom = proj / "sub" / "deep" / "my.html"
    code, out, _ = run_cli(capsys, "report", "-o", str(custom))
    assert code == 0 and custom.is_file() and str(custom) in out
    rdir = os.path.join(str(proj), ".undo-ai", "reports")
    assert not (os.path.isdir(rdir) and os.listdir(rdir))
    code, out, _ = run_cli(capsys, "report")
    assert code == 0
    files = os.listdir(rdir)
    assert len(files) == 1 and files[0].startswith("report-") and files[0].endswith(".html")


@pytest.mark.oz("OZ-006")
def test_report_undo_hint_only_without_second_ref(proj, capsys):
    write(proj, "a.txt", "1\n")
    run_cli(capsys, "init")
    write(proj, "a.txt", "2\n")
    html, _ = _report_between(proj, capsys)
    assert "To undo all of this: undo-ai undo" in html
    run_cli(capsys, "snap")
    html, _ = _report_between(proj, capsys, "@~1", "@")
    assert "To undo" not in html


# ---------------------------------------------------------------- OZ-008

@pytest.mark.oz("OZ-008")
def test_run_preserves_failing_exit_code(proj, capsys):
    run_cli(capsys, "init")
    code, out, _ = run_cli(capsys, "run", "--", sys.executable, "-c",
                           "open('f.txt','w').write('x'); import sys; sys.exit(7)")
    assert code == 7
    assert "changed 1 file" in out and "f.txt" in out


@pytest.mark.oz("OZ-008")
def test_run_summarizes_deletion_and_undo_restores(proj, capsys):
    write(proj, "victim.txt", "precious\n")
    run_cli(capsys, "init")
    before = tree(proj)
    code, out, _ = run_cli(capsys, "run", "--", sys.executable, "-c", "import os; os.remove('victim.txt')")
    assert code == 0
    assert "changed 1 file" in out and "victim.txt" in out and "D" in out
    assert not os.path.exists(os.path.join(str(proj), "victim.txt"))
    code, _, err = run_cli(capsys, "undo", "-y")
    assert code == 0, err
    assert read(proj, "victim.txt") == b"precious\n"
    assert tree(proj) == before


@pytest.mark.oz("OZ-008")
def test_run_command_not_found(proj, capsys):
    run_cli(capsys, "init")
    code, _, err = run_cli(capsys, "run", "--", "definitely-no-such-cmd-xyz")
    assert code == 2 and "command not found" in err


@pytest.mark.oz("OZ-008")
def test_run_without_command_is_usage_error(proj, capsys):
    run_cli(capsys, "init")
    for argv in (("run",), ("run", "--")):
        code, _, err = run_cli(capsys, *argv)
        assert code == 2 and "usage" in err.lower()


@pytest.mark.oz("OZ-008")
def test_watch_once_batches_changes_into_one_checkpoint(proj, capsys):
    run_cli(capsys, "init")
    repo = Repo(str(proj))
    n0 = len(repo.checkpoints())

    def agent():
        for i in range(4):
            time.sleep(0.1)
            write(proj, "burst%d.txt" % i, "data %d" % i)

    t = threading.Thread(target=agent)
    t.start()
    code, out, _ = run_cli(capsys, "watch", "--interval", "0.05", "--settle", "0.6", "--once")
    t.join()
    assert code == 0
    cps = Repo(str(proj)).checkpoints()
    assert len(cps) == n0 + 1
    assert cps[-1].stats.get("A") == 4
    assert out.count("checkpoint") >= 1 and "+4" in out


@pytest.mark.oz("OZ-008")
def test_watch_checkpoint_source_is_watch(proj, capsys):
    run_cli(capsys, "init")

    def agent():
        time.sleep(0.2)
        write(proj, "w.txt", "x")

    t = threading.Thread(target=agent)
    t.start()
    run_cli(capsys, "watch", "--interval", "0.05", "--settle", "0.3", "--once")
    t.join()
    last = Repo(str(proj)).checkpoints()[-1]
    assert last.source == "watch" and "w.txt" in last.snapshot.files
