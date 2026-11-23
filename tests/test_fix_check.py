"""MCP brief 3, row 7 (section 3.2, door 1): `sr auto <p> --fix-check --step <k> -- '<reason>'`. The tests first; the
step's own checker on a fix task of the run (mode `fix`, `main_agent` its doer, no call row of its own), never told the
reason nor who made the fix; PASS goes on in this process; FIX waits on the main agent, and the next fix_check is the
re-check; an attempt failed with none left stops the run `fix_failed`. Fakes only (a throwaway git project); no model."""
import json

import pytest

from router import __main__ as cli
from router import auto, copies, log, night, receipt, state, testrun
from tests.helpers import fake_label
from tests.test_auto_run import LOADED, STEP2, _approved, _route_plan
from tests.test_evening import NIGHT, _on, tests_pass  # noqa: F401 (the fixture)
from tests.test_filemode_flow import CODE, CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_loop import Clock, Webhook
from tests.test_night_tools import FAILING, FIXES, _hashes, _sha, tool
from tests.test_relay import CONFIG, ROSTER, Chat

REASON = "util.py: the helper the step needed was missing"


def _night(conn, **over):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags={**NIGHT, **over}, worker=FAILING(), chatgpt=FIXES())
    assert code == 4 and log.auto_of(run)["stop"]["code"] == "failed", out.message
    return log.get_task(conn, run["task_id"])


def door(conn, k, reason=REASON, *, chatgpt=None, worker=None, name="garden"):
    clock, hook = Clock(), Webhook()
    out = receipt.Receipt()
    code = cli.cmd_auto([name], conn=conn, config=CONFIG, roster=ROSTER, loaded=LOADED, environ={}, settings_paths=[],
                        label=fake_label(CODE), post=hook.post, worker=worker or CopyWorker(STEP2),
                        chatgpt=chatgpt or Chat("PASS"), codex_login=lambda: True, fetch=hook.fetch, close=hook.close,
                        sleep=clock.sleep, clock=clock, files_ready=lambda: (True, None), out=out,
                        night_tool="fix_check", step=k, text=reason, source="mcp")
    return code, out


def _write(conn, path="util.py", text="def helper():\n    return 1\n", expect="none"):
    code, out = tool(conn, "fix_write", step=1, path=path, expect=expect, text=text)
    assert code == 0, out.message
    return out.extra["night"]


def test_the_failed_try_is_still_in_the_copy_when_the_run_stops(project, conn, runner, tests_pass):
    """Decision 12's guess, as a test: `_auto_outcome` restores the step's snapshot only after the first attempt."""
    run = _night(conn)
    assert (copies.folder_of(run["task_id"]) / "cli.py").read_text() == "broken4\n"


def test_a_tier_1_fix_that_passes_goes_on_to_the_next_step(project, conn, runner, tests_pass):
    run = _night(conn)
    used_before = auto.used_calls(conn, run["task_id"])
    _write(conn)
    code, out = door(conn, 1, chatgpt=Chat("PASS", "PASS"))
    assert code == 0, out.message
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    fix = record["night"]["fixes"][0]
    assert (fix["state"], fix["tier"], fix["verdict"], fix["calls"]) == ("passed", 1, "PASS", 1)
    assert record["night"]["used"] == 1 and night.left(record["night"]) == 1  # the allowance down 1
    assert record["steps"][0]["state"] == "done" and record["steps"][0]["task_id"] == fix["task"]
    assert record["steps"][1]["state"] == "done"  # the run went on to step 2 in this process
    fix_row = log.get_task(conn, fix["task"])
    assert (fix_row["mode"], fix_row["agent"], fix_row["status"], fix_row["check_state"]) == ("fix", "main_agent", "done", "passed")
    assert all(c["agent"] != "main_agent" for c in log.calls_for(conn, fix["task"]))  # no call row of its own
    # the budget counts the steps' calls, never the fix check's
    step2 = [r for r in log.pieces_of(conn, run["task_id"]) if r["mode"] != "fix"][-1]
    assert auto.used_calls(conn, run["task_id"]) == used_before + len(log.calls_for(conn, step2["task_id"]))
    assert "- [x] **Step 1.**" in (copies.folder_of(run["task_id"]) / "docs" / "PLAN.md").read_text()
    assert out.extra["night"]["went_on"] is True


def test_the_checkers_prompt_holds_no_word_of_the_reason_and_no_main_agent(project, conn, runner, tests_pass):
    run = _night(conn)
    _write(conn)
    seen = Chat("FIX\n1. [must] util.py has no test.")
    door(conn, 1, chatgpt=seen)
    prompt = seen.prompts[0] if hasattr(seen, "prompts") else seen.calls[0]["prompt"]
    assert "the helper the step needed was missing" not in prompt and "main agent" not in prompt.lower()
    assert "main_agent" not in prompt
    assert "util.py" in prompt  # the change it judges is there


def test_fix_then_fixed_takes_two_calls(project, conn, runner, tests_pass):
    run = _night(conn)
    _write(conn)
    code, out = door(conn, 1, chatgpt=Chat("FIX\n1. [must] util.py has no docstring."))
    assert code == 4 and out.extra["night"]["verdict"] == "FIX" and out.extra["night"]["musts"]
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    fix_row = log.get_task(conn, record["night"]["fixes"][0]["task"])
    assert state.of(fix_row, log.calls_for(conn, fix_row["task_id"])).waiting_on == "fix"
    assert auto.run_state(log.get_task(conn, run["task_id"]), record) == "stopped"
    _write(conn, text='def helper():\n    """One."""\n    return 1\n', expect=_sha("def helper():\n    return 1\n"))
    code, out = door(conn, 1, chatgpt=Chat("PASS\n1. fixed", "PASS"))
    assert code == 0, out.message
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    fix = record["night"]["fixes"][0]
    assert (fix["state"], fix["calls"], record["night"]["used"]) == ("passed", 2, 2)
    assert log.get_task(conn, fix["task"])["check_state"] == "fixed"


def test_not_fixed_with_attempts_2_allows_a_second_attempt(project, conn, runner, tests_pass):
    run = _night(conn, attempts=2, allowance=4)
    _write(conn)
    door(conn, 1, chatgpt=Chat("FIX\n1. [must] wrong."))
    _write(conn, text="def helper():\n    return 2\n", expect=_sha("def helper():\n    return 1\n"))
    code, out = door(conn, 1, chatgpt=Chat("FIX\n1. not fixed: still wrong"))
    assert code == 4 and out.extra["night"]["attempts_left"] == 1
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert [f["state"] for f in record["night"]["fixes"]] == ["failed"] and record["stop"]["code"] == "failed"
    _write(conn, text="def helper():\n    return 3\n", expect=_sha("def helper():\n    return 2\n"))  # attempt 2 opens
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert [(f["attempt"], f["state"]) for f in record["night"]["fixes"]] == [(1, "failed"), (2, "open")]


def test_not_fixed_with_attempts_1_stops_the_run_fix_failed(project, conn, runner, tests_pass):
    run = _night(conn, attempts=1, allowance=4)
    _write(conn)
    door(conn, 1, chatgpt=Chat("FIX\n1. [must] wrong."))
    _write(conn, text="def helper():\n    return 2\n", expect=_sha("def helper():\n    return 1\n"))
    code, out = door(conn, 1, chatgpt=Chat("FIX\n1. not fixed: still wrong"))
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["stop"]["code"] == "fix_failed" and "on every attempt" in record["stop"]["why"]
    code, out = door(conn, 1)
    assert out.code == "no_door"  # fix_failed opens no door


def test_failing_tests_send_no_check_count_no_call_and_use_no_attempt(project, conn, runner, tests_pass):
    run = _night(conn)
    _write(conn)
    runner.results.append(testrun.Result(1, "failed", "FAILED (failures=1)", "AssertionError: 145 != 144\nFAILED"))
    seen = Chat("PASS")
    code, out = door(conn, 1, chatgpt=seen)
    assert code == 5 and out.extra["night"]["checked"] is False
    assert "145 != 144" in out.extra["night"]["tests"]["tail"]
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["night"]["used"] == 0 and record["night"]["fixes"][0]["state"] == "open" and not record["night"]["fixes"][0]["task"]
    assert not [r for r in log.pieces_of(conn, run["task_id"]) if r["mode"] == "fix"]


def test_the_allowance_at_1_refuses_the_recheck(project, conn, runner, tests_pass):
    run = _night(conn, allowance=1)
    _write(conn)
    door(conn, 1, chatgpt=Chat("FIX\n1. [must] wrong."))
    code, out = tool(conn, "fix_write", step=1, path="util.py", expect=_sha("def helper():\n    return 1\n"), text="x = 1\n")
    assert out.code == "allowance_spent"  # the one call was the check: no more fixes tonight
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "allowance_spent")
    assert auto.run_state(log.get_task(conn, run["task_id"]), log.auto_of(log.get_task(conn, run["task_id"]))) == "stopped"


def test_no_change_is_refused(project, conn, runner, tests_pass):
    run = _night(conn)
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "no_change")


@pytest.mark.parametrize("stop", [{"code": "budget", "why": "at the budget"}, {"code": "blocked", "why": "blocked"},
                                  {"code": "need", "why": "Before step 2: set KEY"},
                                  {"code": "stop_here", "why": "stop here before step 2"},
                                  {"code": "spec_changed", "why": "SPEC.md changed since the run started"}])
def test_the_door_is_refused_after_a_stop_no_door_opens(project, conn, runner, tests_pass, stop):
    run = _night(conn)
    _write(conn)
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    record["stop"] = {**stop, "step": 1}
    log.set_auto(conn, run["task_id"], record)
    before = _hashes(conn, run)
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "no_door") and _hashes(conn, run) == before


def test_a_tier_above_the_nights_is_refused(project, conn, runner, tests_pass):
    run = _night(conn, tiers=2)
    _write(conn, path="tests/test_util.py", text="import unittest\n")  # a test file added: tier 3
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "tier_too_high") and "tier 3" in out.message


def test_a_tier_4_finding_closes_the_night_and_a_later_door_refuses(project, conn, runner, tests_pass):
    run = _night(conn)
    code, out = tool(conn, "fix_write", step=1, path="SPEC.md", expect="none", text="# x\n")
    assert out.code == "tier_4"
    code, out = door(conn, 1)
    assert out.code == "night_closed"


def test_every_reader_takes_a_fix_task_with_main_agent_and_no_call_of_its_own(project, conn, runner, tests_pass):
    """Row 7's guess, held: show, log and the run's own view read a fix task (its doer `main_agent`, no call row of
    its own) and its run, in prose and JSON."""
    from router import jsonview
    run = _night(conn)
    _write(conn)
    door(conn, 1, chatgpt=Chat("FIX\n1. [must] wrong."))
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    fix_row = log.get_task(conn, record["night"]["fixes"][0]["task"])
    for row in (fix_row, log.get_task(conn, run["task_id"])):
        assert jsonview.task_view(conn, row, loaded=LOADED)["task_id"] == row["task_id"]
        assert jsonview.show_view(conn, row, loaded=LOADED, roster=ROSTER)["task_id"] == row["task_id"]
        for as_json in (True, False):
            out = receipt.Receipt()
            assert cli.cmd_show(conn=conn, words=[row["task_id"]], roster=ROSTER, presets=LOADED, as_json=as_json,
                                out=out) == 0, out.message
    out = receipt.Receipt()
    assert cli.cmd_log(conn=conn, as_json=True, project="garden", out=out) == 0
    assert jsonview.task_view(conn, fix_row, loaded=LOADED)["waiting_on"] == "fix"


def _sent(out, code, monkeypatch):
    """The JSON envelope `sr auto --fix-check --json` prints for this run (the MCP server reads only that)."""
    monkeypatch.setattr(cli, "_read_log", lambda: None)
    return cli._envelope(out, code)


def test_a_fix_verdict_carries_its_night_facts_in_the_envelope(project, conn, runner, tests_pass, monkeypatch):
    """The live check of 21 Nov: exit 4 dropped `night`, so the MCP said "the tests failed first" for a FIX."""
    from router import mcp_tools
    _night(conn)
    _write(conn)
    code, out = door(conn, 1, chatgpt=Chat("FIX\n1. [must] util.py has no docstring."))
    sent = _sent(out, code, monkeypatch)
    assert code == 4 and sent["night"]["verdict"] == "FIX" and sent["night"]["checked"] is True
    said = mcp_tools.fix_check_answer(sent["night"], "MARK", 7)
    assert "The check: fix (check)" in said and "util.py has no docstring" in said
    assert "tests failed first" not in said and "None" not in said


def test_failing_tests_carry_their_output_in_the_envelope(project, conn, runner, tests_pass, monkeypatch):
    _night(conn)
    _write(conn)
    runner.results.append(testrun.Result(1, "failed", "FAILED (failures=1)", "AssertionError: 145 != 144\nFAILED"))
    code, out = door(conn, 1, chatgpt=Chat("PASS"))
    sent = _sent(out, code, monkeypatch)
    assert code == 5 and sent["night"]["checked"] is False and "145 != 144" in sent["night"]["tests"]["tail"]


def test_the_last_failed_attempt_carries_its_night_facts_in_the_envelope(project, conn, runner, tests_pass,
                                                                          monkeypatch):
    _night(conn, attempts=1, allowance=4)
    _write(conn)
    door(conn, 1, chatgpt=Chat("FIX\n1. [must] wrong."))
    _write(conn, text="def helper():\n    return 2\n", expect=_sha("def helper():\n    return 1\n"))
    code, out = door(conn, 1, chatgpt=Chat("FIX\n1. not fixed: still wrong"))
    sent = _sent(out, code, monkeypatch)
    assert sent["night"]["verdict"] == "FIX" and sent["night"]["attempts_left"] == 0
