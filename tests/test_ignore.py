import pytest

from undo_ai.ignore import Ignorer, parse_line


def ig(*lines, base=""):
    i = Ignorer()
    for l in lines:
        r = parse_line(l, base)
        if r:
            i.rules.append(r)
    return i


@pytest.mark.parametrize("pattern,path,is_dir,expected", [
    ("*.log", "a.log", False, True),
    ("*.log", "deep/x/a.log", False, True),
    ("*.log", "a.logx", False, False),
    ("/build", "build", True, True),
    ("/build", "src/build", True, False),
    ("build/", "build", False, False),
    ("build/", "src/build", True, True),
    ("docs/*.md", "docs/a.md", False, True),
    ("docs/*.md", "docs/x/a.md", False, False),
    ("docs/**/*.md", "docs/x/y/a.md", False, True),
    ("docs/**/*.md", "docs/a.md", False, True),
    ("**/tmp", "a/b/tmp", True, True),
    ("a/**", "a/b/c", False, True),
    ("file?.txt", "file1.txt", False, True),
    ("file?.txt", "file10.txt", False, False),
    ("[abc].txt", "b.txt", False, True),
    ("[!abc].txt", "b.txt", False, False),
    ("[!abc].txt", "d.txt", False, True),
    ("\\#hash", "#hash", False, True),
    ("# comment", "# comment", False, False),
    ("name with space", "name with space", False, True),
])
@pytest.mark.oz("OZ-002")
def test_patterns(pattern, path, is_dir, expected):
    assert ig(pattern).is_ignored(path, is_dir) is expected


@pytest.mark.oz("OZ-002")
def test_negation_last_wins():
    i = ig("*.log", "!keep.log")
    assert i.is_ignored("x.log", False)
    assert not i.is_ignored("keep.log", False)
    i = ig("!keep.log", "*.log")
    assert i.is_ignored("keep.log", False)


@pytest.mark.oz("OZ-002")
def test_nested_base():
    i = ig("*.tmp", base="sub")
    assert i.is_ignored("sub/a.tmp", False)
    assert not i.is_ignored("a.tmp", False)
    assert not i.is_ignored("other/a.tmp", False)


@pytest.mark.oz("OZ-002")
def test_store_always_ignored():
    i = ig("!.undo-ai")
    assert i.is_ignored(".undo-ai", True)
    assert i.is_ignored(".undo-ai/objects/x", False)


@pytest.mark.oz("OZ-002")
def test_defaults():
    i = Ignorer.default()
    assert i.is_ignored(".git", True)
    assert i.is_ignored("web/node_modules", True)
    assert i.is_ignored("~$Budget.xlsx", False)
    assert not i.is_ignored("src/app.py", False)


@pytest.mark.oz("OZ-002")
def test_bad_class_is_safe():
    assert parse_line("[") is not None   # treated literally, no crash
    assert ig("[").is_ignored("[", False)
