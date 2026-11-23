"""MCP brief 3, row 10 (decision 20): the Mac kept awake. A fake caffeinate (tests/conftest.py's `caffeinate`) and a
fake process table; nothing real starts and no model is called."""
import subprocess

import pytest

from router import __main__ as cli
from router import awake, log, night, runs
from tests.conftest import FAKE_START
from tests.test_auto_run import _approved, _route_plan
from tests.test_evening import NIGHT, _on, tests_pass  # noqa: F401 (the fixture)
from tests.test_filemode_flow import conn, project, runner  # noqa: F401 (fixtures)
from tests.test_night_tools import FAILING, FIXES, tool

HOLD_START = "2026-11-17T22:00:00+00:00"


@pytest.fixture
def table(monkeypatch):
    """The fake process table: this process and every fake caffeinate pid are alive, each with its own start time."""
    starts = {}

    def read(pid):
        import os
        if pid == os.getpid():
            return FAKE_START
        return starts.get(pid, HOLD_START if pid >= 900000 else None)
    monkeypatch.setattr(runs, "READ", read)
    return starts


@pytest.fixture
def run_folder(monkeypatch, tmp_path):
    folder = tmp_path / "run"
    folder.mkdir()
    monkeypatch.setattr(runs, "FOLDER", folder)
    return folder


def _night_stopped(conn, flags=NIGHT):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags=flags, usage="41% of the week", worker=FAILING(), chatgpt=FIXES())
    assert code == 4, out.message
    assert log.auto_of(run)["stop"]["code"] == "failed"
    return log.get_task(conn, run["task_id"])


# ---------- the commands ----------

def test_the_two_holds_are_argument_lists_with_i_and_s():
    assert awake.argv(pid=4321) == ["/usr/bin/caffeinate", "-i", "-s", "-w", "4321"]
    assert awake.argv(seconds=3600) == ["/usr/bin/caffeinate", "-i", "-s", "-t", "3600"]
    with pytest.raises(ValueError):
        awake.argv()
    with pytest.raises(ValueError):
        awake.argv(pid=1, seconds=2)


def test_a_hold_is_released_only_when_its_start_time_matches(caffeinate, table):
    held = awake.hold(pid=4321)
    assert held["started"] == HOLD_START and caffeinate.started[0].argv[-2:] == ["-w", "4321"]
    table[held["pid"]] = "2026-11-18T03:00:00+00:00"  # the pid now belongs to another process
    assert awake.release(held) is False and caffeinate.kills == []
    table[held["pid"]] = None  # gone
    assert awake.release(held) is False and caffeinate.kills == []
    table[held["pid"]] = HOLD_START
    assert awake.release(held) is True and caffeinate.kills == [held["pid"]]


def test_a_hold_with_no_start_time_is_never_signalled(caffeinate, monkeypatch):
    monkeypatch.setattr(runs, "READ", lambda pid: runs.UNKNOWN)
    held = awake.hold(minutes=60)
    assert held["started"] is None
    assert awake.release(held) is False and caffeinate.kills == []


def test_a_hold_that_cant_start_is_none_never_a_stop(monkeypatch):
    def broken(*a, **kw):
        raise OSError("no caffeinate here")
    monkeypatch.setattr(awake, "START", broken)
    assert awake.hold(pid=1) is None and awake.hold_after_stop("sr-x", 60) is None


def test_with_no_run_folder_an_after_stop_hold_is_not_left_running(caffeinate, table):
    assert runs.FOLDER is None
    assert awake.hold_after_stop("sr-x", 60) is None
    assert caffeinate.kills == [caffeinate.started[0].pid]


# ---------- while a run works ----------

def test_a_run_holds_while_it_works_and_releases_at_its_end(project, conn, runner, tests_pass, caffeinate, table):
    import os
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn)  # a page-started run: it holds while it works too
    assert code == 0, out.message
    working = [p for p in caffeinate.started if p.argv[-2:] == ["-w", str(os.getpid())]]
    assert len(working) == 1 and working[0].argv[:3] == ["/usr/bin/caffeinate", "-i", "-s"]
    assert caffeinate.kills == [working[0].pid]
    assert not [p for p in caffeinate.started if "-t" in p.argv]  # finished: nothing held after


# ---------- after a stop a door may open ----------

def test_a_night_stop_a_door_may_open_holds_60_minutes(project, conn, runner, tests_pass, caffeinate, table, run_folder):
    run = _night_stopped(conn)
    kept = awake.kept(run["task_id"])
    assert kept is not None and kept["minutes"] == 60 and kept["argv"][-2:] == ["-t", "3600"]
    assert night.door_may_open(run, log.auto_of(run), project="garden")


def test_the_minutes_are_a_setting(project, conn, runner, tests_pass, caffeinate, table, run_folder, monkeypatch):
    from router import settings
    monkeypatch.setattr(settings, "night_setting", lambda name: (15, "test"))
    run = _night_stopped(conn)
    assert awake.kept(run["task_id"])["argv"][-2:] == ["-t", "900"]


def test_no_after_stop_hold_off_a_night_run(project, conn, runner, tests_pass, caffeinate, table, run_folder):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, worker=FAILING(), chatgpt=FIXES())  # the page's run: no night record
    assert log.auto_of(run)["stop"]["code"] == "failed"
    assert awake.kept(run["task_id"]) is None
    assert not [p for p in caffeinate.started if "-t" in p.argv]


def test_no_hold_after_a_stop_no_door_opens(project, conn, runner, tests_pass, caffeinate, table, run_folder):
    run = _night_stopped(conn, flags={**NIGHT, "allowance": 0})  # no fix checks tonight: no door opens
    assert awake.kept(run["task_id"]) is None
    assert not [p for p in caffeinate.started if "-t" in p.argv]


def test_a_discard_releases_the_after_stop_hold(project, conn, runner, tests_pass, caffeinate, table, run_folder):
    run = _night_stopped(conn)
    pid = awake.kept(run["task_id"])["pid"]
    from router import receipt
    out = receipt.Receipt()
    code = cli.cmd_land([run["task_id"]], conn=conn, config={}, verb="discard", out=out)
    assert code == 0, out.message
    assert pid in caffeinate.kills and awake.kept(run["task_id"]) is None


def test_a_closed_night_releases_the_hold(project, conn, runner, tests_pass, caffeinate, table, run_folder):
    run = _night_stopped(conn)
    pid = awake.kept(run["task_id"])["pid"]
    code, out = tool(conn, "fix_write", step=1, path="SPEC.md", expect="none", text="x\n")
    assert code == 2 and out.code == "tier_4"
    assert pid in caffeinate.kills and awake.kept(run["task_id"]) is None


def test_a_door_that_goes_on_releases_the_hold_and_holds_while_working(project, conn, runner, tests_pass, caffeinate,
                                                                       table, run_folder, monkeypatch):
    """Every door that goes on, and --on, enter the run through _auto_run: it drops the after-stop hold first, holds
    -w against its own process while the loop works, and releases that at the end."""
    import os
    run = _night_stopped(conn)
    pid = awake.kept(run["task_id"])["pid"]
    seen = {}

    def loop(conn_, run_id, *a, **kw):
        seen["kept_while_working"] = awake.kept(run_id)
        seen["working"] = [p.pid for p in caffeinate.started if p.argv[-2:] == ["-w", str(os.getpid())]][-1]
        seen["killed_before"] = list(caffeinate.kills)
        return 0
    monkeypatch.setattr(cli, "_auto_loop", loop)
    assert cli._auto_run(conn, run["task_id"], None, {}, lambda *a: None, environ={}, settings_paths=[], label=None,
                         source="mcp", files_ready=lambda: (True, None)) == 0
    assert seen["kept_while_working"] is None and pid in seen["killed_before"]
    assert seen["working"] not in seen["killed_before"] and caffeinate.kills[-1] == seen["working"]


# ---------- the evening check's battery line ----------

@pytest.mark.parametrize("text, code, found", [
    ("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t81%; discharging;", 0, True),
    ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged;", 0, False),
    ("Now drawing from 'AC Power'\n", 0, False),
    ("", 1, False),
])
def test_on_battery_reads_pmset(monkeypatch, text, code, found):
    monkeypatch.setattr(awake, "BATT", lambda argv, **kw: subprocess.CompletedProcess(argv, code, text, ""))
    assert awake.on_battery() is found


def test_on_battery_is_false_when_pmset_cant_answer(monkeypatch):
    def broken(*a, **kw):
        raise OSError("no pmset")
    monkeypatch.setattr(awake, "BATT", broken)
    assert awake.on_battery() is False


def test_the_dry_run_warns_on_battery(project, conn, runner, tests_pass, monkeypatch):
    monkeypatch.setattr(awake, "BATT", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, "Now drawing from 'Battery Power'\n", ""))
    _route_plan(conn, _approved(conn))
    code, out, _run = _on(conn, flags=NIGHT, dry_run=True, evening_=True)
    assert code == 0, out.message
    ev = out.extra_any["auto"]["evening"]
    assert any("on battery" in str(w) for w in ev["warnings"])
    assert all("battery" not in str(r) for r in ev["refusals"])  # a warning, never a refusal
