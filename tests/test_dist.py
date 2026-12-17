"""OZ-019: distribution. The single-file zipapp, the release workflow and the package layout."""
import json
import os
import re
import subprocess
import sys
import zipfile

import pytest

import undo_ai

pytestmark = pytest.mark.oz("OZ-019")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "build_zipapp.py")
RELEASE = os.path.join(ROOT, ".github", "workflows", "release.yml")


@pytest.fixture(scope="module")
def pyz(tmp_path_factory):
    """Build undo-ai.pyz into a temp folder (never into the project's dist/)."""
    out = tmp_path_factory.mktemp("dist") / "undo-ai.pyz"
    res = subprocess.run([sys.executable, SCRIPT, "-o", str(out)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert out.is_file()
    return str(out)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def test_zipapp_reports_version(pyz):
    res = subprocess.run([sys.executable, pyz, "--version"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "undo-ai %s" % undo_ai.__version__


def test_zipapp_init_and_status_json_in_temp_project(pyz, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("hello\n", encoding="utf-8")
    init = subprocess.run([sys.executable, pyz, "init"], cwd=str(proj), capture_output=True, text=True)
    assert init.returncode == 0, init.stderr
    (proj / "a.txt").write_text("changed\n", encoding="utf-8")
    st = subprocess.run([sys.executable, pyz, "status", "--json"], cwd=str(proj), capture_output=True, text=True)
    assert st.returncode == 0, st.stderr
    data = json.loads(st.stdout)
    assert data["schema"] == 1
    assert [c["path"] for c in data["changes"]] == ["a.txt"]


def test_zipapp_contains_only_the_package(pyz):
    with zipfile.ZipFile(pyz) as zf:
        names = zf.namelist()
        assert "__main__.py" in names
        assert "undo_ai/cli.py" in names
        assert "undo_ai/commands/mcp.py" in names
        assert "undo_ai/formats/tabular.py" in names
        for n in names:
            assert n == "__main__.py" or n.startswith("undo_ai/"), n
            assert "__pycache__" not in n and not n.endswith((".pyc", ".pyo")), n
        main_src = zf.read("__main__.py").decode("utf-8")
    assert "from undo_ai.cli import main" in main_src
    assert "sys.exit(main())" in main_src
    with open(pyz, "rb") as fh:
        assert fh.readline().rstrip(b"\r\n") == b"#!/usr/bin/env python3"


def test_release_workflow_triggers_and_permissions():
    assert os.path.isfile(RELEASE), "release.yml is missing"
    text = _read(RELEASE)
    assert re.search(r"tags:\s*\[\"v\*\"\]|tags:\s*\n\s*-\s*['\"]?v\*", text)
    assert "contents: write" in text
    assert "gh release create" in text
    assert "python scripts/build_zipapp.py" in text
    assert "python -m build" in text


def test_pypi_job_is_gated_and_uses_trusted_publishing():
    text = _read(RELEASE)
    start = text.index("\n  pypi:")
    block = text[start:]                      # the pypi job is the last job in the file
    gate = "if: ${{ vars.PUBLISH_TO_PYPI == 'true' }}"
    assert gate in block
    assert block.index(gate) < block.index("pypa/gh-action-pypi-publish")
    assert "id-token: write" in block
    assert "PYPI_API_TOKEN" not in text and "password:" not in text


def test_pyproject_packages_and_version():
    text = _read(os.path.join(ROOT, "pyproject.toml"))
    m = re.search(r"^packages\s*=\s*\[(.*?)\]", text, re.M)
    assert m, "no [tool.setuptools] packages list"
    pkgs = re.findall(r"\"([^\"]+)\"", m.group(1))
    assert {"undo_ai", "undo_ai.commands", "undo_ai.formats"} <= set(pkgs)
    assert re.search(r'^version = "%s"' % re.escape(undo_ai.__version__), text, re.M)
