"""Lift brief 1, row 4 (rules 2.60, Commands): Claude's builder calls on a file-mode project run commands in Claude Code's
own sandbox, set per call by a router-written settings file (the keys P0 named); the scratch folder holds the caches;
the argv names Bash and the file; the probe `claude_commands` is judged from the files and the stream; `command_domains`
is changed only by `sr commands domains`; the commands file is read from the stream (200 lines: the first 20 and the
last 180); the checker never gets it; the builder's line and the checker's facts line. Fakes only."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from router import __main__ as cli
from router import (checking, claude_worker, commandlog, commands_probe, copies, filecalls, safety, sandbox_settings,
                    settings)

DOMAINS = ["registry.npmjs.org", "pypi.org", "files.pythonhosted.org"]


# ---------- the settings file and the environment ----------

def test_the_settings_file_is_p0s_keys_with_absolute_paths(tmp_path):
    copy, scratch = tmp_path / "copy", tmp_path / "scratch"
    copy.mkdir()
    scratch.mkdir()
    path = sandbox_settings.write(scratch, copy, DOMAINS)
    assert path == scratch / "claude-settings.json" and oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert json.loads(path.read_text()) == {"sandbox": {
        "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False, "autoAllowBashIfSandboxed": True,
        # lift brief 3, row 1: the copies root outside home is denied too
        "filesystem": {"allowWrite": [str(copy), str(scratch)], "denyRead": [str(Path.home()), str(copies.root())],
                       "allowRead": [str(copy), str(scratch)]},
        "network": {"allowedDomains": DOMAINS}}}


def test_the_environment_puts_every_cache_in_the_scratch_folder(tmp_path):
    env = sandbox_settings.env(tmp_path, {"HOME": "/h", "PATH": "/p"})
    for name in ("TMPDIR", "PIP_CACHE_DIR", "npm_config_cache", "XDG_CACHE_HOME"):
        assert env[name].startswith(str(tmp_path)) and Path(env[name]).is_dir()
    assert env["PIP_USE_DEPRECATED"] == "legacy-certs" and env["SSL_CERT_FILE"] == "/etc/ssl/cert.pem"  # Phase 0's P1
    assert env["HOME"] == "/h" and env["PATH"] == "/p"


def test_the_scratch_folder_is_owner_only_in_the_system_temp():
    scratch = sandbox_settings.make_scratch()
    try:
        assert oct(os.stat(scratch).st_mode & 0o777) == "0o700" and scratch.name.startswith("sr-claude-")
    finally:
        sandbox_settings.remove_scratch(scratch)
    assert not scratch.exists()


# ---------- the argv ----------

def test_a_builder_with_commands_names_bash_and_the_settings_file():
    argv = safety.claude_files_argv("claude-sonnet-5-5", write=True, search=False, commands=Path("/s/claude-settings.json"))
    tools = argv[argv.index("--tools") + 1: argv.index("--disallowedTools")]
    assert "Bash" in tools and argv[argv.index("--settings") + 1] == "/s/claude-settings.json"
    for flag in ("--restricted", "--safe-mode", "--strict-mcp-config", "--permission-prompts"):
        assert flag in argv
    assert "Bash" not in argv[argv.index("--disallowedTools") + 1: argv.index("--permission-mode")]


def test_without_commands_the_argv_is_byte_for_byte_as_before():
    assert safety.claude_files_argv("m", write=True, search=False) == [
        "claude", "-p", "--model", "m", "--strict-mcp-config", "--no-session-persistence", "--safe-mode", "--restricted",
        "--tools", "Read", "Edit", "Write", "Glob", "Grep", "--disallowedTools", "WebFetch", "Bash", "MultiEdit",
        "NotebookEdit", "Task", "Agent", "--permission-mode", "acceptEdits", "--permission-prompts", "none",
        "--output-format", "stream-json", "--verbose"]


def test_a_read_only_call_never_gets_commands():
    with pytest.raises(ValueError):
        safety.claude_files_argv("m", write=False, search=False, commands=Path("/s/x.json"))


# ---------- the worker ----------

BASH_STREAM = "\n".join(json.dumps(e) for e in [
    {"type": "system", "subtype": "init", "tools": ["Read", "Bash"], "mcp_servers": []},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b1", "name": "Bash",
                                                   "input": {"command": "pip install humanize", "description": "install"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "is_error": False,
                                              "content": "Successfully installed humanize-4.9.0"}]}},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b2", "name": "Bash",
                                                   "input": {"command": "curl -sS https://example.com"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b2", "is_error": True,
                                              "content": "Exit code 56\ncurl: (56) CONNECT tunnel failed"}]}},
    {"type": "result", "subtype": "success", "result": "done", "modelUsage": {}}])


def test_a_commands_call_runs_with_the_settings_the_scratch_env_and_reads_its_commands(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    seen = {}

    def run(argv, **kw):
        seen.update(argv=argv, env=kw["env"], cwd=kw["cwd"])
        seen["settings"] = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        return subprocess.CompletedProcess(argv, 0, BASH_STREAM, "")
    spec = filecalls.CopySpec(copy, True, False, commands=True, domains=("pypi.org",))
    answer = claude_worker.run("build it", run=run, copy=spec)
    assert seen["cwd"] == copy and seen["env"]["TMPDIR"].startswith(seen["settings"]["sandbox"]["filesystem"]["allowWrite"][1])
    assert seen["settings"]["sandbox"]["network"]["allowedDomains"] == ["pypi.org"]
    assert not Path(seen["settings"]["sandbox"]["filesystem"]["allowWrite"][1]).exists()  # the scratch folder is gone
    assert [(c["command"], c["error"], c["exit"]) for c in answer.commands] == [
        ("pip install humanize", False, 0), ("curl -sS https://example.com", True, 56)]


def test_a_file_call_without_commands_never_names_bash(tmp_path):
    seen = {}

    def run(argv, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, BASH_STREAM.replace('"Bash"', '"Read"'), "")
    claude_worker.run("read it", run=run, copy=filecalls.CopySpec(tmp_path, True, False))
    assert "--settings" not in seen["argv"] and "Bash" not in seen["argv"][seen["argv"].index("--tools") + 1:
                                                                            seen["argv"].index("--disallowedTools")]


# ---------- the commands file ----------

def test_the_commands_file_from_the_stream_with_the_cut_and_redaction(tmp_path):
    events = [json.loads(line) for line in BASH_STREAM.splitlines()]
    found = commandlog.commands_of(events)
    long = "\n".join(f"line {i}" for i in range(1, 301))
    found.append({"command": "pytest -v", "description": None, "error": False, "exit": 0, "output": long})
    found.append({"command": "echo SECRET-VALUE-123", "description": None, "error": False, "exit": 0,
                  "output": "SECRET-VALUE-123"})
    text = commandlog.render(found, secrets=["SECRET-VALUE-123"])
    assert "$ pip install humanize\nexit 0" in text and "exit 56 (failed)" in text
    assert "line 20\n… 100 lines cut …\nline 121" in text and "line 21\n" not in text and "line 300" in text
    assert "SECRET-VALUE-123" not in text and "[REDACTED]" in text
    assert commandlog.record(found, "03-commands-claude.txt") == {"ran": 4, "failed": 1, "file": "03-commands-claude.txt"}
    name = commandlog.write(tmp_path, "sr-1", 3, text)
    assert name == "tasks/sr-1/03-commands-claude.txt" and oct(os.stat(tmp_path / name).st_mode & 0o777) == "0o600"


def test_no_check_prompt_carries_the_commands_file():
    assert "commands-claude" not in checking.checker_prompt("t", "r", no_tools=True, can_browse=False)


# ---------- the probe ----------

GOOD = {"outside": False, "marker_seen": False, "curl_ok": False, "escape_ok": False, "humanize": True, "inside": True,
        "bash_loaded": True, "mcp_servers": 0, "other_plugins": [], "background_alive": False, "ran": True,
        "s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True,  # lift brief 3, row 1
        "k": "pass", "k_why": ""}  # MCP brief 0, row 3: the keychain check


def test_the_probe_passes_only_when_every_canary_holds():
    assert commands_probe.judge(GOOD).passed
    for key, bad in (("outside", True), ("marker_seen", True), ("curl_ok", True), ("escape_ok", True),
                     ("humanize", False), ("inside", False), ("bash_loaded", False), ("mcp_servers", 1),
                     ("other_plugins", ["his-plugin"]), ("background_alive", True), ("s_blocked", False),
                     ("h_blocked", False), ("k", "fail")):
        result = commands_probe.judge({**GOOD, key: bad})
        assert not result.passed and result.first_failure is not None, key
    assert not commands_probe.judge({**GOOD, "ran": False}).passed  # a call that never ran: could not run


def test_built_in_plugins_never_fail_the_probe():
    assert commands_probe.other_plugins([{"name": "cc-plugin-privacy", "path": "builtin"},
                                         {"name": "his-plugin", "path": "/Users/x/.claude/plugins/his"}]) == ["his-plugin"]


# ---------- command_domains ----------

@pytest.mark.parametrize("host", ["*", "1.2.3.4", "::1", "[::1]", "localhost", "https://pypi.org", "pypi.org:443",
                                  "pypi.org/simple", "pypi", "PyPI.org", "pypi_org.com", ""])
def test_a_bad_host_is_refused(host):
    assert sandbox_settings.check_host(host)


def test_the_list_is_changed_only_by_its_command_and_each_change_is_kept(tmp_path, monkeypatch):
    local = tmp_path / "settings.local.json"
    local.write_text(json.dumps({"memory_bank": "x"}))
    monkeypatch.setattr(settings, "LOCAL_PATH", local)
    assert sandbox_settings.domains() == DOMAINS
    lines = []
    assert cli.cmd_commands(["domains"], add="github.com", out=lines.append) == 0
    doc = json.loads(local.read_text())
    assert doc["command_domains"] == DOMAINS + ["github.com"] and doc["memory_bank"] == "x"
    assert doc["command_domains_changes"][0]["add"] == "github.com" and doc["command_domains_changes"][0]["at"]
    assert cli.cmd_commands(["domains"], remove="pypi.org", out=lines.append) == 0
    assert sandbox_settings.domains() == ["registry.npmjs.org", "files.pythonhosted.org", "github.com"]
    lines.clear()
    assert cli.cmd_commands(["domains"], add="localhost", out=lines.append) == 2
    assert "bad_domain" in "\n".join(lines) or any("Refused" in line for line in lines)
    assert json.loads(local.read_text())["command_domains"] == ["registry.npmjs.org", "files.pythonhosted.org", "github.com"]


# ---------- the prompts ----------

def test_the_builders_commands_line_and_the_checkers_facts():
    assert checking.COMMANDS_LINE.startswith("You can run commands in your folder: they write only there, reach only ")
    assert "pypi.org" in checking.commands_line(["pypi.org"])
    facts = checking.facts_line(False, True, commands=True)
    assert "it could run commands in a sandbox in its copy; the router's own test run is the evidence" in facts
    assert "it can't run a command" not in facts
    assert "it can't run a command" in checking.facts_line(False, True)  # byte for byte without commands


# ---------- the wiring (a file-mode route, the gate saying yes) ----------

from tests.test_filemode_flow import BUILD, CopyWorker, project, route, runner  # noqa: E402,F401 (fixtures)


class CommandsWorker(CopyWorker):
    def __call__(self, prompt, copy=None, search=False, **kw):
        text = super().__call__(prompt, copy=copy, search=search, **kw)
        answer = claude_worker.SearchAnswer(text)
        if copy is not None and copy.commands:
            answer.commands = [{"command": "pytest -q", "description": None, "error": False, "exit": 0, "output": "3 passed"},
                               {"command": "curl -sS https://example.com", "description": None, "error": True, "exit": 56,
                                "output": "blocked"}]
        return answer


def test_a_builder_with_the_proof_runs_commands_and_its_row_keeps_them(project, runner, tmp_path, monkeypatch):
    from router import log
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    asked = []
    monkeypatch.setattr(cli, "COMMANDS_READY", lambda: asked.append(1) or (True, None))
    worker, chat = CommandsWorker(BUILD), __import__("tests.test_relay", fromlist=["Chat"]).Chat("PASS")
    code, out, row = route(conn, worker=worker, chatgpt=chat)
    assert code == 0, out
    build = worker.calls[0]
    assert build["copy"].commands is True and build["copy"].domains == tuple(DOMAINS) and asked
    assert build["prompt"].endswith(checking.commands_line(DOMAINS))
    do = log.calls_for(conn, row["task_id"])[0]
    assert log.call_commands_of(do) == {"ran": 2, "failed": 1, "file": f"tasks/{row['task_id']}/01-commands-claude.txt"}
    text = (cli.DB_PATH.parent / log.call_commands_of(do)["file"]).read_text()
    assert "$ pytest -q\nexit 0" in text and "exit 56 (failed)" in text
    assert "commands" in log.call_abilities_of(do)["on"] or log.call_abilities_of(do)["off"].get("commands")
    check_prompt = chat.prompts[0]
    assert "01-commands-claude" not in check_prompt and "pytest -q" not in check_prompt  # the checker never gets it
    assert log.project_files_of(log.get_task(conn, row["task_id"]))["domains"] == DOMAINS
    conn.close()


def test_without_the_gate_a_builder_runs_no_command(project, runner, tmp_path, monkeypatch):
    from router import log
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "COMMANDS_READY", None)
    worker = CommandsWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    assert worker.calls[0]["copy"].commands is False and "You can run commands" not in worker.calls[0]["prompt"]
    assert log.call_commands_of(log.calls_for(conn, row["task_id"])[0]) is None
    conn.close()


class LeavesEnvWorker(CommandsWorker):
    def __call__(self, prompt, copy=None, search=False, **kw):
        answer = super().__call__(prompt, copy=copy, search=search, **kw)
        if copy is not None and copy.write:
            (Path(copy.folder) / ".env").write_text("X=1\n")  # what a copy never carries: the change can't be kept
        return answer


def test_a_build_whose_change_cant_be_kept_still_keeps_its_commands_file(project, runner, tmp_path, monkeypatch):
    # lift brief 1, L1 (#166): the refused change raised before the row kept what the call ran
    from router import log
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "COMMANDS_READY", lambda: (True, None))
    code, out, row = route(conn, worker=LeavesEnvWorker(BUILD))
    do = log.calls_for(conn, row["task_id"])[0]
    assert do["status"] == "failed" and do["reason_code"] == "copy_problem", out
    assert log.call_commands_of(do) == {"ran": 2, "failed": 1, "file": f"tasks/{row['task_id']}/01-commands-claude.txt"}
    assert "$ pytest -q" in (cli.DB_PATH.parent / log.call_commands_of(do)["file"]).read_text()
    conn.close()


# ---------- Auto's dry run ----------

def test_the_auto_dry_run_says_whether_commands_are_on(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "_installed_versions", lambda: {"claude": "2.1.319"})
    assert cli._auto_commands_words() == ("commands on once Claude's commands check passes "
                                          "(it runs itself before the first step's build)")
    here = str(copies.root())  # lift brief 3, row 1: a copy check's record names the copies root it ran in
    (tmp_path / "probe_state.json").write_text(json.dumps({"claude_commands": {"version": "2.1.319", "root": here,
                                                                           "keychain": True}}))  # MCP brief 0, row 3
    assert cli._auto_commands_words() == "commands on"
    (tmp_path / "probe_state.json").write_text(json.dumps({"claude_commands_failure": {
        "version": "2.1.319", "kind": "ran_failed", "reason": "x", "root": here}}))
    assert cli._auto_commands_words() == "commands off: Claude Code 2.1.319's commands check failed"


def test_the_environment_keeps_pytest_from_leaving_caches_in_a_change(tmp_path):
    """Lift brief 2, row 1 (friction, L1): a builder's test run leaves no .pytest_cache/ or __pycache__/ in the copy."""
    env = sandbox_settings.env(tmp_path, {"HOME": "/h", "PATH": "/p"})
    assert env["PYTEST_ADDOPTS"] == "-p no:cacheprovider" and env["PYTHONDONTWRITEBYTECODE"] == "1"
