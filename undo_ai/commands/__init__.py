"""Command plugins (OZ-011): every module in this package may define ``register(subparsers)``
to add sub-commands. Modules are discovered with pkgutil; a module that fails to import or
register only produces a one-line warning on stderr."""
import importlib
import pkgutil
import sys


def _warn(name: str, exc: BaseException) -> None:
    try:
        sys.stderr.write("undo-ai: command plugin %s skipped: %s\n" % (name, str(exc).splitlines()[0] if str(exc) else type(exc).__name__))
    except Exception:
        pass


def load_all(subparsers) -> None:
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        try:
            mod = importlib.import_module("%s.%s" % (__name__, info.name))
            reg = getattr(mod, "register", None)
            if callable(reg):
                reg(subparsers)
        except BaseException as exc:      # noqa: BLE001
            if isinstance(exc, KeyboardInterrupt):
                raise
            _warn(info.name, exc)
