"""Cleanup 3, row 3 (L2-2, Q6, and Q-A): "No command can be run." leaves a builder's prompt only when that call has commands,
swapped at the send inside the very branch that adds the commands line (`filecalls.with_commands`); a miss is an error, never
silent (the owner's change 2); and each Claude and ChatGPT call's kept prompt is the prompt as sent, written over the very
file the first save wrote (the owner's change 1). Real git in temp folders; fake agents; every value fake."""
from pathlib import Path

import pytest

from router import __main__ as cli
from router import chatgpt_worker, checking, filecalls, log, rounds, safety
from tests.test_filemode_flow import (BUILD, FIXED_CALC, CopyWorker, conn, project, relay, route,  # noqa: F401 (fixtures)
                                      runner)
from tests.test_lift2_c1 import RESEARCH, CopyChatGPT
from tests.test_relay import Chat

SENTENCE = " No command can be run."
DOMAINS = ("registry.npmjs.org", "pypi.org", "files.pythonhosted.org")


@pytest.fixture
def commands_on(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "COMMANDS_READY", lambda: (True, None))


@pytest.fixture
def chatgpt_builds(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")


def _kept(conn, row, call):
    """The kept prompt `sr show` names for a call row, read whole."""
    calls = log.calls_for(conn, row["task_id"])
    order = [c["call_id"] for c in calls].index(call["call_id"]) + 1
    found = rounds.prompt_file(rounds.log_folder(conn), call, order)
    assert found is not None
    return (rounds.log_folder(conn) / found).read_text()


def _prompt_files(conn, row):
    return sorted(p.name for p in (rounds.log_folder(conn) / rounds.FOLDER / row["task_id"]).glob("*-prompt.md"))


# ---------- the paragraph's three forms ----------

def test_build_paragraph_drops_only_the_sentence_with_commands_in_each_form(monkeypatch, conn):
    task = {"task_id": "sr-x", "project": "garden"}
    monkeypatch.setattr(log, "project_of", lambda t: "garden")
    monkeypatch.setattr(filecalls, "_tests_words", lambda t: "The tests run after.")
    for piece, join in ((False, False), (True, False), (False, True)):
        monkeypatch.setattr(filecalls, "is_split_piece", lambda t, p=piece: p)
        monkeypatch.setattr(filecalls, "_split_task", lambda t, j=join: j)
        for spec in (False, True):
            off = filecalls.build_paragraph(task, has_spec=spec)
            on = filecalls.build_paragraph(task, has_spec=spec, commands=True)
            assert off.count(SENTENCE) == 1 and SENTENCE.strip() not in on
            assert on == off.replace(SENTENCE, "", 1)


# ---------- Claude ----------

def test_claude_with_commands_sends_no_sentence_and_the_commands_line(project, conn, runner, commands_on):
    worker = CopyWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    assert code == 0, out
    sent = worker.calls[0]["prompt"]
    task = log.get_task(conn, row["task_id"])
    assert SENTENCE.strip() not in sent and "Make the change by editing files there" in sent
    assert filecalls.build_paragraph(task, commands=True) in sent
    assert checking.COMMANDS_LINE.split(":")[0] in sent


def test_claude_without_commands_is_byte_for_byte_as_before(project, conn, runner, monkeypatch):
    monkeypatch.setattr(cli, "COMMANDS_READY", None)
    worker = CopyWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    sent = worker.calls[0]["prompt"]
    task = log.get_task(conn, row["task_id"])
    assert sent.endswith(filecalls.build_paragraph(task)) and sent.count(SENTENCE) == 1
    assert "You can run commands" not in sent
    do = log.calls_for(conn, row["task_id"])[0]
    assert _kept(conn, row, do) == safety.redact(sent, [])


# ---------- ChatGPT ----------

def test_chatgpts_copy_builder_sends_no_sentence_and_codexs_commands_line(project, conn, runner, chatgpt_builds,
                                                                          monkeypatch):
    fake = CopyChatGPT(*BUILD)
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), jev=RESEARCH)
    assert code == 0, out
    sent = fake.calls[0]["prompt"]
    assert SENTENCE.strip() not in sent and sent.endswith(checking.codex_commands_line(DOMAINS))
    assert "Make the change by editing files there" in sent


def test_chatgpts_file_view_builder_is_unchanged(project, conn, runner, monkeypatch):
    from router import fileview
    monkeypatch.setattr(cli, "PROBE_STATE", Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent / "p.json")
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: False)
    chat = Chat("Made add() return a + b.\n\n=== file: calc.py ===\n" + FIXED_CALC + "=== end file ===\n\n"
                "## Handoff\n### Produced\ncalc.py\n### Status\nok\n### Next\nship", "PASS")
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), chatgpt=chat, jev=RESEARCH)
    sent = chat.prompts[0]
    task = log.get_task(conn, row["task_id"])
    assert fileview.view_paragraph(log.project_of(task), filecalls._tests_words(task)) in sent
    assert "You can run commands" not in sent


# ---------- versus ----------

def _versus(conn, worker, chatgpt):
    from tests.test_versus_project import versus
    return versus(conn, worker=worker, chatgpt=chatgpt)


def test_a_versus_claude_candidate_with_and_without_commands(project, conn, runner, tmp_path, monkeypatch):
    from tests.test_versus_project import CHATGPT_BUILD, CLAUDE_BUILD, REVIEW_OF_A, REVIEW_OF_B
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    for on in (True, False):
        monkeypatch.setattr(cli, "COMMANDS_READY", (lambda: (True, None)) if on else None)
        worker = CopyWorker((CLAUDE_BUILD, {"calc.py": FIXED_CALC}), (REVIEW_OF_B, {}))
        code, out, row, _ = _versus(conn, worker, Chat(CHATGPT_BUILD, REVIEW_OF_A))
        assert code == 0, out
        sent = worker.calls[0]["prompt"]
        task = log.get_task(conn, row["task_id"])
        if on:
            assert SENTENCE.strip() not in sent and filecalls.build_paragraph(task, commands=True) in sent
            assert "You can run commands in your folder" in sent
        else:
            assert sent.count(SENTENCE) == 1 and "You can run commands" not in sent
        cli.cmd_pick([str(row["n"]), "none"], conn=conn, loaded=cli._presets_quietly(), out=lambda *_: None)


# ---------- the kept prompt is the prompt as sent (Q-A) ----------

def test_the_kept_prompt_is_the_sent_prompt_for_a_claude_builder_with_commands(project, conn, runner, commands_on):
    worker = CopyWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    do = log.calls_for(conn, row["task_id"])[0]
    kept = _kept(conn, row, do)
    assert kept == safety.redact(worker.calls[0]["prompt"], []) and "You can run commands in your folder" in kept


def test_the_kept_prompt_is_the_sent_prompt_for_chatgpts_copy_builder(project, conn, runner, chatgpt_builds, monkeypatch):
    fake = CopyChatGPT(*BUILD)
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), jev=RESEARCH)
    do = log.calls_for(conn, row["task_id"])[0]
    assert _kept(conn, row, do) == fake.calls[0]["prompt"]


def test_the_kept_prompt_is_the_sent_prompt_for_chatgpts_judge(project, conn, runner, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(filecalls, "READERS", lambda agent: agent == "chatgpt")
    seen = []

    def judge(prompt, *, copy, model, choice, **kw):
        seen.append(prompt)
        return chatgpt_worker.Answer("PASS", served={"asked": model, "model": None})
    monkeypatch.setattr(chatgpt_worker, "in_copy", judge)
    code, out, row = route(conn, worker=CopyWorker(BUILD))
    check = next(c for c in log.calls_for(conn, row["task_id"]) if c["kind"] == "check")
    assert seen and checking.JUDGE_SHELL_LINE in seen[0]
    assert _kept(conn, row, check) == seen[0]


def test_a_relay_stage_with_a_slot_letter_keeps_one_file_sr_show_finds(project, conn, runner, commands_on):
    from tests.test_context import ATTACKS, BUILT, REVISED, SECTION
    worker = CopyWorker((BUILT + SECTION, {"calc.py": FIXED_CALC}), (REVISED, {"test_calc.py": "import unittest\n"}))
    code, out, row, hook = relay(conn, "redteam", worker=worker, chatgpt=Chat(ATTACKS, "PASS"))
    assert code == 0, out
    calls = log.calls_for(conn, row["task_id"])
    files = _prompt_files(conn, row)
    assert len(files) == len(calls)  # one prompt file per call, never a second for the re-keep
    for call, sent in zip([c for c in calls if c["agent"] == "claude"], [c["prompt"] for c in worker.calls]):
        assert _kept(conn, row, call) == sent
    assert SENTENCE.strip() not in worker.calls[0]["prompt"]


# ---------- a project with a SPEC.md ----------

def _with_spec(project):
    from tests.test_copies import git
    (project / "SPEC.md").write_text("# Garden\n\nAdding numbers must work.\n")
    git(project, "add", "SPEC.md")
    git(project, "commit", "-q", "-m", "spec")


def test_with_a_spec_claudes_build_sends_the_spec_form_without_the_sentence(project, conn, runner, commands_on):
    _with_spec(project)
    worker = CopyWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    assert code == 0, out
    task = log.get_task(conn, row["task_id"])
    sent = worker.calls[0]["prompt"]
    assert filecalls.build_paragraph(task, has_spec=True, commands=True) in sent and SENTENCE.strip() not in sent
    assert _kept(conn, row, log.calls_for(conn, row["task_id"])[0]) == sent


def test_with_a_spec_chatgpts_copy_build_sends_the_spec_form_without_the_sentence(project, conn, runner, chatgpt_builds,
                                                                                  monkeypatch):
    _with_spec(project)
    fake = CopyChatGPT(*BUILD)
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), jev=RESEARCH)
    assert code == 0, out
    task = log.get_task(conn, row["task_id"])
    sent = fake.calls[0]["prompt"]
    assert filecalls.build_paragraph(task, has_spec=True, commands=True) in sent and SENTENCE.strip() not in sent
    assert _kept(conn, row, log.calls_for(conn, row["task_id"])[0]) == sent


# ---------- a miss is an error (the owner's change 2) ----------

def test_a_paragraph_altered_after_it_was_built_stops_the_call(project, conn, runner, commands_on, monkeypatch):
    real = filecalls.blocks

    def altered(*a, **k):
        return [p.replace("Make the change by editing", "Make a change by editing") for p in real(*a, **k)]
    monkeypatch.setattr(filecalls, "blocks", altered)
    worker = CopyWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    assert worker.calls == []  # never sent
    do = log.calls_for(conn, row["task_id"])[0]
    assert do["status"] == "failed" and "build paragraph" in do["text"]
    assert log.get_task(conn, row["task_id"])["status"] == "failed"
