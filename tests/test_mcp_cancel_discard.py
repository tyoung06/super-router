"""MCP brief 1, row 6: `cancel` and `discard`. `cancel` stops a running job and nothing else: on a change waiting to
land it is refused, naming `discard` (in Terminal `sr cancel` would discard it; here it can't). `discard` drops a routed
or team job's kept change (waiting to land, failed its check, or stopped), only when the size the call carries is the
router's. A plan, a run, a split and their pieces stay on the page. The reads are canned, the commands a stand-in."""
import pytest

from router import mcp_server as ms
from tests import mcp_stdio as kit
from tests.mcp_stdio import OTHER_ID, PLAN_ID, PROJECT, TID, TID2
from tests.test_mcp_reads import docs, refusal_of, text_of
from tests.test_mcp_server import call, server

SIZE = {"files": 2, "plus": 46, "minus": 2}


def act(name, given, *jobs, runs=None, after=None):
    """One call: (the answer, the commands started). `after`: the job as `show` gives it once the command ran."""
    runs = runs or kit.FakeRuns()
    found = docs(*jobs)
    srv, out, seen, _n = server(found, runs=runs)
    srv.tick, srv.action_wait = 0, 0
    if after is not None:
        real = runs.start

        def start(args, display, **kw):
            found["shows"][str(after["n"])] = found["shows"][after["task_id"]] = after
            return real(args, display, **kw)
        runs.start = start
    return call(srv, out, name, given), runs.started


def refused(name, given, *jobs):
    answer, started = act(name, given, *jobs)
    assert started == []
    said = refusal_of(answer)
    assert said.endswith("Nothing ran.")
    return said


def stopped(**over):
    """A job whose build call stopped: its copy is kept, nothing waits to land."""
    return kit.failed(outcome="stopped", status="failed", check_state=None, open_musts=[], **over)


def a_plan(**over):
    return kit.show(task_id=PLAN_ID, n=5, mode="plan", preset="redteam", **over)


def a_run(**over):
    return kit.show(task_id=PLAN_ID, n=5, mode="auto", preset=None, **over)


def a_runs_step(**over):
    return kit.show(parent=PLAN_ID, piece_of={"split": None, "run": PLAN_ID, "n": 5, "step": 1, "team": "route"}, **over)


def a_split(**over):
    return kit.show(task_id=PLAN_ID, n=5, mode="split", preset=None, **over)


def a_versus(**over):
    return kit.show(mode="relay", preset="versus", **over)


# ---------- cancel ----------

def test_cancel_stops_a_running_job_with_the_builders_own_command():
    done = kit.running(status="cancelled", outcome="cancelled")
    answer, started = act("cancel", {"job": 8}, kit.running(), after=done)
    assert started == [["cancel", "--json", TID2]] and ms.allowed(started[0], PROJECT)
    assert text_of(answer) == "Cancelled: job #8 is stopped. Its state now: cancelled."


def test_cancel_closes_a_job_that_waits_for_a_skill():
    answer, started = act("cancel", {"job": 8}, kit.floor(), after=kit.floor(status="cancelled", waiting_on=None,
                                                                             outcome="cancelled"))
    assert started == [["cancel", "--json", TID2]] and "Cancelled: job #8" in text_of(answer)


def test_cancel_on_a_change_waiting_to_land_is_refused_naming_discard():
    said = refused("cancel", {"job": 7}, kit.show())
    assert "Refused (wrong_state)" in said and "waits to land" in said and "discard(job=7" in said


@pytest.mark.parametrize("job,word", [(kit.failed(), "failed its check"), (stopped(), "stopped"),
                                      (kit.show(waiting_on=None, outcome="passed",
                                                project_files={"mode": "on", "state": "landed", "changed": []}),
                                       "landed")])
def test_cancel_on_a_job_that_already_ended_is_refused(job, word):
    said = refused("cancel", {"job": job["n"]}, job)
    assert "Refused (wrong_state)" in said and word in said and "isn't running" in said


def test_cancel_names_discard_for_an_ended_job_whose_change_is_kept():
    assert "discard(job=8" in refused("cancel", {"job": 8}, kit.failed())


@pytest.mark.parametrize("job", [a_run(status="sent", waiting_on=None),  # MCP brief 2: a running plan cancels now
                                 a_runs_step(status="sent", waiting_on=None), a_split(status="sent", waiting_on=None),
                                 a_versus(status="sent", waiting_on=None)])
def test_cancel_leaves_a_plan_a_run_a_split_and_their_pieces_to_the_page(job):
    """MCP brief 2: a run is stopped by auto_off, and a run's step names its run; the rest stay on the page."""
    said = refused("cancel", {"job": job["n"]}, job)
    wanted = {"auto": "auto_off"}.get(job.get("mode"), "run #" if (job.get("piece_of") or {}).get("run") else "on the page")
    assert "Refused (wrong_state)" in said and wanted in said


def test_cancel_relays_the_routers_own_refusal():
    runs = kit.FakeRuns(lambda args: (2, kit.envelope(2, reason_code="state_changed", message="Refused: #8 just ended.")))
    answer, started = act("cancel", {"job": 8}, kit.running(), runs=runs)
    assert refusal_of(answer) == "The router refused (state_changed): Refused: #8 just ended."
    assert len(started) == 1


# ---------- discard ----------

def test_discard_drops_a_change_waiting_to_land():
    gone = kit.show(waiting_on=None, outcome="passed", project_files={"mode": "on", "state": "discarded", "copy": False,
                                                                      "changed": kit.show()["project_files"]["changed"]})
    answer, started = act("discard", {"job": 7, **SIZE}, kit.show(), after=gone)
    assert started == [["discard", "--json", TID]] and ms.allowed(started[0], PROJECT)
    assert text_of(answer) == ("Discarded: job #7's change (2 files, +46 -2) is dropped. herb-garden's files are as "
                               "they were.")


@pytest.mark.parametrize("job", [kit.failed(), stopped(), kit.failed(check_state="blocked", outcome="blocked")])
def test_discard_drops_a_failed_a_stopped_or_a_blocked_jobs_kept_change(job):
    answer, started = act("discard", {"job": 8, "files": 1, "plus": 9, "minus": 1}, job)
    assert started == [["discard", "--json", TID2]] and "Discarded: job #8" in text_of(answer)


@pytest.mark.parametrize("given", [{"files": 3, "plus": 46, "minus": 2}, {"files": 2, "plus": 45, "minus": 2},
                                   {"files": 2, "plus": 46, "minus": 3}, {"files": 0, "plus": 0, "minus": 0}])
def test_a_size_that_is_not_the_routers_is_refused(given):
    said = refused("discard", {"job": 7, **given}, kit.show())
    assert "Refused (wrong_facts)" in said and "job(job=7)" in said
    wrong = [k for k in ("files", "plus", "minus") if given[k] != SIZE[k]]
    assert all(k in said for k in wrong)


def test_discard_on_a_running_job_is_refused_naming_cancel():
    said = refused("discard", {"job": 8, "files": 0, "plus": 0, "minus": 0}, kit.running())
    assert "Refused (wrong_state)" in said and "still running" in said and "cancel(job=8)" in said


@pytest.mark.parametrize("state", ["landed", "discarded", "undone"])
def test_discard_on_a_change_already_landed_discarded_or_undone_is_refused(state):
    job = kit.show(waiting_on=None, outcome="passed", project_files={"mode": "on", "state": state, "copy": False,
                                                                     "changed": []})
    said = refused("discard", {"job": 7, "files": 0, "plus": 0, "minus": 0}, job)
    assert "Refused (wrong_state)" in said and state in said


def test_discard_on_a_job_with_no_kept_copy_is_refused():
    job = kit.failed(project_files={"mode": "on", "state": "none", "copy": False, "changed": []})
    assert "no kept change" in refused("discard", {"job": 8, "files": 0, "plus": 0, "minus": 0}, job)
    text_only = kit.show(waiting_on=None, outcome="passed", project_files=None)
    assert "no kept change" in refused("discard", {"job": 7, "files": 0, "plus": 0, "minus": 0}, text_only)


@pytest.mark.parametrize("job", [a_run(), a_runs_step(), a_split(), a_versus()])
def test_discard_leaves_a_run_a_split_and_their_pieces_to_the_page(job):
    """MCP brief 2: a run is Discard run (kind run), and a run's step names its run; the rest stay on the page."""
    said = refused("discard", {"job": job["n"], **SIZE}, job)
    wanted = {"auto": 'kind="run"'}.get(job.get("mode"), "run #" if (job.get("piece_of") or {}).get("run") else "on the page")
    assert "Refused (wrong_state)" in said and wanted in said


def test_discard_of_a_plan_without_its_kind_names_reject():
    """MCP brief 2, row 6: a plan is rejected from chat with kind plan (its hash and steps); without the kind, refused."""
    said = refused("discard", {"job": a_plan()["n"], **SIZE}, a_plan())
    assert "Refused (wrong_state)" in said and 'kind="plan"' in said


def test_discard_takes_a_plans_step_as_any_routed_job():
    step = kit.show(plan_step={"plan": PLAN_ID, "n": 5, "step": 2, "team": "route", "text": "x"})
    _answer, started = act("discard", {"job": 7, **SIZE}, step)
    assert started == [["discard", "--json", TID]]


def test_discard_relays_the_routers_own_refusal():
    runs = kit.FakeRuns(lambda args: (2, kit.envelope(2, reason_code="land_refused", message="Refused: a land is running.")))
    answer, _started = act("discard", {"job": 7, **SIZE}, kit.show(), runs=runs)
    assert refusal_of(answer) == "The router refused (land_refused): Refused: a land is running."


# ---------- both ----------

@pytest.mark.parametrize("name,given", [("cancel", {"job": 3}), ("cancel", {"job": OTHER_ID}),
                                        ("discard", {"job": 3, **SIZE})])
def test_a_job_from_another_project_is_refused(name, given):
    said = refused(name, given, kit.elsewhere())
    assert "Refused (other_project)" in said and "tulip" not in said


def test_a_command_still_running_after_the_wait_says_so():
    runs = kit.FakeRuns(running=True)
    answer, started = act("discard", {"job": 7, **SIZE}, kit.show(), runs=runs)
    assert len(started) == 1
    assert text_of(answer) == "Started: the discard of job #7 hasn't finished yet. Call job(job=7) to see how it ended."


def test_both_are_marked_and_both_have_handlers():
    assert {"cancel", "discard"} <= set(ms.HANDLERS)
