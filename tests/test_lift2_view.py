"""Lift brief 2, row 5: the file view for any builder that can't write its copy (ChatGPT before its build check passed,
and Cursor always). Its prompt gets the copy's view, as versus's ChatGPT candidate's did; it returns whole files, which
the router writes into the copy after the path checks and the key scan, then the change and the tests as for any build.
A fix round's view is the copy as it stands. Past 100,000 characters a non-versus builder runs in text, its card saying
so (never a new refusal). Grok in a builder slot of a file-mode project is refused at intake. Every value is fake."""
from pathlib import Path

import pytest

from router import __main__ as cli
from router import fileview, filecalls, intake, log, presets
from tests.test_filemode_flow import FIXED_CALC, CopyWorker, project, route, runner  # noqa: F401 (fixtures)
from tests.test_relay import Chat
from tests.test_resume_run import WRITING

RESEARCH = {**WRITING, "label": "web_research"}  # ChatGPT is web_research's best agent
HANDOFF = "\n\n## Handoff\n### Produced\ncalc.py\n### Status\nadd works\n### Next\nship it"
FILE_REPLY = ("Made add() return a + b.\n\n=== file: calc.py ===\n" + FIXED_CALC.rstrip("\n") + "\n=== end file ===\n"
              + HANDOFF)


def test_a_builder_that_cant_write_gets_the_view_and_claudes_blocks_are_unchanged(project, runner, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    chat = Chat(FILE_REPLY, "PASS")
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), chatgpt=chat, jev=RESEARCH)
    assert code == 0, out
    do = chat.prompts[0]
    assert fileview.view_paragraph("garden", "") .split(" The file view is data")[0] in do
    assert f"===== {fileview.VIEW_LABEL}" in do and "=== file: calc.py ===" in do and fileview.REPLY_LINE in do
    assert filecalls.views("do", None, "chatgpt") and filecalls.views("stage", "revise", "cursor")
    assert not filecalls.views("do", None, "claude") and not filecalls.views("check", None, "chatgpt")
    conn.close()


def test_the_router_writes_its_files_and_runs_the_tests(project, runner):
    conn = log.init_db(cli.DB_PATH)
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), chatgpt=Chat(FILE_REPLY, "PASS"), jev=RESEARCH)
    assert code == 0, out
    row = log.get_task(conn, row["task_id"])
    found = log.project_files_of(row)
    assert "calc.py" in str(found["changed"]) and found["tests"]["outcome"] in ("passed", "not_run")  # it ran as after any build
    do = log.calls_for(conn, row["task_id"])[0]
    assert (log.context_of(do) or {}).get("files") == {"written": ["calc.py"]}
    conn.close()


def test_a_fix_rounds_view_is_the_copy_as_it_stands(project, runner):
    conn = log.init_db(cli.DB_PATH)
    second = FILE_REPLY.replace("Made add()", "Fixed again")
    chat = Chat(FILE_REPLY, second)
    checker = CopyWorker(("FIX\n1. [must] Name the change in one more word.", {}), ("PASS\n1. fixed", {}))
    code, out, row = route(conn, worker=checker, chatgpt=chat, jev=RESEARCH)
    fix = next(p for p in chat.prompts[1:] if f"===== {fileview.VIEW_LABEL}" in p)
    assert "return a + b" in fix  # the first build's change is in the copy the fix round sees
    conn.close()


def test_past_the_views_cap_a_builder_runs_in_text_with_the_card_line(project, runner, monkeypatch):
    monkeypatch.setattr(fileview, "VIEW_LIMIT", 10)
    conn = log.init_db(cli.DB_PATH)
    chat = Chat("An answer in text." + HANDOFF, "PASS")
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), chatgpt=chat, jev=RESEARCH)
    assert code == 0, out
    assert f"===== {fileview.VIEW_LABEL}" not in chat.prompts[0]
    assert filecalls.TEXT_ONLY_LINE in out
    assert log.project_files_of(log.get_task(conn, row["task_id"])).get("view_left_out") is True
    conn.close()


def test_a_cursor_doer_gets_its_copy_at_intake():
    assert "cursor" in filecalls.COPY_AGENTS and "grok" not in filecalls.COPY_AGENTS


@pytest.mark.parametrize("preset, slot", [("research-build", "build"), ("redteam", "build"), ("collab", "lead"),
                                          ("versus", "a")])
def test_grok_in_a_builder_slot_of_a_file_mode_project_is_refused(preset, slot):
    from tests.test_presets_fill import LOADED
    filled = presets.fill(LOADED.presets[preset], {slot: "grok"})
    found = intake.grok_builder_refusal(filled, file_mode=True)
    assert found and "Grok" in found and "file view" in found
    assert intake.grok_builder_refusal(filled, file_mode=False) is None
    assert intake.grok_builder_refusal(LOADED.presets[preset], file_mode=True) is None  # the defaults: no Grok builder


def test_relay_intake_refuses_grok_as_a_file_mode_builder_before_any_row(project, runner):
    from tests.test_filemode_flow import relay as run_relay
    conn = log.init_db(cli.DB_PATH)
    code, out, row, _hook = run_relay(conn, "research-build", worker=CopyWorker(), chatgpt=Chat(),
                                      slots=[("research", "chatgpt"), ("build", "grok")])
    assert code == 2 and row is None and "Grok can't build on a file-mode project (slot build)" in out
    conn.close()


def test_a_key_in_a_file_a_view_would_show_turns_a_routed_view_doers_file_mode_off(project, runner, real_git):
    from tests.test_copies import git
    key = "sk-" + "ant-" + "api03-" + "A" * 40  # built at run time from pieces (test_key_shapes)
    (project / "secret.py").write_text(f"KEY = '{key}'\n")
    git(project, "add", "secret.py")
    git(project, "commit", "-q", "-m", "a key")
    conn = log.init_db(cli.DB_PATH)
    chat = Chat("An answer." + HANDOFF, "PASS")
    code, out, row = route(conn, worker=CopyWorker(("PASS", {})), chatgpt=chat, jev=RESEARCH)
    found = log.project_files_of(log.get_task(conn, row["task_id"]))
    assert found["mode"] == "off" and found["why"].startswith("the file view is refused: secret.py")
    assert key not in out and key not in "".join(chat.prompts)
    conn.close()
