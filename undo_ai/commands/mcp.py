"""``undo-ai mcp``: stdio MCP server plus install/remove/status for agent configs (OZ-013)."""
import argparse
import os

from .. import mcp as core
from ..store import Repo, UndoAIError


def _root(args) -> str:
    d = getattr(args, "mcp_dir", None) or os.getcwd()
    return os.path.abspath(d)


def _config_root(args) -> str:
    root = _root(args)
    try:
        return Repo.find(root).root
    except UndoAIError:
        return root


# OZ-013
def cmd_serve(args) -> int:
    d = getattr(args, "mcp_dir", None)
    if d and not os.path.isdir(d):
        raise UndoAIError("cannot use -C %s: not a folder" % d)
    return core.serve(_root(args))


# OZ-013
def cmd_install(args) -> int:
    path, changed = core.install(_config_root(args), args.agent)
    print("%s: %s  (%s)" % (args.agent, "added undo-ai MCP server" if changed else "already installed", path))
    if changed:
        print("Make sure 'undo-ai' is on your PATH for the agent (try: undo-ai --version).")
    return 0


# OZ-013
def cmd_remove(args) -> int:
    path, changed = core.remove(_config_root(args), args.agent)
    print("%s: %s  (%s)" % (args.agent, "removed undo-ai MCP server" if changed else "not installed", path))
    return 0


# OZ-013
def cmd_status(args) -> int:
    for agent, st in core.status(_config_root(args)).items():
        print("  %-7s %s" % (agent, st))
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("mcp", help="MCP server for agents (stdio) and 'mcp install <agent>'")
    p.add_argument("-C", dest="mcp_dir", metavar="DIR", help="project folder (default: current folder)")
    p.set_defaults(fn=cmd_serve)
    sub = p.add_subparsers(dest="mcp_action", metavar="<action>")
    for name, fn, helptext in (("install", cmd_install, "add undo-ai to an agent's MCP config"),
                               ("remove", cmd_remove, "remove undo-ai from an agent's MCP config")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("agent", choices=core.MCP_AGENTS)
        s.add_argument("-C", dest="mcp_dir", metavar="DIR", default=argparse.SUPPRESS, help="project folder")
        s.set_defaults(fn=fn)
    s = sub.add_parser("status", help="which agents have undo-ai MCP installed")
    s.add_argument("-C", dest="mcp_dir", metavar="DIR", default=argparse.SUPPRESS, help="project folder")
    s.set_defaults(fn=cmd_status)
