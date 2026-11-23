"""MCP brief 1, row 7: `land`, behind its guard. It lands only a routed or team job (a plan's step included) that
waits to land with its check ended passed or fixed, and only when the verdict and the size the call carries are the
router's. An unchecked change is refused here, though `sr land` would take it. There is no "anyway": the tool has no
such input and the request it builds never sets one. A plan and a run stay on the page. The reads are canned, the
commands a stand-in."""
import pytest

from router import mcp_server as ms, mcp_tools as mt
from tests import mcp_stdio as kit
from tests.mcp_stdio import OTHER_ID, PLAN_ID, PROJECT, TID, TID2
from tests.test_mcp_cancel_discard import a_plan, a_run, a_runs_step, a_split, a_versus, act, refused, stopped
from tests.test_mcp_reads import refusal_of, text_of

FACTS = {"verdict": "passed", "files": 2, "plus": 46, "minus": 2}
COMMIT = "4f1c9e2a7b6d5c4e3f2a1b0c9d8e7f6a5b4c3d2e"


def landed(job=None):
    job = job or kit.show()
    return dict(job, waiting_on=None, outcome=job["check_state"],
                project_files=dict(job["project_files"], state="landed", copy=False, commit=COMMIT))


# ---------- what lands ----------

def test_a_passed_change_lands_as_one_commit_and_the_answer_is_its_short_id():
    answer, started = act("land", {"job": 7, **FACTS}, kit.show(), after=landed())
    assert started == [["land", "--json", TID]] and ms.allowed(started[0], PROJECT)
    assert text_of(answer) == "Landed: job #7 is in herb-garden as commit 4f1c9e2 (2 files, +46 -2)."


def test_a_fixed_change_lands_too():
    job = kit.show(check_state="fixed")
    answer, started = act("land", {"job": 7, **FACTS, "verdict": "fixed"}, job, after=landed(job))
    assert started == [["land", "--json", TID]] and "commit 4f1c9e2" in text_of(answer)


def test_a_plans_step_lands_as_any_routed_job():
    step = kit.show(plan_step={"plan": PLAN_ID, "n": 5, "step": 2, "team": "route", "text": "x"})
    _answer, started = act("land", {"job": 7, **FACTS}, step, after=landed(step))
    assert started == [["land", "--json", TID]]


def test_a_team_job_lands():
    job = kit.show(mode="relay", preset="redteam")
    _answer, started = act("land", {"job": 7, **FACTS}, job, after=landed(job))
    assert started == [["land", "--json", TID]]


# ---------- guard 1: it waits to land, and it is a routed or team job ----------

@pytest.mark.parametrize("job,word", [(kit.failed(), "failed its check"), (stopped(), "stopped"),
                                      (kit.failed(check_state="blocked", outcome="blocked"), "blocked"),
                                      (kit.running(), "running"), (kit.floor(), "needs a skill")])
def test_a_job_that_does_not_wait_to_land_is_refused(job, word):
    said = refused("land", {"job": 8, "verdict": "passed", "files": 1, "plus": 9, "minus": 1}, job)
    assert "Refused (wrong_state)" in said and word in said and "doesn't wait to land" in said


def test_a_failed_check_is_never_landed_and_the_refusal_offers_no_way_round():
    said = refused("land", {"job": 8, "verdict": "passed", "files": 1, "plus": 9, "minus": 1}, kit.failed())
    assert "anyway" not in said.lower() and "discard(job=8" in said


@pytest.mark.parametrize("state", ["landed", "discarded", "undone"])
def test_a_change_already_landed_discarded_or_undone_is_refused(state):
    job = kit.show(waiting_on=None, outcome="passed",
                   project_files=dict(kit.show()["project_files"], state=state, copy=False))
    said = refused("land", {"job": 7, **FACTS}, job)
    assert "Refused (wrong_state)" in said and state in said


@pytest.mark.parametrize("job", [a_plan(), a_run(), a_runs_step(), a_split(), a_versus()])
def test_a_plan_a_run_a_split_and_their_pieces_are_refused(job):
    """MCP brief 2: a run's step names its run; a plan is approve's and a run land_run's, never land's."""
    said = refused("land", {"job": job["n"], **FACTS}, job)
    wanted = "run #" if (job.get("piece_of") or {}).get("run") else "on the page"
    assert "Refused (wrong_state)" in said and wanted in said


# ---------- guard 2: its check ended passed or fixed ----------

@pytest.mark.parametrize("check_state", ["unchecked", "not_needed", None])
def test_an_unchecked_change_is_refused_here_though_sr_land_would_take_it(check_state):
    job = kit.show(check_state=check_state, checker=None)
    for verdict in ("passed", "fixed"):
        said = refused("land", {"job": 7, **FACTS, "verdict": verdict}, job)
        assert "Refused (not_checked)" in said and "passed or fixed" in said and "on the page" in said


# ---------- guard 3: the facts the call carries are the router's ----------

@pytest.mark.parametrize("given", [{"verdict": "fixed"}, {"files": 1}, {"files": 3}, {"plus": 47}, {"plus": 0},
                                   {"minus": 0}, {"minus": 3}, {"verdict": "fixed", "files": 9, "plus": 9, "minus": 9}])
def test_each_fact_one_off_is_refused(given):
    said = refused("land", {"job": 7, **FACTS, **given}, kit.show())
    assert "Refused (wrong_facts)" in said and "job(job=7)" in said
    assert all(k in said for k in given)


def test_a_fixed_job_called_passed_is_refused():
    said = refused("land", {"job": 7, **FACTS}, kit.show(check_state="fixed"))
    assert "Refused (wrong_facts)" in said and "verdict" in said


def test_the_guards_run_in_order():
    wrong = {"job": 8, "verdict": "fixed", "files": 9, "plus": 9, "minus": 9}
    assert "wrong_state" in refused("land", wrong, kit.failed())                        # 1 before 2 and 3
    unchecked = kit.show(check_state="unchecked")
    assert "not_checked" in refused("land", {**wrong, "job": 7}, unchecked)             # 2 before 3


# ---------- never anyway ----------

def test_land_has_no_anyway_input_and_an_anyway_passed_in_is_refused():
    tool = next(t for t in mt.listing() if t["name"] == "land")
    assert "anyway" not in tool["inputSchema"]["properties"]
    for extra in ({"anyway": True}, {"anyway": False}, {"force": True}, {"--anyway": True}):
        said = refused("land", {"job": 7, **FACTS, **extra}, kit.show())
        assert "Refused (bad_input)" in said


@pytest.mark.parametrize("job_word", ["--anyway", "7 --anyway", f"{TID} --anyway", "-7"])
def test_an_anyway_can_not_ride_in_as_the_job(job_word):
    assert "Refused (bad_input)" in refused("land", {"job": job_word, **FACTS}, kit.show())


def test_no_command_land_starts_ever_holds_anyway():
    seen = []
    for job, given in ((kit.show(), FACTS), (kit.show(check_state="fixed"), {**FACTS, "verdict": "fixed"}),
                       (kit.failed(), {"verdict": "passed", "files": 1, "plus": 9, "minus": 1}),
                       (kit.show(check_state="unchecked"), FACTS)):
        _answer, started = act("land", {"job": job["n"], **given}, job)
        seen += started
    assert seen == [["land", "--json", TID], ["land", "--json", TID]]
    assert not any("--anyway" in args for args in seen)


# ---------- the router's own word ----------

@pytest.mark.parametrize("code", ["land_refused", "wrong_state", "project_unknown", "state_changed"])
def test_sr_lands_own_refusal_comes_back_with_its_code(code):
    runs = kit.FakeRuns(lambda args: (2, kit.envelope(2, reason_code=code, message="Refused: SPEC.md was changed.")))
    answer, started = act("land", {"job": 7, **FACTS}, kit.show(), runs=runs)
    assert refusal_of(answer) == f"The router refused ({code}): Refused: SPEC.md was changed."
    assert started == [["land", "--json", TID]]


def test_a_land_that_ended_without_a_commit_on_record_says_what_the_router_said():
    runs = kit.FakeRuns(lambda args: (0, kit.envelope(0, task_id=TID, n=7, message="landed #7")))
    answer, _started = act("land", {"job": 7, **FACTS}, kit.show(), runs=runs)  # `show` still reads waiting
    assert text_of(answer) == "The land of job #7 ended (exit 0). Its state now: waiting to land. Call job(job=7)."


@pytest.mark.parametrize("given", [{"job": 3, **FACTS}, {"job": OTHER_ID, **FACTS}])
def test_a_job_from_another_project_is_refused(given):
    said = refused("land", given, kit.elsewhere())
    assert "Refused (other_project)" in said and "tulip" not in said


def test_land_is_marked_and_has_its_handler():
    assert "land" in ms.HANDLERS and "land" in mt.MARKED
    assert sorted(ms.HANDLERS) == sorted(mt.NAMES)  # MCP brief 2, row 9: every tool is built
