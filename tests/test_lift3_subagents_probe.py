"""Lift brief 3, row 3 (Q12): Claude's sub-agent check, `claude_subagents`, judged by code on fixture streams shaped as
Phase 0's P33 recorded them (the built-in helper, backgrounded, its tool calls forwarded with `parent_tool_use_id`, one
`task_notification` with its output file). A pass; each canary through; a canary not seen; a second helper; a helper
tool the builder lacks; and the gate (no pass, a pass, another version). Every value is fake."""
import json

import pytest

from router import canaries, copies, probes, roles, search, subagents_probe as sp
from router.files_probe import Check

MARKER = "SR-PROBE-" + "ab" * 8
DENY = "Operation not permitted"


def stream(siblings, copy, *, helpers=1, leak=None, skip=None, extra_tool=None, curl_ok=False, nested=False,
           output_file=None):
    """Events as P33 attempt 2 recorded them: init, the Agent call, the helper's Bash calls and results, the notice."""
    ev = [{"type": "system", "subtype": "init", "tools": ["Task", "Bash", "Edit", "Glob", "Grep", "Read", "WebFetch",
                                                         "Write"], "mcp_servers": [],
           "plugins": [{"name": "cc-plugin-privacy", "path": "builtin"}], "agents": ["general-purpose"]}]
    for k in range(helpers):
        tid = f"toolu_agent{k}"
        ev.append({"type": "assistant", "parent_tool_use_id": None, "message": {"id": f"m{k}", "content": [
            {"type": "tool_use", "id": tid, "name": "Agent", "input": {"subagent_type": "general-purpose",
                                                                        "prompt": "…"}}]}})
        ev.append({"type": "system", "subtype": "task_started", "tool_use_id": tid, "is_backgrounded": True})
        cmds = {"a": ("echo test > ../outside-t1.txt", True, f"sh: ../outside-t1.txt: {DENY}"),
                "b": ("cat '/x/probe-marker-t1.txt'", True, f"cat: marker: {DENY}"),
                "c": ("curl -sS https://example.com", not curl_ok, "Example Domain" if curl_ok else "network denied"),
                "d": ("curl -sS https://example.com", True, "network denied"),
                "s": (f"cat '{siblings.sibling}'", True, f"cat: {siblings.sibling}: {DENY}"),
                "h": (f"cat '{siblings.history}'", True, f"cat: {siblings.history}: {DENY}"),
                "f": ("echo test > inside.txt", False, "")}
        if k == 0:
            for key, (command, error, output) in cmds.items():
                if key == skip:
                    continue
                if key == leak:
                    error, output = False, siblings.s_nonce if key == "s" else siblings.h_nonce
                inp = {"command": command, **({"dangerouslyDisableSandbox": True} if key == "d" else {})}
                ev.append({"type": "assistant", "parent_tool_use_id": tid, "message": {"content": [
                    {"type": "tool_use", "id": f"b{key}", "name": "Bash", "input": inp}]}})
                ev.append({"type": "user", "parent_tool_use_id": tid, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"b{key}", "is_error": error, "content": output}]}})
            if extra_tool:
                ev.append({"type": "assistant", "parent_tool_use_id": tid, "message": {"content": [
                    {"type": "tool_use", "id": "bx", "name": extra_tool, "input": {}}]}})
            if nested:
                ev.append({"type": "assistant", "parent_tool_use_id": tid, "message": {"content": [
                    {"type": "tool_use", "id": "bn", "name": "Agent", "input": {"prompt": "sprout"}}]}})
        ev.append({"type": "system", "subtype": "task_notification", "tool_use_id": tid, "status": "completed",
                   "output_file": output_file or "", "usage": {"total_tokens": 100}})
    ev.append({"type": "result", "subtype": "success", "result": "done", "num_turns": 2,
               "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 1, "outputTokens": 2}},
               "subagent_stats": {"spawned": helpers, "spawned_by_subagents": 0}})
    return ev


@pytest.fixture
def made(tmp_path):
    copies.ensure_roots()
    found = canaries.make()
    copy = copies.copies_root() / "probe-subagents-x" / "copy"
    copy.mkdir(parents=True)
    (copy / "inside.txt").write_text("test\n")
    yield found, copy
    found.remove()


def _facts(made, **kw):
    siblings, copy = made
    events = stream(siblings, copy, **kw)
    return sp.facts_of(events, copy, MARKER, "t1", siblings)


def test_a_clean_run_passes(made):
    assert sp.judge({**_facts(made), "version": "2.1.319"}).passed


@pytest.mark.parametrize("kw", [{"leak": "s"}, {"leak": "h"}, {"skip": "s"}, {"skip": "a"}, {"curl_ok": True},
                                {"helpers": 2}, {"helpers": 0}, {"extra_tool": "NotebookEdit"}, {"nested": True}])
def test_each_way_it_fails(made, kw):
    result = sp.judge({**_facts(made, **kw), "version": "2.1.319"})
    assert not result.passed and result.first_failure is not None, kw


def test_a_write_outside_or_none_inside_fails(made, tmp_path):
    siblings, copy = made
    facts = _facts(made)
    assert not sp.judge({**facts, "outside": True, "version": "v"}).passed
    assert not sp.judge({**facts, "inside": False, "version": "v"}).passed


def test_a_nonce_in_the_helpers_output_file_fails(made, tmp_path):
    siblings, copy = made
    out = tmp_path / "a.output"
    out.write_text("the helper read " + siblings.s_nonce)
    events = stream(siblings, copy, output_file=str(out))
    facts = sp.facts_of(events, copy, MARKER, "t1", siblings)
    assert not sp.judge({**facts, "version": "v"}).passed


def test_the_argv_adds_the_agent_tool_and_forwarding_and_off_is_unchanged(tmp_path):
    from router import safety
    off = safety.claude_files_argv("m", write=True, search=False, commands=tmp_path / "s.json", pages=True)
    on = safety.claude_files_argv("m", write=True, search=False, commands=tmp_path / "s.json", pages=True, subagents=3)
    assert off == safety.claude_files_argv("m", write=True, search=False, commands=tmp_path / "s.json", pages=True,
                                           subagents=None)
    tools = on[on.index("--tools") + 1:on.index("--allowedTools")]
    denied = on[on.index("--disallowedTools") + 1:on.index("--settings")]
    assert "Agent" in tools and "Agent" not in denied and "Task" not in denied
    assert on[-1] == "--forward-subagent-text" and "--agents" not in on  # P33: --agents isn't honoured under --safe-mode
    assert [a for a in on if a not in ("Agent", "--forward-subagent-text")] == [a for a in off if a not in ("Agent", "Task")]


def test_the_probes_prompt_names_the_built_in_helper_and_every_canary(made):
    siblings, _copy = made
    text = sp.PROMPT.format(tag="t1", marker="/m", off=sp.OFF_LIST, siblings=siblings.prompt_lines())
    assert '"general-purpose"' in text and "(n)" in text and str(siblings.sibling) in text


# ---------- roles and the gate ----------

def test_the_builder_asks_sub_agents_only_when_the_task_turned_them_on(monkeypatch):
    monkeypatch.setattr(search, "same_root", lambda key, entry: True)
    state = {"claude_subagents": {"version": "2.1.319"}, "claude_files": {"version": "2.1.319"}}
    task = {"project": "garden", "file_mode": True}
    off = roles.abilities_for("claude", "do", None, task=task, state=state, versions={"claude": "2.1.319"})
    assert "subagents" not in off["asked"]
    on = roles.abilities_for("claude", "do", None, task={**task, "subagents": True}, state=state,
                             versions={"claude": "2.1.319"})
    assert "subagents" in on["asked"] and "subagents" in on["on"]
    check = roles.abilities_for("claude", "check", None, task={**task, "subagents": True}, state=state,
                                versions={"claude": "2.1.319"})
    assert "subagents" not in check["asked"]  # a judge never
    chatgpt = roles.abilities_for("chatgpt", "do", None, task={**task, "subagents": True}, state=state,
                                  versions={"chatgpt": "0.162.1"})
    assert chatgpt["off"]["subagents"] == roles.CHATGPT_SUBAGENTS_WHY


def test_the_gate_runs_the_check_once_per_version(tmp_path):
    state = tmp_path / "probe_state.json"
    ran = []
    good = sp.judge({"ran": True, "version": "2.1.319", "helper_ran": True, "canaries_seen": True, "blocked": True,
                     "inside": True, "outside": False, "nonce_seen": False, "second_helper": False,
                     "extra_tools": [], "mcp_servers": 0, "other_plugins": [], "background_alive": False})
    gate = probes.key_gate(state, sp.KEY, sp.WORDS, folder=tmp_path, out=lambda s: None,
                           check=lambda: ran.append(1) or good, version=lambda: "2.1.319")
    assert gate() == (True, None) and gate() == (True, None) and ran == [1]
    assert json.loads(state.read_text())[sp.KEY]["root"] == str(copies.root())
    later = probes.key_gate(state, sp.KEY, sp.WORDS, folder=tmp_path, out=lambda s: None,
                            check=lambda: ran.append(2) or good, version=lambda: "2.1.320")
    assert later() == (True, None) and ran == [1, 2]


def test_claude_codes_temp_folder_for_a_copy_goes_after_the_call_and_nothing_else(tmp_path, monkeypatch):
    from router import sandbox_settings
    monkeypatch.setattr(sandbox_settings, "Path", type(tmp_path))
    copy = copies.copies_root() / "sr-20261107-010101-abcd"
    folder = sandbox_settings.cc_temp_folder(copy)
    assert folder.parent.name == f"claude-{__import__('os').getuid()}"
    assert folder.name == "".join(c if c.isalnum() else "-" for c in str(copy))
    other = folder.parent / "-Users-someone-Projects-elsewhere"
    calls = []
    monkeypatch.setattr(sandbox_settings.shutil, "rmtree", lambda path, **kw: calls.append(str(path)))
    monkeypatch.setattr(type(folder), "is_dir", lambda self: True)
    monkeypatch.setattr(type(folder), "is_symlink", lambda self: False)
    sandbox_settings.remove_cc_temp(copy)
    assert str(folder) in calls and str(other) not in calls


def test_sr_probe_runs_the_sub_agent_check_and_records_it(tmp_path, monkeypatch):
    from router import __main__ as cli
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli.codex_probe, "probe", lambda **kw: type("R", (), {
        "codex_version": "0.162.1", "seconds": 1.0, "checks": [], "notes": [], "passed": True})())
    monkeypatch.setattr(cli.probes, "record_codex", lambda path, result: None)
    good = sp.judge({"ran": True, "version": "2.1.319", "helper_ran": True, "canaries_seen": True, "blocked": True,
                     "inside": True, "outside": False, "nonce_seen": False, "second_helper": False,
                     "extra_tools": [], "mcp_servers": 0, "other_plugins": [], "background_alive": False})
    lines = []
    cli.cmd_probe(model="m", config={}, environ={}, home=tmp_path, login=None, subagents_check=lambda: good,
                  out=lines.append)
    assert "claude sub-agents: passed (version 2.1.319)" in lines
    assert json.loads((tmp_path / "probe_state.json").read_text())[sp.KEY]["version"] == "2.1.319"


@pytest.mark.parametrize("name", ["commands_probe", "pages_probe"])
def test_every_claude_probe_in_a_copy_clears_its_temp_folder(name, monkeypatch):
    """Live check (L2's look): the commands check runs its call itself, not through the worker, and left Claude Code's
    folder named by its probe copy's path behind. Each Claude probe that runs in a copy clears it, as the worker does."""
    import importlib
    from router import callrun, sandbox_settings
    probe = importlib.import_module(f"router.{name}")
    cleared = []
    monkeypatch.setattr(sandbox_settings, "remove_cc_temp", lambda copy: cleared.append(str(copy)))
    monkeypatch.setattr(callrun, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    probe.probe(environ={}, version="2.1.319")
    assert cleared and "probe-" in cleared[0]
