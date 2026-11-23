"""MCP brief 3, row 6 (section 3.4): the Commander's tools in the router: `--copy-read`, `--fix-write`, `--fix-step` and
`--fix-tests`, each behind the doors' guards (section 3.2), each refusal changing nothing (every file and the record
hashed before and after); the attempt's `fix-<k>-<a>-before` snapshot at its first change; the overrides read by the next
STEP block, the check's line, the next step's tests and docs/PLAN.md, never by another task, never config. Fakes only (a
throwaway git project under tmp); no model call."""
import hashlib
import json
import os

import pytest

from router import __main__ as cli
from router import auto, copies, log, night, plan, projects, receipt
from tests.test_auto_run import _approved, _route_plan, _steps
from tests.test_evening import NIGHT, _on, tests_pass  # noqa: F401 (the fixture)
from tests.test_filemode_flow import CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_handoff_contract import HANDOFF
from tests.test_relay import Chat

def FAILING():  # noqa: N802 (fresh fakes each time: they are used up as they answer)
    return CopyWorker(("bad\n\n" + HANDOFF, {"cli.py": "broken\n"}), ("bad again\n\n" + HANDOFF, {"cli.py": "broken2\n"}),
                      ("bad\n\n" + HANDOFF, {"cli.py": "broken3\n"}), ("bad again\n\n" + HANDOFF, {"cli.py": "broken4\n"}))


def FIXES():  # noqa: N802
    return Chat("FIX\n1. [must] It is broken.", "FIX\n1. not fixed: still broken",
                "FIX\n1. [must] It is broken.", "FIX\n1. not fixed: still broken")


@pytest.fixture
def stopped(project, conn, runner, tests_pass):
    """A night run on the garden plan, stopped `failed` on step 1 after its retry."""
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags=NIGHT, usage="41% of the week", worker=FAILING(), chatgpt=FIXES())
    assert code == 4, out.message
    record = log.auto_of(run)
    assert record["stop"]["code"] == "failed" and record["stop"]["step"] == 1 and record["night"] is not None
    return log.get_task(conn, run["task_id"])


def tool(conn, which, *, step=None, path=None, expect=None, delete=False, field=None, text=None, offset=0, name="garden"):
    out = receipt.Receipt()
    code = cli.cmd_auto([name], conn=conn, config={}, roster=None, loaded=None, environ={}, settings_paths=[],
                        label=None, post=None, worker=None, on=False, out=out, night_tool=which, path=path,
                        offset=offset, step=step, expect=expect, delete=delete, field=field, text=text)
    return code, out


def _sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def _hashes(conn, run):
    """Every file of the copy and its history, and the run's record: what a refusal must leave as it was."""
    found = {}
    for root in (copies.folder_of(run["task_id"]), copies.history_of(run["task_id"])):
        for top, _dirs, names in os.walk(root):
            for n in names:
                full = os.path.join(top, n)
                if not os.path.islink(full):
                    found[full] = _sha(open(full, "rb").read())
    found["record"] = _sha(json.dumps(log.auto_of(log.get_task(conn, run["task_id"])), sort_keys=True))
    return found


# ---------- copy_read ----------

def test_copy_read_lists_the_copys_files_and_writes_nothing(conn, stopped):
    before = _hashes(conn, stopped)
    code, out = tool(conn, "copy_read")
    assert code == 0, out.message
    listed = {f["path"]: f for f in out.extra["copy"]["files"]}
    assert "cli.py" in listed and listed["cli.py"]["sha256"] == _sha("broken4\n")  # the failed try is in the copy
    assert all(not p.startswith(".git") for p in listed)
    assert _hashes(conn, stopped) == before


def test_copy_read_gives_4000_characters_of_a_file_from_an_offset(conn, stopped):
    (copies.folder_of(stopped["task_id"]) / "long.txt").write_text("a" * 5000 + "b" * 10)
    code, out = tool(conn, "copy_read", path="long.txt", offset=4000)
    found = out.extra["copy"]
    assert code == 0 and found["text"] == "a" * 1000 + "b" * 10 and found["size"] == 5010 and found["next_offset"] is None
    code, out = tool(conn, "copy_read", path="long.txt")
    assert out.extra["copy"]["next_offset"] == 4000 and len(out.extra["copy"]["text"]) == 4000


@pytest.mark.parametrize("path", ["../x", "/etc/hosts", ".git/config", "a/../../b"])
def test_copy_read_refuses_a_path_outside_the_run(conn, stopped, path):
    code, out = tool(conn, "copy_read", path=path)
    assert code == 2 and out.code == "bad_path"


# ---------- each guard of section 3.2, nothing changed ----------

def test_a_day_task_a_page_run_and_another_project_are_refused(project, conn, runner):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn)  # a page-started run (no night), finished and waiting to land
    before = _hashes(conn, run)
    code, out = tool(conn, "fix_write", step=1, path="cli.py", expect="none", text="x\n")
    assert code == 2 and out.code in ("no_night", "wrong_state")
    code, out = tool(conn, "fix_tests", text="python3 -m unittest -q", name="seed-shop")
    assert code == 2 and out.code == "other_project"
    assert _hashes(conn, run) == before


def test_no_night_is_refused_on_a_stopped_page_run(project, conn, runner):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, worker=FAILING(), chatgpt=FIXES())
    assert log.auto_of(run)["stop"]["code"] == "failed"
    before = _hashes(conn, run)
    code, out = tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text="print('help')\n")
    assert (code, out.code) == (2, "no_night") and _hashes(conn, run) == before


@pytest.mark.parametrize("change, code", [
    (lambda r: r.update(stop={"code": "budget", "why": "at the budget", "step": 1}), "no_door"),
    (lambda r: r.update(stop={"code": "blocked", "why": "blocked", "step": 1}), "no_door"),
    (lambda r: r["night"].update(closed="a fix tried to write SPEC.md"), "night_closed"),
    (lambda r: r["night"].update(used=2), "allowance_spent"),
    (lambda r: r["night"].update(fixes=[{"step": 1, "attempt": 1, "state": "failed"}]), "attempts_spent"),
    (lambda r: r.update(stop={"code": "stuck", "why": "Stuck: no output for 10 minutes", "step": 1}), "no_door"),
])
def test_each_guard_refuses_with_nothing_changed(conn, stopped, change, code):
    record = log.auto_of(stopped)
    change(record)
    log.set_auto(conn, stopped["task_id"], record)
    before = _hashes(conn, stopped)
    found, out = tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text="print('help')\n")
    assert (found, out.code) == (2, code), out.message
    assert _hashes(conn, stopped) == before


def test_a_step_that_isnt_the_stopped_one_is_refused(conn, stopped):
    before = _hashes(conn, stopped)
    found, out = tool(conn, "fix_write", step=2, path="cli.py", expect=_sha("broken4\n"), text="x\n")
    assert (found, out.code) == (2, "wrong_step") and _hashes(conn, stopped) == before


def test_the_guard_order_is_section_3_2s():
    record = {"night": {"allowance": 2, "used": 2, "attempts": 1, "fixes": [{"step": 1, "state": "failed"}]},
              "stop": {"code": "failed", "step": 1}}

    class Row(dict):
        def keys(self):
            return super().keys()
    run = Row(mode="auto", project="garden")
    assert night.door_refusal(run, record, "fix_write", 1, project="garden", state="stopped")[0] == "allowance_spent"
    assert night.door_refusal(run, record, "fix_write", 1, project="garden", state="running")[0] == "wrong_state"
    assert night.door_refusal(run, {**record, "night": None}, "fix_write", 1, project="garden", state="stopped")[0] == \
        "no_night"


# ---------- fix_write's path rule, text and expect ----------

@pytest.mark.parametrize("path, code", [("../x", "bad_path"), ("/tmp/x", "bad_path"), (".git/config", "tier_4"),
                                        (".env", "tier_4"), ("SPEC.md", "tier_4"), ("docs/PLAN.md", "tier_4")])
def test_a_write_outside_the_rule_is_refused(conn, stopped, path, code):
    before = _hashes(conn, stopped)
    found, out = tool(conn, "fix_write", step=1, path=path, expect="none", text="x\n")
    assert (found, out.code) == (2, code), out.message
    if code == "tier_4":  # A4: refused, nothing changed but the night closed
        assert log.auto_of(log.get_task(conn, stopped["task_id"]))["night"]["closed"]
        found, out = tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text="x\n")
        assert out.code == "night_closed"
    else:
        assert _hashes(conn, stopped) == before


def test_a_write_through_a_link_is_refused(conn, stopped):
    (copies.folder_of(stopped["task_id"]) / "lnk").symlink_to("/tmp")
    found, out = tool(conn, "fix_write", step=1, path="lnk/x.py", expect="none", text="x\n")
    assert (found, out.code) == (2, "bad_path")


def test_a_stale_expect_past_200000_a_nul_and_a_key_shape_are_refused(conn, stopped):
    before = _hashes(conn, stopped)
    assert tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("old\n"), text="x\n")[1].code == "stale"
    assert tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text="x" * 200_001)[1].code == "too_long"
    assert tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text="a\x00b")[1].code == "bad_text"
    assert _hashes(conn, stopped) == before
    key = "ghp_" + "Z" * 36  # built from pieces, never spelled whole
    found, out = tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text=f"T = '{key}'\n")
    assert out.code == "tier_4" and log.auto_of(log.get_task(conn, stopped["task_id"]))["night"]["closed"]


def test_a_good_write_snapshots_the_attempt_first_and_reports_the_tier(conn, stopped):
    code, out = tool(conn, "fix_write", step=1, path="helpers.py", expect="none", text="def h():\n    return 1\n")
    assert code == 0, out.message
    answer = out.extra["night"]
    assert answer["sha256"] == _sha("def h():\n    return 1\n") and answer["tier"] == 1 and answer["attempt"] == 1
    run = stopped["task_id"]
    assert copies.has_snapshot(run, "fix-1-1-before")
    assert copies.contents_at(run, "fix-1-1-before")["cli.py"] == b"broken4\n"  # the failed try, as it was
    entry = log.auto_of(log.get_task(conn, run))["night"]["fixes"][0]
    assert entry["state"] == "open" and entry["tier"] == 1 and entry["snapshot"] == "fix-1-1-before"
    code, out = tool(conn, "fix_write", step=1, path="cli.py", expect=_sha("broken4\n"), text="print('help')\n")
    assert out.extra["night"]["tier"] == 1  # a done-when naming cli.py doesn't make it a test file (STOP L's narrowing)

    found = log.auto_of(log.get_task(conn, run))["night"]["fixes"]
    assert len(found) == 1 and found[0]["attempt"] == 1  # one attempt, however many writes


# ---------- the overrides ----------

def test_a_step_override_is_read_by_the_next_step_block_and_the_check_line(conn, stopped):
    code, out = tool(conn, "fix_step", step=2, field="done_when", text="test_convert.py passes; minus 40 reads the same both ways")
    assert code == 0, out.message
    assert out.extra["night"]["tier"] == 3
    run = log.get_task(conn, stopped["task_id"])
    record = log.auto_of(run)
    assert record["night"]["overrides"]["steps"]["2"]["done_when"] == "test_convert.py passes; minus 40 reads the same both ways"
    plan_row = log.get_task(conn, record["plan"])
    assert "Done when" in plan.render(plan.record_of(plan_row), n=1, date="d")  # the plan record itself unchanged
    assert "minus 40 reads the same" not in json.dumps(plan.record_of(plan_row))
    step_row = {"task_id": "sr-x", "parent": run["task_id"], "plan_step": json.dumps({"plan": record["plan"], "step": 2})}
    from unittest import mock
    with mock.patch.object(plan, "step_of", lambda task: {"plan": record["plan"], "step": 2}):
        for kind in ("do", "check"):
            assert "Its finish line: test_convert.py passes; minus 40 reads the same both ways." in plan.step_text(conn, step_row, kind)
    changes = night.step_changes(record["night"], plan.record_of(plan_row))
    text = plan.render(plan.record_of(plan_row), n=1, date="d", changes=changes)
    assert "  - Done when: test_convert.py passes; minus 40 reads the same both ways" in text
    assert "  - Changed tonight (tier 3), its done-when: was" in text


def test_a_done_step_and_a_bad_line_are_refused(conn, stopped):
    assert tool(conn, "fix_step", step=1, field="text", text="")[1].code == "bad_step"
    assert tool(conn, "fix_step", step=2, field="text", text="@claude do it")[1].code == "bad_step"
    assert tool(conn, "fix_step", step=2, field="done_when", text="x" * 300)[1].code == "bad_step"
    assert tool(conn, "fix_step", step=9, field="text", text="a new step")[1].code == "bad_step"


def test_a_test_command_override_is_the_runs_only_and_never_config(conn, stopped):
    before = projects.tests_of("garden")
    code, out = tool(conn, "fix_tests", text="python3 -m unittest -q tests")
    assert code == 0 and out.extra["night"]["tier"] == 3
    assert projects.tests_of("garden") == before  # config/project_tests.json unchanged
    record = log.auto_of(log.get_task(conn, stopped["task_id"]))
    assert record["night"]["overrides"]["tests"] == ["python3", "-m", "unittest", "-q", "tests"]
    from router import filecalls
    other = {"task_id": "sr-other", "project": "garden", "project_files": json.dumps({"mode": "on"})}
    assert filecalls.test_words(other) == before  # by no other task
    step = {"task_id": "sr-step", "project": "garden",
            "project_files": json.dumps({"mode": "on", "test_words": ["python3", "-m", "unittest", "-q", "tests"]})}
    assert filecalls.test_words(step) == ["python3", "-m", "unittest", "-q", "tests"]


def test_the_plan_tasks_record_never_changes(conn, stopped):
    plan_id = log.auto_of(stopped)["plan"]
    before = json.dumps(plan.record_of(log.get_task(conn, plan_id)), sort_keys=True)
    tool(conn, "fix_step", step=2, field="text", text="Add the conversion and its help line.")
    tool(conn, "fix_tests", text="python3 -m unittest")
    assert json.dumps(plan.record_of(log.get_task(conn, plan_id)), sort_keys=True) == before
