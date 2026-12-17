"""Format plugins (OZ-011): every module in this package is imported on first use and
calls ``explain.register_format(...)`` at import time. Broken modules are skipped."""
import importlib
import pkgutil
import sys


def _load() -> None:
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("__"):
            continue
        try:
            importlib.import_module("%s.%s" % (__name__, info.name))
        except Exception as exc:      # noqa: BLE001 - one bad plugin must not break explain
            try:
                sys.stderr.write("undo-ai: format plugin %s skipped: %s\n" % (info.name, exc))
            except Exception:
                pass


_load()
