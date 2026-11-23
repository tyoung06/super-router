"""MCP brief 3, row 8 (section 3.2, door 2): `sr auto --json <p> --resume-step <k>`: after a stuck call, a sub-agent limit
or a process that ended, once a step a night, exactly what `--on` does with the stopped step (resumed as Resume allows, in
the same copy); the run goes on. It costs nothing from the allowance. Fakes only (a throwaway git project); no model."""
from router import __main__ as cli
from router import auto, claude_worker, log, night, receipt
from tests.helpers import fake_label
from tests.test_auto_run import LOADED, STEP1, STEP2, _approved, _route_plan
from tests.test_evening import NIGHT, _on, tests_pass  # noqa: F401 (the fixture)
from tests.test_filemode_flow import CODE, CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_loop import Clock, Webhook
from tests.test_night_tools import FAILING, FIXES
from tests.test_relay import CONFIG, ROSTER, Chat

STUCK = claude_worker.WorkerError("stuck: no output for 10 minutes", code="stuck")


def _stuck_night(conn):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags=NIGHT, worker=CopyWorker(STUCK), chatgpt=Chat("PASS"))
    record = log.auto_of(run)
    assert record["stop"]["code"] == "stuck", (record["stop"], out.message[-800:])
    return log.get_task(conn, run["task_id"])


def door(conn, k, *, worker=None, chatgpt=None):
    clock, hook = Clock(), Webhook()
    out = receipt.Receipt()
    code = cli.cmd_auto(["garden"], conn=conn, config=CONFIG, roster=ROSTER, loaded=LOADED, environ={}, settings_paths=[],
                        label=fake_label(CODE), post=hook.post, worker=worker or CopyWorker(STEP1, STEP2),
                        chatgpt=chatgpt or Chat("PASS", "PASS"), codex_login=lambda: True, fetch=hook.fetch,
                        close=hook.close, sleep=clock.sleep, clock=clock, files_ready=lambda: (True, None), out=out,
                        night_tool="resume_step", resume_k=k)
    return code, out


def test_a_stuck_stop_is_resumed_once_and_the_run_goes_on(project, conn, runner, tests_pass):
    run = _stuck_night(conn)
    code, out = door(conn, 1)
    assert code == 0, out.message
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["night"]["resumed"] == [1] and [s["state"] for s in record["steps"]] == ["done", "done"]
    assert record["night"]["used"] == 0 and night.left(record["night"]) == NIGHT["allowance"]  # the allowance unchanged


def test_a_second_stuck_stop_of_the_same_step_is_refused(project, conn, runner, tests_pass):
    run = _stuck_night(conn)
    code, out = door(conn, 1, worker=CopyWorker(STUCK))  # resumed, and stuck again
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["stop"]["code"] == "stuck" and record["night"]["resumed"] == [1]
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "resumed_once")


def test_a_process_that_ended_is_resumed(project, conn, runner, tests_pass):
    run = _stuck_night(conn)
    record = log.auto_of(run)
    record["stop"] = {"code": "stopped", "why": "the process ended (pid 4242)", "step": 1}
    log.set_auto(conn, run["task_id"], record)
    code, out = door(conn, 1)
    assert code == 0, out.message
    assert log.auto_of(log.get_task(conn, run["task_id"]))["night"]["resumed"] == [1]


def test_a_failed_stop_is_door_1s_not_this_ones(project, conn, runner, tests_pass):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags=NIGHT, worker=FAILING(), chatgpt=FIXES())
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "no_door") and "opens a fix" in out.message


def test_another_stopped_or_a_stop_no_door_opens_is_refused(project, conn, runner, tests_pass):
    run = _stuck_night(conn)
    record = log.auto_of(run)
    record["stop"] = {"code": "stopped", "why": "step 1 (#3) is waiting on land", "step": 1}
    log.set_auto(conn, run["task_id"], record)
    assert door(conn, 1)[1].code == "no_door"


def test_a_step_resume_refuses_is_refused_with_its_reason(project, conn, runner, tests_pass, monkeypatch):
    run = _stuck_night(conn)
    from router import resume
    monkeypatch.setattr(resume, "decide", lambda *a, **k: resume._no("a fallback is never resumed", code="wrong_state"))
    code, out = door(conn, 1)
    assert (code, out.code) == (2, "resume_refused") and "a fallback is never resumed" in out.message
    assert log.auto_of(log.get_task(conn, run["task_id"]))["night"]["resumed"] == []


def test_the_wrong_step_is_refused(project, conn, runner, tests_pass):
    _stuck_night(conn)
    assert door(conn, 2)[1].code == "wrong_step"


def test_a_run_with_no_night_is_refused(project, conn, runner, tests_pass):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, worker=CopyWorker(STUCK), chatgpt=Chat("PASS"))
    assert log.auto_of(run)["stop"]["code"] == "stuck"
    assert door(conn, 1)[1].code == "no_night"
    assert auto.run_state(log.get_task(conn, run["task_id"]), log.auto_of(log.get_task(conn, run["task_id"]))) == "stopped"
