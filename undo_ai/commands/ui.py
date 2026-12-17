"""OZ-012: ``undo-ai ui`` -- local web interface (plugin; cli.py is untouched)."""
from __future__ import annotations


def _cmd_ui(args) -> int:
    from .. import cli, ui
    repo = cli.repo_here(args)
    if not repo.exists():
        from ..store import UndoAIError
        raise UndoAIError("not an undo-ai project. Run 'undo-ai init' first.")
    return ui.serve(repo, port=args.port, open_browser=not args.no_open, out=cli.out)


def _port(s: str) -> int:
    import argparse
    try:
        n = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be a number")
    if not 0 <= n <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return n


# OZ-012
def register(subparsers) -> None:
    s = subparsers.add_parser("ui", help="open the local web interface (127.0.0.1 only)")
    s.add_argument("--port", type=_port, default=0, help="port to listen on (default: 0 = any free port)")
    s.add_argument("--no-open", action="store_true", help="do not open a browser; just print the URL")
    s.set_defaults(fn=_cmd_ui)
