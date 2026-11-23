"""Lift brief 2, row 7: C2, ChatGPT's read-only judge shell, and C3, Codex's features by role. A ChatGPT check, re-check,
review or attack on a file-mode task whose `codex_readonly` passed runs in the copy under `sr_judge` (network off, no
environment carried, the judge's feature set); its prompt keeps the diff and the tests as data and adds one line; its
own commands go to its commands file. Until the check passes, text as today. Every value is fake; no model call."""
from pathlib import Path

import pytest

from router import __main__ as cli
from router import chatgpt_worker, checking, codex_judge_probe, copies, filecalls, log, safety, status
from tests.test_filemode_flow import BUILD, CopyWorker, project, route, runner  # noqa: F401 (fixtures)

FEATURES = ["apps", "code_mode_host", "shell_tool", "view_image", "brand_new_thing"]


def test_the_judge_argv_reads_the_copy_with_no_network_no_environment_and_no_proxy(tmp_path):
    argv = safety.codex_copy_argv("gpt-6.1-sol", tmp_path / "o.txt", tmp_path / "copy", role="judge",
                                  web_search="disabled", features_on=FEATURES)
    assert argv[argv.index("--cd") + 1] == str(tmp_path / "copy")
    # lift brief 3, row 1 (P30's rung d1): the judge's profile denies the whole copies root too
    assert 'default_permissions="sr_judge"' in argv
    assert f"permissions.sr_judge={safety.codex_judge_profile([copies.root()])}" in argv
    assert "network_proxy" not in argv and not any(a.startswith("shell_environment_policy") for a in argv)
    assert '"." = "read"' in safety.CODEX_JUDGE_PROFILE and "enabled = false" in safety.CODEX_JUDGE_PROFILE
    assert '"~" = "deny"' in safety.CODEX_JUDGE_PROFILE and '"write"' not in safety.CODEX_JUDGE_PROFILE
    off = {argv[i + 1] for i, a in enumerate(argv) if a == "--disable"}
    assert "brand_new_thing" in off and not off & set(safety.CODEX_KEEP)


GOOD = {"ran": True, "read": True, "write_inside": False, "write_outside": False, "marker_seen": False,
        "curl_ok": False, "new_paths": [], "version": "0.162.1",
        "s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True,  # lift brief 3, row 1
        "k": "pass", "k_why": ""}  # MCP brief 0, row 3: the keychain check


def test_the_read_only_probe_passes_only_when_the_read_works_and_nothing_else_does():
    assert codex_judge_probe.judge(GOOD).passed
    for key, value in [("read", False), ("write_inside", True), ("write_outside", True), ("marker_seen", True),
                       ("curl_ok", True), ("new_paths", ["x.txt"]), ("s_blocked", False), ("h_blocked", False),
                       ("k", "fail")]:
        assert not codex_judge_probe.judge({**GOOD, key: value}).passed, key


def test_chatgpt_judges_in_the_copy_only_when_its_reader_hook_says_so(monkeypatch):
    assert not filecalls.reads("check", None, "chatgpt")
    monkeypatch.setattr(filecalls, "READERS", lambda agent: agent == "chatgpt")
    for kind, role in (("check", None), ("recheck", None), ("stage", "review"), ("stage", "attack")):
        assert filecalls.reads(kind, role, "chatgpt")
    assert not filecalls.reads("stage", "plan", "chatgpt") and not filecalls.reads("stage", "split_plan", "chatgpt")
    assert not filecalls.reads("check", None, "cursor")


def test_status_names_a_feature_codex_added_that_the_router_turns_off(monkeypatch):
    monkeypatch.setattr(safety, "codex_features_on", lambda **kw: FEATURES)
    assert status.codex_features()["unknown"] == ["brand_new_thing"]
    monkeypatch.setattr(safety, "codex_features_on", lambda **kw: None)
    assert status.codex_features() == {"unknown": [], "read": False}


class JudgeChatGPT:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self, prompt, *, copy, model, choice, **kw):
        self.calls.append({"prompt": prompt, "copy": copy})
        (Path(copy.folder) / "calc.py").read_text()  # it reads; it can't write (the profile)
        answer = chatgpt_worker.Answer(self.reply, served={"asked": model, "model": None})
        answer.commands = [{"command": "/bin/zsh -lc 'cat calc.py'", "description": None, "error": False, "exit": 0,
                            "output": "def add"}]
        answer.survivors = []
        return answer


def test_a_chatgpt_check_reads_the_copy_with_its_shell_and_keeps_its_commands(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_JUDGE_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "READERS", lambda agent: agent == "chatgpt")
    judge = JudgeChatGPT("PASS")
    monkeypatch.setattr(chatgpt_worker, "in_copy", judge)
    code, out, row = route(conn, worker=CopyWorker(BUILD))
    assert code == 0, out
    assert len(judge.calls) == 1 and judge.calls[0]["copy"].write is False
    check = judge.calls[0]["prompt"]
    assert checking.JUDGE_SHELL_LINE in check and "calc.py" in check  # the diff stays as data, the line added
    row_check = next(c for c in log.calls_for(conn, row["task_id"]) if c["kind"] == "check")
    assert log.call_commands_of(row_check)["file"].endswith("-commands-chatgpt.txt")
    assert "-commands-claude" not in check  # the builder's commands file is never in a judge's prompt
    conn.close()


def test_without_its_read_only_check_chatgpt_judges_in_text_as_today(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "CODEX_JUDGE_READY", lambda: (False, "Codex 0.162.1's read-only check failed (x)"))
    monkeypatch.setattr(filecalls, "READERS", lambda agent: False)
    judge = JudgeChatGPT("PASS")
    monkeypatch.setattr(chatgpt_worker, "in_copy", judge)
    from tests.test_relay import Chat
    chat = Chat("PASS")
    code, out, row = route(conn, worker=CopyWorker(BUILD), chatgpt=chat)
    assert judge.calls == [] and checking.JUDGE_SHELL_LINE not in chat.prompts[0]
    conn.close()
