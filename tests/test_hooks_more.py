import json

import pytest

from conftest import read, write
from undo_ai import hooks
from undo_ai.cli import main

pytestmark = pytest.mark.oz("OZ-018")

CASES = {
    "gemini": (".gemini/settings.json", ["BeforeAgent", "AfterAgent"]),
    "codex": (".codex/hooks.json", ["UserPromptSubmit", "Stop"]),
}


def run(capsys, *a):
    code = main(list(a))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_agents_listed():
    assert {"claude", "cursor", "gemini", "codex"} <= set(hooks.AGENTS)


@pytest.mark.parametrize("agent", ["gemini", "codex"])
def test_install_remove_idempotent_preserving(repo, proj, capsys, agent):
    rel, events = CASES[agent]
    existing = {"theme": "dark", "hooks": {events[0]: [{"hooks": [{"type": "command", "command": "other-tool"}]}],
                                           "Custom": [{"x": 1}]}}
    write(proj, rel, json.dumps(existing))
    for _ in range(2):
        assert run(capsys, "hooks", "install", agent)[0] == 0
    data = json.loads(read(proj, rel))
    assert data["theme"] == "dark" and data["hooks"]["Custom"] == [{"x": 1}]
    for ev in events:
        cmds = [h["command"] for g in data["hooks"][ev] for h in g["hooks"]]
        assert sum(("undo-ai snap --hook %s" % agent) in c for c in cmds) == 1
    assert "other-tool" in [h["command"] for g in data["hooks"][events[0]] for h in g["hooks"]]
    assert "undo-ai snap --hook %s -m before-prompt" % agent in json.dumps(data["hooks"][events[0]])
    assert "undo-ai snap --hook %s -m after-agent-turn" % agent in json.dumps(data["hooks"][events[1]])
    assert "generic" not in json.dumps(data)
    out = run(capsys, "hooks", "status")[1]
    assert [l.split() for l in out.splitlines() if l.split()[0] == agent] == [[agent, "on"]]
    run(capsys, "hooks", "remove", agent)
    data = json.loads(read(proj, rel))
    assert data["hooks"][events[0]] == [{"hooks": [{"type": "command", "command": "other-tool"}]}]
    assert events[1] not in data["hooks"] and data["hooks"]["Custom"] == [{"x": 1}]
    assert "nothing to do" in run(capsys, "hooks", "remove", agent)[1]


@pytest.mark.parametrize("agent", ["gemini", "codex"])
def test_fresh_install_and_broken_file(repo, proj, capsys, agent):
    rel, events = CASES[agent]
    run(capsys, "hooks", "install", agent)
    assert set(json.loads(read(proj, rel))["hooks"]) == set(events)
    run(capsys, "hooks", "remove", agent)
    assert "hooks" not in json.loads(read(proj, rel))
    write(proj, rel, "{oops")
    assert run(capsys, "hooks", "install", agent)[0] == 2
    assert read(proj, rel) == b"{oops"


def test_hook_command_is_silent_and_exit_zero(repo, proj, capsys, monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(proj)})))
    write(proj, "f.txt", "x")
    code, out, err = run(capsys, "snap", "--hook", "generic", "-m", "before-prompt")
    assert code == 0 and out == ""
    assert repo.latest().label == "before-prompt"


# Gemini (geminicli.com/docs/hooks/reference) and Codex (learn.chatgpt.com/docs/hooks) parse stdout as JSON on exit 0.
@pytest.mark.parametrize("agent", ["gemini", "codex"])
def test_gemini_codex_hook_source_and_json_stdout(repo, proj, capsys, monkeypatch, agent):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(proj), "hook_event_name": "Stop"})))
    write(proj, "g.txt", "x")
    code, out, err = run(capsys, "snap", "--hook", agent, "-m", "after-agent-turn")
    assert code == 0 and json.loads(out) == {}
    assert repo.latest().source == agent and repo.latest().label == "after-agent-turn"
