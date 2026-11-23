"""MCP brief 3, row 9 (A3, A11): `sr land <run> --before-step <k>` lands exactly step k's own first start snapshot,
steps before k ticked and k on open, `before-so-far` first and a refused land putting the run back; `auto.recap` on
`sr show --json`'s `auto.recap`: each step's musts (fixed or open), the fixes tier 3 first with before and after, the
yardstick changes, the calls, what's left open and both /usage readings; `sr land --usage -- '<words>'`. The garden plan
has two steps, so "before step 2" stands for the brief's "before step 3" on four. Fakes only; no model."""
import pytest

from router import __main__ as cli
from router import auto, copies, landing, log, receipt
from tests.test_auto_run import STEP1, STEP2, _approved, _route_plan
from tests.test_evening import NIGHT, _on, tests_pass  # noqa: F401 (the fixture)
from tests.test_filemode_flow import CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_fix_check import _night, _write, door
from tests.test_handoff_contract import HANDOFF
from tests.test_night_tools import _sha
from tests.test_relay import CONFIG, Chat


def _finished_with_a_tier_3_fix(conn):
    """Step 1 failed twice; the fix (a code file and a new test file: tier 3) passed; step 2 ran; the run finished."""
    run = _night(conn)
    _write(conn)  # util.py: tier 1
    _write(conn, path="tests/test_util.py", text="import unittest\n")  # a test file added: tier 3
    code, out = door(conn, 1, chatgpt=Chat("PASS", "PASS"))
    assert code == 0, out.message
    run = log.get_task(conn, run["task_id"])
    assert auto.run_state(run, log.auto_of(run)) == "finished"
    return run


def land(conn, run, *, before_step=None, usage=None):
    out = receipt.Receipt()
    code = cli.cmd_land([run["task_id"]], conn=conn, config=CONFIG, verb="land", out=out, before_step=before_step,
                        usage=usage is not None, text=usage)
    return code, out


def test_land_up_to_before_step_2_lands_exactly_its_snapshot(project, conn, runner, tests_pass):
    run = _finished_with_a_tier_3_fix(conn)
    snap = copies.contents_at(run["task_id"], "step-2-1-start")
    facts = auto.before_step(conn, run, 2)
    assert facts["k"] == 2 and facts["lands"] == [1] and facts["snapshot"] == "step-2-1-start"
    code, out = land(conn, run, before_step=2)
    assert code == 0, out.message
    for path, data in snap.items():
        if path in ("docs/PLAN.md", "HANDOFF.md"):
            continue
        assert (project / path).read_bytes() == data, path
    assert not (project / "convert.py").exists()  # step 2's file stayed out
    text = (project / "docs" / "PLAN.md").read_text()
    assert "- [x] **Step 1.**" in text and "- [ ] **Step 2.**" in text
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert [s["state"] for s in record["steps"]] == ["done", "open"]


@pytest.mark.parametrize("k, words", [(1, "lands nothing: Discard run instead"), (3, "has steps 1 to 2, not 3")])
def test_before_step_1_and_past_the_last_step_are_refused(project, conn, runner, tests_pass, k, words):
    run = _finished_with_a_tier_3_fix(conn)
    code, out = land(conn, run, before_step=k)
    assert code == 2 and words in out.message


def test_a_step_before_k_that_didnt_pass_is_refused(project, conn, runner, tests_pass):
    run = _night(conn)  # stopped on step 1, failed
    code, out = land(conn, run, before_step=2)
    assert code == 2 and "step 1 didn't pass" in out.message


def test_a_refused_land_puts_the_run_back(project, conn, runner, tests_pass, monkeypatch):
    run = _finished_with_a_tier_3_fix(conn)
    before = log.auto_of(log.get_task(conn, run["task_id"]))
    convert = (copies.folder_of(run["task_id"]) / "convert.py").read_bytes()

    def refuse(*a, **k):
        raise landing.Refused("the folder changed under the run", code="land_refused")
    monkeypatch.setattr(landing, "land", refuse)
    code, out = land(conn, run, before_step=2)
    assert code == 2
    after = log.get_task(conn, run["task_id"])
    assert [s["state"] for s in log.auto_of(after)["steps"]] == [s["state"] for s in before["steps"]] == ["done", "done"]
    assert (copies.folder_of(run["task_id"]) / "convert.py").read_bytes() == convert
    assert auto.run_state(after, log.auto_of(after)) == "finished"


def test_the_recap_lists_tier_3_first_with_before_and_after(project, conn, runner, tests_pass):
    run = _finished_with_a_tier_3_fix(conn)
    found = auto.recap(conn, run)
    assert found["tier3"] == 1 and [f["tier"] for f in found["fixes"]] == [3]
    fix = found["fixes"][0]
    assert any(line.startswith("+def helper") for line in fix["diff"]) and fix["verdict"] == "PASS"
    assert fix["reason"] == "util.py: the helper the step needed was missing"
    assert fix["before_step"] is None  # a tier-3 fix on step 1: up to before step 1 lands nothing (Discard run instead)
    assert auto.before_step(conn, run, 2)["k"] == 2  # a later step's land is there
    assert found["calls"]["fix_checks"] == 1 and found["calls"]["allowance"] == NIGHT["allowance"]
    assert found["usage"] == {"before": None, "after": None}
    assert found["steps"][0]["fix_attempts"] == 1 and found["steps"][1]["state"] == "done"
    assert log.auto_of(run) and cli.jsonview.task_view(conn, run)["auto"]["recap"]["tier3"] == 1  # on the JSON


def test_the_recap_still_reads_once_the_run_landed_and_its_copy_is_gone(project, conn, runner, tests_pass):
    """Row 12: a landed or discarded run has no copy; the recap still reads (the fixes, their tiers and words), its diff
    lines empty. (`_fix_before_after` now checks the copy before asking git, so a build with no git, as the demo's, reads
    it too.)"""
    run = _finished_with_a_tier_3_fix(conn)
    code, out = land(conn, run)
    assert code == 0, out.message
    run = log.get_task(conn, run["task_id"])
    assert not copies.exists(run["task_id"])
    found = auto.recap(conn, run)
    assert found is not None and found["tier3"] == 1 and found["fixes"][0]["diff"] == []
    assert cli.jsonview.task_view(conn, run)["auto"]["recap"]["tier3"] == 1


def test_a_step_fixed_once_lists_its_one_must_as_fixed(project, conn, runner, tests_pass):
    _route_plan(conn, _approved(conn))
    worker = CopyWorker(STEP1, ("fixed it\n\n" + HANDOFF, {"cli.py": "print('help!')\n"}), STEP2)
    code, out, run = _on(conn, flags=NIGHT, worker=worker,
                         chatgpt=Chat("FIX\n1. [must] The help line is missing.", "PASS\n1. fixed", "PASS"))
    assert code == 0, out.message
    found = auto.recap(conn, log.get_task(conn, run["task_id"]))
    assert [(m["text"], m["state"]) for m in found["steps"][0]["musts"]] == [("The help line is missing.", "fixed")]


def test_land_usage_is_kept_before_the_land(project, conn, runner, tests_pass):
    run = _finished_with_a_tier_3_fix(conn)
    code, out = land(conn, run, usage="58% of the week")
    assert code == 0, out.message
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["night"]["usage_after"] == "58% of the week"
    assert auto.recap(conn, log.get_task(conn, run["task_id"]))["usage"] == {"before": None, "after": "58% of the week"}
    entry = (project / "HANDOFF.md").read_text()
    assert "tier 3" in entry
    # the readings go in the recap only (decision 15.4): the entry rides in every later prompt (live check, 21 Nov)
    assert "/usage" not in entry and "58% of the week" not in entry


def test_the_fix_tasks_step_lands_as_done(project, conn, runner, tests_pass):
    run = _finished_with_a_tier_3_fix(conn)
    code, out = land(conn, run)
    assert code == 0, out.message
    text = (project / "docs" / "PLAN.md").read_text()
    assert "- [x] **Step 1.**" in text and "- [x] **Step 2.**" in text
    assert (project / "util.py").exists() and (project / "convert.py").exists()


def test_before_step_and_usage_are_refused_off_a_run(project, conn, runner, tests_pass):
    from tests.test_filemode_flow import route
    code, said, row = route(conn, worker=CopyWorker(STEP1))
    code, out = land(conn, row, before_step=2)
    assert code == 2 and out.code == "usage"
