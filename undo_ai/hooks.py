"""Install / remove automatic checkpoint hooks for AI coding agents.

Claude Code  -> .claude/settings.json   (UserPromptSubmit + Stop)
Cursor       -> .cursor/hooks.json      (beforeSubmitPrompt + stop)
Gemini CLI   -> .gemini/settings.json   (BeforeAgent + AfterAgent)           # OZ-018
Codex CLI    -> .codex/hooks.json       (UserPromptSubmit + Stop)            # OZ-018

Installation merges into existing files, never removes other hooks, and is
idempotent: running it twice leaves exactly one undo-ai entry per event.
Commands use no quotes or shell syntax so they work in bash, sh, PowerShell
and cmd alike.
"""
from __future__ import annotations

import json
import os
from typing import Dict, List, Tuple

from .store import UndoAIError, _atomic_write

MARK = "undo-ai snap --hook"

CLAUDE_EVENTS = {
    "UserPromptSubmit": "undo-ai snap --hook claude -m before-prompt",
    "Stop": "undo-ai snap --hook claude -m after-agent-turn",
}
CURSOR_EVENTS = {
    "beforeSubmitPrompt": "undo-ai snap --hook cursor -m before-prompt",
    "stop": "undo-ai snap --hook cursor -m after-agent-turn",
}
# OZ-018: Gemini CLI and Codex CLI. Verified against the official docs (2026-12-17):
#   Gemini: geminicli.com/docs/hooks/reference/  -> settings.json {"hooks": {Event: [{"hooks": [{"type": "command", "command": ...}]}]}}
#   Codex:  learn.chatgpt.com/docs/hooks         -> hooks.json   {"hooks": {Event: [{"hooks": [{"type": "command", "command": ...}]}]}}
# Both parse stdout as JSON on exit 0; `snap --hook gemini|codex` prints {} and always exits 0.
GEMINI_EVENTS = {
    "BeforeAgent": "undo-ai snap --hook gemini -m before-prompt",
    "AfterAgent": "undo-ai snap --hook gemini -m after-agent-turn",
}
CODEX_EVENTS = {
    "UserPromptSubmit": "undo-ai snap --hook codex -m before-prompt",
    "Stop": "undo-ai snap --hook codex -m after-agent-turn",
}
NESTED = {"claude": CLAUDE_EVENTS, "gemini": GEMINI_EVENTS, "codex": CODEX_EVENTS}   # OZ-018
AGENTS = ("claude", "cursor", "gemini", "codex")


def _load(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        raise UndoAIError("%s is not valid JSON (%s); fix it first, undo-ai will not overwrite it" % (path, exc))
    if not isinstance(data, dict):
        raise UndoAIError("%s does not contain a JSON object" % path)
    return data


def _save(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    _atomic_write(path, text.encode("utf-8"))


def config_path(root: str, agent: str) -> str:
    if agent == "claude":
        return os.path.join(root, ".claude", "settings.json")
    if agent == "cursor":
        return os.path.join(root, ".cursor", "hooks.json")
    if agent == "gemini":      # OZ-018
        return os.path.join(root, ".gemini", "settings.json")
    if agent == "codex":       # OZ-018
        return os.path.join(root, ".codex", "hooks.json")
    raise UndoAIError("unknown agent '%s' (supported: %s)" % (agent, ", ".join(AGENTS)))


def _claude_has(groups: list) -> bool:
    for g in groups or []:
        for h in (g.get("hooks") or []) if isinstance(g, dict) else []:
            if isinstance(h, dict) and MARK in str(h.get("command", "")):
                return True
    return False


# OZ-007
def install(root: str, agent: str) -> Tuple[str, List[str]]:
    path = config_path(root, agent)
    data = _load(path)
    added: List[str] = []
    if agent in NESTED:
        hooks = data.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise UndoAIError("%s: 'hooks' is not an object" % path)
        for event, cmd in NESTED[agent].items():
            groups = hooks.setdefault(event, [])
            if not isinstance(groups, list):
                raise UndoAIError("%s: hooks.%s is not a list" % (path, event))
            if _claude_has(groups):
                continue
            hook = {"type": "command", "command": cmd}
            if agent == "claude":
                hook["timeout"] = 60
            groups.append({"hooks": [hook]})
            added.append(event)
    else:
        data.setdefault("version", 1)
        hooks = data.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise UndoAIError("%s: 'hooks' is not an object" % path)
        for event, cmd in CURSOR_EVENTS.items():
            lst = hooks.setdefault(event, [])
            if any(isinstance(h, dict) and MARK in str(h.get("command", "")) for h in lst):
                continue
            lst.append({"command": cmd})
            added.append(event)
    if added:
        _save(path, data)
    return path, added


# OZ-007
def uninstall(root: str, agent: str) -> Tuple[str, List[str]]:
    path = config_path(root, agent)
    if not os.path.exists(path):
        return path, []
    data = _load(path)
    removed: List[str] = []
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return path, []
    for event in list(hooks):
        val = hooks[event]
        if not isinstance(val, list):
            continue
        if agent in NESTED:
            new_groups = []
            for g in val:
                if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                    kept = [h for h in g["hooks"] if not (isinstance(h, dict) and MARK in str(h.get("command", "")))]
                    if len(kept) != len(g["hooks"]):
                        removed.append(event)
                    if kept:
                        g = dict(g, hooks=kept)
                        new_groups.append(g)
                else:
                    new_groups.append(g)
            val = new_groups
        else:
            kept = [h for h in val if not (isinstance(h, dict) and MARK in str(h.get("command", "")))]
            if len(kept) != len(val):
                removed.append(event)
            val = kept
        if val:
            hooks[event] = val
        else:
            del hooks[event]
    if removed:
        if not hooks:
            data.pop("hooks", None)
        _save(path, data)
    return path, removed


# OZ-007 OZ-010
def status(root: str) -> Dict[str, bool]:
    out = {}
    for agent in AGENTS:
        path = config_path(root, agent)
        try:
            data = _load(path)
        except UndoAIError:
            out[agent] = False
            continue
        text = json.dumps(data)
        out[agent] = MARK in text
    return out
