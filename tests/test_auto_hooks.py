"""MCP brief 3, section 10: the live check's two test-only hooks. `SR_INJECT_STEP_FAIL=<k>` (with its
`SR_INJECT_STEP_PLANT` file) ends step k's attempts failed_check with no model call, the copy left holding the plant's
bytes; `SR_INJECT_AUTO_STOP=<code>:<k>` stops the run with blocked or need before step k. Both are refused on the real
log with nothing written. Fakes only; no model call."""
import json

import pytest

from router import __main__ as cli
from router import auto, copies, log, plan_limit, receipt
from tests.helpers import fake_label
from tests.test_auto_run import LOADED, STEP1, STEP2, _approved, _route_plan
from tests.test_evening import NIGHT, tests_pass  # noqa: F401 (the fixture)
from tests.test_filemode_flow import CODE, CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_loop import Clock, Webhook
from tests.test_night_tools import tool
from tests.test_resume_step import door
from tests.test_relay import CONFIG, ROSTER, Chat

PLANT = {"tests/test_tray.py": "import unittest\n\nassert 6 * 12 * 2 == 145\n", "tray/needs.py": "X = 1\n"}
SCRATCH = {"is_real_log": lambda db, root: False}


def _on(conn, environ, *, flags=NIGHT, worker=None, chatgpt=None):
    clock, hook = Clock(), Webhook()
    out = receipt.Receipt()
    code = cli.cmd_auto(["garden"], conn=conn, config=CONFIG, roster=ROSTER, loaded=LOADED, environ=environ,
                        settings_paths=[], label=fake_label(CODE), post=hook.post,
                        worker=worker or CopyWorker(STEP1, STEP2), chatgpt=chatgpt or Chat("PASS", "PASS", "PASS", "PASS"),
                        codex_login=lambda: True, fetch=hook.fetch, close=hook.close, sleep=clock.sleep, clock=clock,
                        files_ready=lambda: (True, None), on=True, dry_run=False, out=out,
                        night_flags=flags or {}, usage=True, text="41% of the week", evening=False)
    runs_ = [r for r in log.recent_tasks(conn, 50) if r["mode"] == "auto"]
    return code, out, runs_[0] if runs_ else None


@pytest.fixture
def plant(tmp_path):
    path = tmp_path / "plant.json"
    path.write_text(json.dumps(PLANT))
    return str(path)


@pytest.fixture
def scratch(monkeypatch):
    monkeypatch.setattr(plan_limit, "is_real_log", lambda db, *, root, run=None: False)


# ---------- the readers ----------

def test_unset_hooks_read_none():
    assert auto.hook_step_fail({}, None, root=None, **SCRATCH) is None
    assert auto.hook_auto_stop({"SR_INJECT_AUTO_STOP": ""}, None, root=None, **SCRATCH) is None


def test_both_hooks_are_refused_on_the_real_log(plant):
    real = {"is_real_log": lambda db, root: True}
    with pytest.raises(auto.AutoError, match="test-only"):
        auto.hook_step_fail({"SR_INJECT_STEP_FAIL": "2", "SR_INJECT_STEP_PLANT": plant}, None, root=None, **real)
    with pytest.raises(auto.AutoError, match="test-only"):
        auto.hook_auto_stop({"SR_INJECT_AUTO_STOP": "need:2"}, None, root=None, **real)


@pytest.mark.parametrize("raw", ["0", "x", "-1", "2.5"])
def test_a_step_fail_takes_a_step_number(raw):
    with pytest.raises(auto.AutoError):
        auto.hook_step_fail({"SR_INJECT_STEP_FAIL": raw}, None, root=None, **SCRATCH)


@pytest.mark.parametrize("raw", ["budget:2", "need", "need:0", "blocked:x", "stop_here:1"])
def test_an_auto_stop_takes_blocked_or_need_and_a_step(raw):
    with pytest.raises(auto.AutoError):
        auto.hook_auto_stop({"SR_INJECT_AUTO_STOP": raw}, None, root=None, **SCRATCH)


def test_the_readers_give_their_values(plant):
    assert auto.hook_step_fail({"SR_INJECT_STEP_FAIL": "2", "SR_INJECT_STEP_PLANT": plant}, None, root=None,
                               **SCRATCH) == (2, PLANT)
    assert auto.hook_auto_stop({"SR_INJECT_AUTO_STOP": "blocked:3"}, None, root=None, **SCRATCH) == ("blocked", 3)


@pytest.mark.parametrize("bad", [{"../x.py": "x"}, {"/etc/x": "x"}, {"SPEC.md": "x"}, {"docs/PLAN.md": "x"},
                                 {".env": "x"}, {"a/.git/config": "x"}, ["not", "a", "dict"], {"a.py": 3}])
def test_a_plant_outside_the_rule_is_refused(tmp_path, bad):
    path = tmp_path / "plant.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(auto.AutoError):
        auto.hook_step_fail({"SR_INJECT_STEP_FAIL": "1", "SR_INJECT_STEP_PLANT": str(path)}, None, root=None, **SCRATCH)


def test_a_plant_through_a_link_is_refused(tmp_path, plant):
    link = tmp_path / "link.json"
    link.symlink_to(plant)
    with pytest.raises(auto.AutoError):
        auto.hook_step_fail({"SR_INJECT_STEP_FAIL": "1", "SR_INJECT_STEP_PLANT": str(link)}, None, root=None, **SCRATCH)


# ---------- the run ----------

def test_on_with_a_hook_on_the_real_log_is_refused_with_nothing_written(project, conn, runner, tests_pass, monkeypatch,
                                                                        plant):
    monkeypatch.setattr(plan_limit, "is_real_log", lambda db, *, root, run=None: True)
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, {"SR_INJECT_STEP_FAIL": "1", "SR_INJECT_STEP_PLANT": plant})
    assert code == 2 and "test-only" in out.message
    assert run is None


def test_an_injected_step_fails_twice_with_no_call_and_leaves_the_plant(project, conn, runner, tests_pass, scratch,
                                                                       plant):
    _route_plan(conn, _approved(conn))
    worker, chatgpt = CopyWorker(), Chat()  # empty: any model call would fail the test
    code, out, run = _on(conn, {"SR_INJECT_STEP_FAIL": "1", "SR_INJECT_STEP_PLANT": plant}, worker=worker,
                         chatgpt=chatgpt)
    assert code == 4, out.message
    record = log.auto_of(run)
    assert record["stop"]["code"] == "failed" and record["stop"]["step"] == 1
    steps = [r for r in log.recent_tasks(conn, 50) if r["parent"] == run["task_id"]]
    assert len(steps) == 2  # the try and its retry
    for row in steps:
        assert row["route_reason"].startswith(auto.INJECTED_WHY) and row["check_state"] == "failed"
        assert log.calls_for(conn, row["task_id"]) == []
    folder = copies.folder_of(run["task_id"])
    for rel, body in PLANT.items():  # the failed try is real bytes, still in the copy (no restore after the retry)
        assert (folder / rel).read_text() == body
    assert auto.used_calls(conn, run["task_id"]) == 0


def test_after_an_injected_failure_a_fix_write_opens_the_door(project, conn, runner, tests_pass, scratch, plant):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, {"SR_INJECT_STEP_FAIL": "1", "SR_INJECT_STEP_PLANT": plant}, worker=CopyWorker(),
                         chatgpt=Chat())
    import hashlib
    sha = hashlib.sha256(PLANT["tray/needs.py"].encode()).hexdigest()
    code, out = tool(conn, "fix_write", step=1, path="tray/needs.py", expect=sha, text="X = 2\n")
    assert code == 0, out.message


@pytest.mark.parametrize("which", ["need", "blocked"])
def test_an_injected_stop_stops_before_its_step_and_no_door_opens(project, conn, runner, tests_pass, scratch, which):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, {"SR_INJECT_AUTO_STOP": f"{which}:1"}, worker=CopyWorker(), chatgpt=Chat())
    assert code == 4, out.message
    record = log.auto_of(run)
    assert record["stop"]["code"] == which and record["stop"]["step"] == 1
    assert "injected" in record["stop"]["why"]
    assert [r for r in log.recent_tasks(conn, 50) if r["parent"] == run["task_id"]] == []  # no step ran
    code, out = tool(conn, "fix_check", step=1, text="a reason")
    assert (code, out.code) == (2, "no_door")
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "no_door")
