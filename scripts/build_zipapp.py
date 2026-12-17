#!/usr/bin/env python3
"""Build a single-file ``undo-ai.pyz`` (stdlib ``zipapp``) that contains only the ``undo_ai`` package.

Usage: python3 scripts/build_zipapp.py [-o OUTPUT]   (default: dist/undo-ai.pyz)

The archive holds ``undo_ai/`` (no tests, ofis/ or __pycache__) plus a ``__main__.py``
that calls ``undo_ai.cli:main`` and passes its exit code to ``sys.exit``. The shebang is ``#!/usr/bin/env python3``.
"""
import argparse
import os
import shutil
import sys
import tempfile
import zipapp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(ROOT, "dist", "undo-ai.pyz")
INTERPRETER = "/usr/bin/env python3"
# zipapp's generated __main__ drops main()'s return code; write our own so exit codes survive.
MAIN_SOURCE = (
    "import sys\n"
    "from undo_ai.cli import main\n"
    "\n"
    "if __name__ == \"__main__\":\n"
    "    sys.exit(main())\n"
)


def _ignore(_dir, names):
    return [n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))]


def build(out_path: str, root: str = ROOT) -> str:
    """Write the zipapp to ``out_path`` and return its absolute path."""
    src = os.path.join(root, "undo_ai")
    if not os.path.isfile(os.path.join(src, "cli.py")):
        raise SystemExit("build_zipapp: %s does not look like the undo_ai package" % src)
    out_path = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="undo-ai-zipapp-") as stage:
        shutil.copytree(src, os.path.join(stage, "undo_ai"), ignore=_ignore)
        with open(os.path.join(stage, "__main__.py"), "w", encoding="utf-8") as fh:
            fh.write(MAIN_SOURCE)
        zipapp.create_archive(stage, target=out_path, interpreter=INTERPRETER, compressed=True)
    return out_path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build undo-ai.pyz")
    ap.add_argument("-o", "--output", default=DEFAULT_OUT, help="output file (default: dist/undo-ai.pyz)")
    args = ap.parse_args(argv)
    path = build(args.output)
    print("wrote %s (%d bytes)" % (path, os.path.getsize(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
