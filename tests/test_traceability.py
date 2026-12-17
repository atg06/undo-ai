"""Traceability gate: every OZ id in ofis/ozellikler.md has a test, every test carries an OZ marker."""
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "ofis", "ozellikler.md")


@pytest.fixture(scope="module")
def collected(tmp_path_factory):
    dump = str(tmp_path_factory.mktemp("oz") / "oz.tsv")
    env = dict(os.environ, UNDO_AI_OZ_DUMP=dump)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
         "--ignore", os.path.join(ROOT, "tests", "test_traceability.py"), os.path.join(ROOT, "tests")],
        cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = []
    with open(dump, encoding="utf-8") as fh:
        for line in fh:
            nodeid, _, ids = line.rstrip("\n").partition("\t")
            rows.append((nodeid, [i for i in ids.split(",") if i]))
    assert rows, "no tests collected"
    return rows


def spec_ids():
    with open(SPEC, encoding="utf-8") as fh:
        return sorted(set(re.findall(r"^#+\s*(OZ-\d{3})\b", fh.read(), re.M)))


def test_spec_has_features():
    assert spec_ids(), "ofis/ozellikler.md has no '## OZ-xxx' headings"


def test_every_feature_has_a_test(collected):
    covered = {i for _, ids in collected for i in ids}
    missing = [i for i in spec_ids() if i not in covered]
    assert not missing, "features without tests: %s" % ", ".join(missing)


def test_every_test_is_marked_with_a_known_feature(collected):
    known = set(spec_ids())
    unmarked = [n for n, ids in collected if not ids]
    unknown = sorted({i for _, ids in collected for i in ids if i not in known})
    assert not unmarked, "tests without @pytest.mark.oz: %s" % unmarked
    assert not unknown, "markers with ids not in ofis/ozellikler.md: %s" % unknown
