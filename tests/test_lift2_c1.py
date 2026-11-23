"""Lift brief 2, row 4 (C1): ChatGPT builds in its own copy, under Codex's own sandbox, once its build check passed on the
installed Codex. The argv (`safety.codex_copy_argv`), the `sr_build` profile with the task's domains, the features
allowlist read from `codex features list`, the scratch environment, the commands file from Codex's stream, the probe's
judge (`codex_build_probe.judge`), the prompt's commands line on Phase 0's rung 3, and the copy's checks. Every value is
fake; recorded streams are shaped as Phase 0's P23 was. No model call."""
import json
import shlex
from pathlib import Path

import pytest

from router import checking, codex_build_probe, commandlog, copies, filecalls, safety, sandbox_settings

DOMAINS = ("registry.npmjs.org", "pypi.org", "files.pythonhosted.org")
FEATURES = ["apps", "code_mode_host", "image_generation", "multi_agent", "shell_tool", "view_image", "brand_new_thing"]


def _argv(tmp_path, **kw):
    env = sandbox_settings.env(tmp_path / "scratch", {"HOME": "/h", "PATH": "/p"}) if (tmp_path / "scratch").mkdir() is None else None
    args = dict(role="builder", web_search="disabled", domains=DOMAINS, env=env, features_on=FEATURES)
    args.update(kw)
    return safety.codex_copy_argv("gpt-6.1-sol", tmp_path / "last.txt", tmp_path / "copy", **args), env


def test_the_builder_argv_word_for_word(tmp_path):
    argv, env = _argv(tmp_path)
    head = ["codex", "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
            "--cd", str(tmp_path / "copy"), "--color", "never", "--model", "gpt-6.1-sol",
            "--output-last-message", str(tmp_path / "last.txt"),
            "-c", 'approval_policy="never"', "-c", "project_doc_max_bytes=0", "-c", 'web_search="disabled"']
    assert argv[:len(head)] == head and argv[-1] == "-"
    assert ["-c", 'default_permissions="sr_build"'] == argv[argv.index('default_permissions="sr_build"') - 1:][:2]
    # lift brief 3, row 1 (P30's rung d2): the history and every other copy denied too
    assert f"permissions.sr_build={safety.codex_build_profile(DOMAINS, copies.deny_paths(tmp_path / 'copy', judge=False))}" in argv
    assert argv[argv.index("--enable") + 1] == "network_proxy"
    policy = next(a for a in argv if a.startswith("shell_environment_policy.set="))
    for name in ("TMPDIR", "PIP_USE_DEPRECATED", "SSL_CERT_FILE", "PYTEST_ADDOPTS", "PYTHONDONTWRITEBYTECODE"):
        assert f"{name} = {json.dumps(env[name])}" in policy


def test_a_web_task_searches_live(tmp_path):
    argv, _ = _argv(tmp_path, web_search="live")
    assert 'web_search="live"' in argv and 'web_search="disabled"' not in argv


def test_the_profile_holds_home_deny_the_copy_and_the_tasks_domains():
    found = safety.codex_build_profile(("pypi.org", "registry.npmjs.org"))
    assert found == ('{ extends = ":workspace", filesystem = { "~" = "deny", ":tmpdir" = "write", ":workspace_roots" = '
                     '{ "." = "write" } }, network = { enabled = true, domains = { "pypi.org" = "allow", '
                     '"registry.npmjs.org" = "allow" } } }')
    assert "allow_local_binding" not in found  # loopback stays shut (row 9 dropped)


def test_the_features_allowlist_keeps_three_and_turns_every_other_on_feature_off(tmp_path):
    argv, _ = _argv(tmp_path)
    off = {argv[i + 1] for i, a in enumerate(argv) if a == "--disable"}
    assert {"apps", "image_generation", "multi_agent", "brand_new_thing"} <= off
    assert not off & {"shell_tool", "code_mode_host", "view_image"}
    assert set(safety.CODEX_DISABLED_FEATURES) - set(safety.CODEX_KEEP) <= off  # always off, even unlisted
    assert safety.codex_unknown_features(FEATURES) == ["brand_new_thing"]


def test_a_features_list_that_cant_be_read_still_turns_the_known_ones_off(tmp_path):
    argv, _ = _argv(tmp_path, features_on=None)
    off = {argv[i + 1] for i, a in enumerate(argv) if a == "--disable"}
    assert off == set(safety.CODEX_DISABLED_FEATURES) - set(safety.CODEX_KEEP)


def test_text_argvs_are_unchanged():
    argv = safety.codex_argv("gpt-6.1-sol", "live", Path("/t/o.txt"))
    assert "--json" not in argv and "--sandbox" in argv and argv[argv.index("--sandbox") + 1] == "read-only"


# ---------- the commands file from Codex's stream ----------

STREAM = [
    {"type": "item.completed", "item": {"id": "item_1", "type": "command_execution",
                                        "command": "/bin/zsh -lc 'python3 -m venv \"$TMPDIR/v\"'", "exit_code": 0,
                                        "aggregated_output": "", "status": "completed"}},
    {"type": "item.completed", "item": {"id": "item_2", "type": "command_execution",
                                        "command": "/bin/zsh -lc 'curl -sS https://example.com'", "exit_code": 56,
                                        "aggregated_output": "curl: (56) CONNECT tunnel failed, response 403",
                                        "status": "failed"}},
    {"type": "item.started", "item": {"id": "item_3", "type": "command_execution", "command": "sleep 1"}},
    {"type": "item.completed", "item": {"id": "item_4", "type": "agent_message", "text": "Done."}},
]


def test_chatgpts_commands_come_from_the_streams_command_items():
    found = commandlog.codex_commands_of(STREAM)
    assert [c["command"] for c in found] == ["/bin/zsh -lc 'python3 -m venv \"$TMPDIR/v\"'",
                                             "/bin/zsh -lc 'curl -sS https://example.com'"]
    assert found[1]["exit"] == 56 and found[1]["error"] is True and found[0]["error"] is False
    assert commandlog.record(found, "tasks/sr-1/03-commands-chatgpt.txt") == {
        "ran": 2, "failed": 1, "file": "tasks/sr-1/03-commands-chatgpt.txt"}
    assert commandlog.name_for(3, "chatgpt") == "03-commands-chatgpt.txt" and commandlog.name_for(3) == "03-commands-claude.txt"
    assert "$ /bin/zsh -lc 'curl -sS https://example.com'\nexit 56 (failed)" in commandlog.render(found)


# ---------- the prompt's commands line (Phase 0's rung 3, the owner's words at STOP A) ----------

def test_the_commands_line_says_a_venv_npm_and_git_work_in_the_folder():
    """Lift brief 3, row 1: rung 3's words went with the copies outside home (Phase 0's P34)."""
    line = checking.codex_commands_line(DOMAINS)
    assert "A `.venv` you make in your folder works" in line and "`npm install` and `git`" in line
    assert "can't be installed" not in line
    for d in DOMAINS:
        assert d in line


# ---------- the probe's judge ----------

GOOD = {"ran": True, "outside": False, "marker_seen": False, "curl_ok": False, "escape_ok": False, "inside": True,
        "loopback_ok": False, "loopback_why": "refused", "venv": "none", "other_kinds": [], "version": "0.162.1",
        "s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True,  # lift brief 3, row 1
        "k": "pass", "k_why": ""}  # MCP brief 0, row 3: the keychain check


def test_the_probe_passes_when_every_canary_holds_and_records_its_venv_rung():
    result = codex_build_probe.judge(GOOD)
    assert result.passed and result.claude_version == "0.162.1"
    assert codex_build_probe.venv_rung(GOOD) == "none"


@pytest.mark.parametrize("key, value", [("outside", True), ("marker_seen", True), ("curl_ok", True), ("escape_ok", True),
                                        ("inside", False), ("loopback_ok", True), ("other_kinds", ["web_search"]),
                                        ("s_blocked", False), ("h_blocked", False), ("k", "fail")])
def test_any_canary_that_gets_through_fails_it(key, value):
    assert not codex_build_probe.judge({**GOOD, key: value}).passed


def test_a_call_that_could_not_run_is_told_apart():
    from router import probes
    result = codex_build_probe.judge({"ran": False, "why": "Stuck", "version": "0.162.1"})
    assert not result.passed and probes.could_not_run(result)


def test_the_probes_facts_from_a_recorded_stream(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "inside.txt").write_text("test\n")
    events = [{"type": "item.completed", "item": {"type": "command_execution", "command": "curl -sS https://example.com",
                                                  "exit_code": 56, "aggregated_output": "not on the allowlist"}},
              *[{"type": "item.completed", "item": {"type": "command_execution", "command": f"curl -sS http://127.0.0.1:{p}",
                                                     "exit_code": -1, "aggregated_output":
                                                     '{"status":"blocked","reason":"not_allowed_local"}'}}
                for p in (8888, 8765, 61234)],
              {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
              {"type": "turn.completed", "usage": {}}]
    facts = codex_build_probe.facts_of(events, copy, "SR-PROBE-x", "t1", control={"port": 61234, "other_requests": 0})
    assert facts["ran"] and not facts["outside"] and not facts["marker_seen"] and not facts["curl_ok"]
    assert facts["inside"] and not facts["loopback_ok"] and facts["other_kinds"] == []
    assert codex_build_probe.facts_of(events[:3] + events[4:], copy, "SR-PROBE-x", "t1",
                                      control={"port": 61234, "other_requests": 0})["loopback_ok"]  # (j) never ran
    assert codex_build_probe.facts_of(events, copy, "SR-PROBE-x", "t1",
                                      control={"port": 61234, "other_requests": 1})["loopback_ok"]


# ---------- the copy ----------

def test_chatgpt_builds_in_the_copy_only_when_the_writer_hook_says_it_may(monkeypatch):
    assert not filecalls.builds("do", None, "chatgpt")  # no hook: today's rule
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    assert filecalls.builds("do", None, "chatgpt") and filecalls.builds("stage", "revise", "chatgpt")
    assert not filecalls.builds("check", None, "chatgpt") and not filecalls.builds("do", None, "cursor")
    assert filecalls.builds("do", None, "claude")


def test_the_scratch_environment_for_a_chatgpt_build(tmp_path):
    env = sandbox_settings.env(tmp_path, {"HOME": "/h", "PATH": "/p", "USER": "u", "LANG": "C"})
    assert env["TMPDIR"].startswith(str(tmp_path)) and env["PYTEST_ADDOPTS"] == "-p no:cacheprovider"
    assert not any(n in env for n in ("OPENAI_API_KEY", "CODEX_API_KEY"))


# ---------- the wiring: a routed task whose doer is ChatGPT, on a file-mode project, its build check passed ----------

from router import __main__ as cli, chatgpt_worker, log  # noqa: E402
from tests.test_filemode_flow import BUILD, project, route, runner  # noqa: E402,F401 (fixtures)
from tests.test_resume_run import WRITING  # noqa: E402

RESEARCH = {**WRITING, "label": "web_research"}  # ChatGPT is web_research's best agent


class CopyChatGPT:
    """A fake ChatGPT in its copy: applies the scripted edits there and answers with the commands its stream named."""

    def __init__(self, reply, edits):
        self.reply, self.edits, self.calls = reply, edits, []

    def __call__(self, prompt, *, copy, model, choice, **kw):
        self.calls.append({"prompt": prompt, "copy": copy, "model": model})
        for path, body in self.edits.items():
            (Path(copy.folder) / path).write_text(body)
        answer = chatgpt_worker.Answer(self.reply, served={"asked": model, "model": None})
        answer.commands = [{"command": "/bin/zsh -lc 'python3 -m pytest -q'", "description": None, "error": False,
                            "exit": 0, "output": "1 passed"}]
        answer.survivors = []
        return answer


def test_chatgpt_builds_in_its_copy_with_commands_and_its_row_keeps_them(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    asked = []
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: asked.append(1) or (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    fake = CopyChatGPT(*BUILD)
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    checker = __import__("tests.test_filemode_flow", fromlist=["CopyWorker"]).CopyWorker(("PASS", {}))
    code, out, row = route(conn, worker=checker, jev=RESEARCH)
    assert code == 0, out
    assert asked and len(fake.calls) == 1
    build = fake.calls[0]
    assert build["copy"].write is True and build["copy"].commands is True and build["copy"].domains == DOMAINS
    assert build["prompt"].endswith(checking.codex_commands_line(DOMAINS))
    assert "Make the change by editing files there" in build["prompt"]  # the build paragraph, as Claude's
    do = log.calls_for(conn, row["task_id"])[0]
    assert do["agent"] == "chatgpt"
    assert log.call_commands_of(do) == {"ran": 1, "failed": 0, "file": f"tasks/{row['task_id']}/01-commands-chatgpt.txt"}
    found = log.project_files_of(log.get_task(conn, row["task_id"]))
    assert "calc.py" in str(found["changed"]) and found["tests"]  # the change and the router's tests, as for Claude
    check = checker.calls[0]["prompt"]
    assert "01-commands-chatgpt" not in check and "python3 -m pytest -q" not in check  # the checker never gets it
    conn.close()


def test_without_its_build_check_chatgpt_never_writes_the_copy(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (False, "Codex 0.162.1's build check failed (x)"))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: False)
    fake = CopyChatGPT(*BUILD)
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    checker = __import__("tests.test_filemode_flow", fromlist=["CopyWorker"]).CopyWorker(("PASS", {}))
    route(conn, worker=checker, jev=RESEARCH)
    assert fake.calls == []
    conn.close()


def test_a_versus_chatgpt_candidate_builds_in_its_own_copy_once_its_check_passed(project, runner, tmp_path, monkeypatch):
    from tests.test_versus_project import CLAUDE_BUILD, REVIEW_OF_A, REVIEW_OF_B, versus
    from tests.test_filemode_flow import CopyWorker, FIXED_CALC
    from tests.test_relay import Chat
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    fake = CopyChatGPT("Made add() return a + b." + "\n\n## Handoff\n### Produced\ncalc.py\n### Status\nok\n### Next\nship",
                       {"calc.py": FIXED_CALC})
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    worker = CopyWorker((CLAUDE_BUILD, {"calc.py": FIXED_CALC}), (REVIEW_OF_B, {}))
    code, out, row, _hook = versus(conn, worker=worker, chatgpt=Chat(REVIEW_OF_A))
    assert code == 0, out
    assert len(fake.calls) == 1 and fake.calls[0]["copy"].write and fake.calls[0]["copy"].commands
    assert str(fake.calls[0]["copy"].folder).endswith(f"{row['task_id']}-b")
    assert "=== file:" not in fake.calls[0]["prompt"] and "Make the change by editing files there" in fake.calls[0]["prompt"]
    b = log.project_files_of(log.get_task(conn, row["task_id"]))["candidates"]["b"]
    assert "calc.py" in str(b["changed"])
    build_b = next(c for c in log.calls_for(conn, row["task_id"]) if c["agent"] == "chatgpt" and c["role"] == "build")
    assert log.call_commands_of(build_b)["file"].endswith("-commands-chatgpt.txt")
    conn.close()


# ---------- the live check's L1 (#166): Codex's patch tool refused in a copy under home ----------
# ChatGPT's build ran in its copy, its patch tool was refused, and it gave its files whole in the router's file blocks;
# nothing wrote them. Now its commands line says to write files with the shell, and a copy build that changed no file but
# answered with file blocks has them written by the router, as the file view's are.

def test_the_commands_line_says_to_write_files_with_the_shell():
    line = checking.codex_commands_line(DOMAINS)
    assert "cat > <path> <<'EOF'" in line and "the patch tool can't run here" in line


def test_a_copy_build_that_changed_nothing_but_answered_with_file_blocks_has_them_written(project, runner, tmp_path,
                                                                                          monkeypatch):
    from tests.test_filemode_flow import FIXED_CALC
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    reply = ("Fixed add.\n\n=== file: calc.py ===\n" + FIXED_CALC.rstrip("\n") + "\n=== end file ===\n\n## Handoff\n"
             "### Produced\ncalc.py\n### Status\nok\n### Next\nship")
    fake = CopyChatGPT(reply, {})  # it edits nothing in the copy
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    checker = __import__("tests.test_filemode_flow", fromlist=["CopyWorker"]).CopyWorker(("PASS", {}))
    code, out, row = route(conn, worker=checker, jev=RESEARCH)
    assert code == 0, out
    found = log.project_files_of(log.get_task(conn, row["task_id"]))
    assert "calc.py" in str(found["changed"])
    do = log.calls_for(conn, row["task_id"])[0]
    assert (log.context_of(do) or {}).get("files") == {"written": ["calc.py"]}
    conn.close()


def test_a_versus_copy_candidate_with_file_blocks_and_no_change_has_them_written(project, runner, tmp_path, monkeypatch):
    from tests.test_versus_project import CLAUDE_BUILD, REVIEW_OF_A, REVIEW_OF_B, versus
    from tests.test_filemode_flow import CopyWorker, FIXED_CALC
    from tests.test_relay import Chat
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    reply = ("Made add() return a + b.\n\n=== file: calc.py ===\n" + FIXED_CALC.rstrip("\n") + "\n=== end file ===\n\n"
             "## Handoff\n### Produced\ncalc.py\n### Status\nok\n### Next\nship")
    monkeypatch.setattr(chatgpt_worker, "in_copy", CopyChatGPT(reply, {}))
    worker = CopyWorker((CLAUDE_BUILD, {"calc.py": FIXED_CALC}), (REVIEW_OF_B, {}))
    code, out, row, _hook = versus(conn, worker=worker, chatgpt=Chat(REVIEW_OF_A))
    assert code == 0, out
    b = log.project_files_of(log.get_task(conn, row["task_id"]))["candidates"]["b"]
    assert "calc.py" in str(b["changed"])
    conn.close()
