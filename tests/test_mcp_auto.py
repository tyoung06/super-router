"""MCP brief 2, row 7, and brief 3, row 11: Auto from chat. `auto_on` starts a night run, `auto --json --source mcp <p>
--on --budget <n> --allowance <n> --attempts <n> --tiers <n> [--usage -- <words>]`, only with the dry run's facts (its
suggestions and the evening check's warnings among them), read right before with `--evening`; `auto_off` stops the running run at its step; `land_run` lands a finished run, or a stopped one
so far with `auto.so_far`'s steps and size, every landing step passed or fixed; Discard run is `discard` with kind run.
A run's step is never acted on. Fakes only."""
import json

import pytest

from router import mcp_server as ms
from router import mcp_tools as mt
from tests import mcp_stdio as kit
from tests.test_mcp_server import call, server

P = kit.PROJECT
RUN = "sr-20261115-130000-aaaa"
DRY = {"plan": {"task_id": kit.PLAN_ID, "n": 12}, "from_step": 1, "to_step": 3, "steps": [1, 2, 3], "budget": 14,
       "used": 0, "first_stop_here": None, "spec_changed": False, "words": "Auto runs steps 1 to 3 of plan #12",
       # MCP brief 3, row 4: the router's suggestions and the evening check
       "suggested": {"budget": 14, "allowance": 2, "attempts": 2, "tiers": 3},
       "allowance_words": "2 calls, about 1 fix attempt",
       "evening": {"tests": {"outcome": "passed"}, "steps": [], "needs": [], "keychain": [], "refusals": [],
                   "warnings": ["on battery: the Mac may sleep (plug it in and leave the lid open)"]}}


def dry(**over):
    doc = dict(DRY)
    doc.update(over)
    return kit.envelope(0, auto=doc, message=doc["words"])


def step(k, state="done", outcome="passed", task=None):
    return {"k": k, "state": state, "attempt": 1, "team": "route", "task_id": task, "n": 20 + k, "status": "done",
            "outcome": outcome, "waiting_on": None, "verdict": outcome, "calls": 2, "covered": True}


def a_run(state="finished", steps=None, so_far=None, **over):
    view = {"plan": {"task_id": kit.PLAN_ID, "n": 12}, "from_step": 1, "state": state,
            "steps": steps if steps is not None else [step(1), step(2), step(3)], "budget": 14, "used": 6,
            "stop": {"code": "stop_here", "why": "stop here before step 3", "step": 3} if state == "stopped" else None,
            "next": None if state == "finished" else 3, "so_far": so_far, "words": "Auto"}
    doc = kit.show(task_id=RUN, n=30, mode="auto", preset=None, status="done" if state != "running" else "sent",
                   waiting_on={"finished": "land", "stopped": "auto", "running": None}[state],
                   check_state="passed" if state == "finished" else None, auto=view,
                   project_files={"mode": "on", "state": "waiting" if state == "finished" else "none", "copy": True,
                                  "changed": [{"path": "bench/units.py", "plus": 40, "minus": 0, "status": "added"},
                                              {"path": "docs/PLAN.md", "plus": 3, "minus": 3, "status": "changed"}]})
    doc.update(over)
    return doc


def _srv(dry_doc=None, shows=None, answer=None, running=False):
    docs = kit.canned()
    docs["reads"][f"auto --json {P} --on --dry-run"] = dry_doc or dry()
    docs["reads"][f"auto --json {P} --on --dry-run --evening"] = dry_doc or dry()
    docs["shows"].update(shows or {})
    runs = kit.FakeRuns(answer=answer, running=running)
    srv, out, seen, notes = server(docs, runs=runs)
    srv.tick, srv.dispatch_wait, srv.action_wait, srv.pause = 0, 0, 0, lambda seconds: None
    return srv, out, runs


def _do(srv, out, name, given, rid=1):
    found = call(srv, out, name, given, rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


WARN = "on battery: the Mac may sleep (plug it in and leave the lid open)"
ON = {"plan": 12, "from_step": 1, "to_step": 3, "budget": 20, "allowance": 3, "attempts": 1, "tiers": 2,
      "suggested_budget": 14, "suggested_allowance": 2, "allowance_words": "2 calls, about 1 fix attempt",
      "suggested_attempts": 2, "warnings": [WARN], "first_stop_here": "none", "spec_changed": False,
      "usage": "41% of the week",
      # MCP cleanup, row 2A: the owner's reply, quoted; 20, 3, 1 and 2 each differ from their suggestion
      "owner_answer": "budget 20, allowance 3, 1 attempt, tiers 2"}


# ---------- auto_on ----------

def test_auto_on_starts_the_run_with_source_mcp_on_the_dry_runs_facts():
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", ON)
    assert not failed, said
    assert runs.started == [["auto", "--json", "--source", "mcp", P, "--on", "--budget", "20", "--allowance", "3",
                             "--attempts", "1", "--tiers", "2", "--usage", "--", "41% of the week"]]
    assert ms.allowed(runs.started[0], P)


def test_auto_on_without_usage_carries_no_usage_flag():
    srv, out, runs = _srv(running=True)
    given = {k: v for k, v in ON.items() if k != "usage"}
    assert not _do(srv, out, "auto_on", given)[0]
    assert runs.started[0][-2:] == ["--tiers", "2"]


@pytest.mark.parametrize("over", [{"attempts": 0}, {"attempts": 6}, {"tiers": 4}, {"tiers": 0}, {"allowance": -1},
                                  {"budget": 0}, {"usage": "x" * 81}])
def test_numbers_outside_their_bounds_are_refused(over):
    srv, out, runs = _srv()
    failed, said = _do(srv, out, "auto_on", dict(ON, **over))
    assert failed and "bad_input" in said and runs.started == []


def test_an_evening_refusal_refuses_the_night_and_nothing_runs():
    refused = dry(evening=dict(DRY["evening"], refusals=[{"code": "cant_run", "words": "the test command can't run "
                                                                                       "(exit 127)"}]))
    srv, out, runs = _srv(refused)
    failed, said = _do(srv, out, "auto_on", ON)
    assert failed and "auto_refused" in said and "exit 127" in said and runs.started == []


def test_a_dry_run_without_its_evening_check_is_refused():
    srv, out, runs = _srv(dry(evening=None))
    failed, said = _do(srv, out, "auto_on", ON)
    assert failed and "no_evening" in said and runs.started == []


@pytest.mark.parametrize("over", [{"plan": 11}, {"from_step": 2}, {"to_step": 2}, {"suggested_budget": 13},
                                  {"suggested_budget": 15}, {"suggested_allowance": 1}, {"suggested_allowance": 3},
                                  {"suggested_attempts": 1}, {"allowance_words": "2 calls"}, {"warnings": []},
                                  {"warnings": [WARN, "x"]}, {"first_stop_here": 2}, {"spec_changed": True}])
def test_each_fact_one_off_is_refused_and_nothing_runs(over):
    srv, out, runs = _srv()
    failed, said = _do(srv, out, "auto_on", dict(ON, **over))
    assert failed and "wrong_facts" in said and runs.started == []


def test_a_stop_here_ahead_is_a_number():
    srv, out, runs = _srv(dry(first_stop_here=3), running=True)
    assert _do(srv, out, "auto_on", ON)[0]
    assert not _do(srv, out, "auto_on", dict(ON, first_stop_here=3), rid=2)[0]


def test_the_routers_auto_refused_comes_back_while_the_plans_run_holds_the_project():
    refused = kit.envelope(2, reason_code="auto_refused", message="Refused: Auto can't start: run #30 is running.")
    srv, out, runs = _srv(dry_doc=refused)
    failed, said = _do(srv, out, "auto_on", ON)
    assert failed and "auto_refused" in said and "run #30" in said and runs.started == []


# ---------- auto_off ----------

def test_auto_off_stops_the_running_run_at_its_step():
    running = a_run("running", steps=[step(1), step(2, "running", None), step(3, "open", None)])
    srv, out, runs = _srv(shows={"30": running, RUN: running})
    assert _do(srv, out, "auto_off", {"job": 30, "step": 3})[0]
    failed, said = _do(srv, out, "auto_off", {"job": 30, "step": 2}, rid=2)
    assert not failed, said
    assert runs.started == [["auto", "--json", "--source", "mcp", P, "--off"]]


def test_auto_off_refuses_a_run_that_isnt_running():
    srv, out, runs = _srv(shows={"30": a_run("stopped")})
    failed, said = _do(srv, out, "auto_off", {"job": 30, "step": 3})
    assert failed and "wrong_state" in said and runs.started == []


# ---------- land_run ----------

def test_a_finished_run_lands_with_its_steps_and_size():
    srv, out, runs = _srv(shows={"30": a_run(), RUN: a_run()})
    failed, said = _do(srv, out, "land_run", {"job": 30, "tier3": 0, "steps": "1-3 of 3", "so_far": False,
                                              "passed": 3, "fixed": 0, "files": 2, "plus": 43, "minus": 3})
    assert not failed, said
    assert runs.started == [["land", "--json", RUN]]


SO_FAR = {"steps": [1, 2], "of": 3, "lands": [1, 2], "files": 3, "plus": 51, "minus": 2, "unchecked": [],
          "snapshot": "as it stands"}


def test_a_stopped_run_lands_so_far_with_so_fars_steps_and_size():
    stopped = a_run("stopped", steps=[step(1), step(2), step(3, "open", None)], so_far=SO_FAR)
    srv, out, runs = _srv(shows={"30": stopped, RUN: stopped})
    failed, said = _do(srv, out, "land_run", {"job": 30, "tier3": 0, "steps": "1-2 of 3", "so_far": True,
                                              "passed": 2, "fixed": 0, "files": 3, "plus": 51, "minus": 2})
    assert not failed, said
    assert runs.started == [["land", "--json", RUN]]


@pytest.mark.parametrize("over", [{"steps": "1-3 of 3"}, {"so_far": False}, {"files": 2}, {"plus": 50}, {"minus": 3},
                                  {"tier3": 1}, {"passed": 1}, {"fixed": 1}])
def test_land_run_so_far_refuses_a_fact_that_isnt_the_routers(over):
    stopped = a_run("stopped", steps=[step(1), step(2), step(3, "open", None)], so_far=SO_FAR)
    srv, out, runs = _srv(shows={"30": stopped})
    given = dict({"job": 30, "tier3": 0, "steps": "1-2 of 3", "so_far": True, "passed": 2, "fixed": 0, "files": 3,
                  "plus": 51, "minus": 2}, **over)
    failed, said = _do(srv, out, "land_run", given)
    assert failed and "wrong_facts" in said and runs.started == []


def test_land_run_refuses_a_running_run_and_a_stopped_one_with_nothing_passed():
    running = a_run("running", steps=[step(1, "running", None)])
    srv, out, runs = _srv(shows={"30": running})
    failed, said = _do(srv, out, "land_run", {"job": 30, "tier3": 0, "steps": "1-1 of 3", "so_far": False,
                                              "passed": 0, "fixed": 0, "files": 0, "plus": 0, "minus": 0})
    assert failed and "wrong_state" in said
    nothing = a_run("stopped", steps=[step(1, "failed", "failed_check")], so_far=None)
    srv, out, runs = _srv(shows={"30": nothing})
    failed, said = _do(srv, out, "land_run", {"job": 30, "tier3": 0, "steps": "1-1 of 3", "so_far": True,
                                              "passed": 0, "fixed": 0, "files": 0, "plus": 0, "minus": 0})
    assert failed and "wrong_state" in said and runs.started == []


def test_land_run_refuses_a_run_whose_landing_step_was_unchecked():
    stopped = a_run("stopped", steps=[step(1, "done", "unchecked")], so_far=dict(SO_FAR, steps=[1, 1], lands=[1],
                                                                                unchecked=[1]))
    srv, out, runs = _srv(shows={"30": stopped})
    failed, said = _do(srv, out, "land_run", {"job": 30, "tier3": 0, "steps": "1-1 of 3", "so_far": True,
                                              "passed": 0, "fixed": 0, "files": 3, "plus": 51, "minus": 2})
    assert failed and "not_checked" in said and runs.started == []


# ---------- Discard run, and a run's step ----------

def test_discard_run_is_discard_with_kind_run_and_its_size():
    srv, out, runs = _srv(shows={"30": a_run("stopped", so_far=SO_FAR), RUN: a_run("stopped", so_far=SO_FAR)})
    failed, said = _do(srv, out, "discard", {"job": 30, "kind": "run", "files": 2, "plus": 43, "minus": 3})
    assert not failed, said
    assert runs.started == [["discard", "--json", RUN]]
    failed, said = _do(srv, out, "discard", {"job": 30, "files": 2, "plus": 43, "minus": 3}, rid=2)
    assert failed and 'kind="run"' in said


def test_discard_run_refuses_a_running_run_and_a_wrong_size():
    srv, out, runs = _srv(shows={"30": a_run("running", steps=[step(1, "running", None)])})
    assert "wrong_state" in _do(srv, out, "discard", {"job": 30, "kind": "run", "files": 2, "plus": 43, "minus": 3})[1]
    srv, out, runs = _srv(shows={"30": a_run()})
    assert "wrong_facts" in _do(srv, out, "discard", {"job": 30, "kind": "run", "files": 1, "plus": 43, "minus": 3})[1]
    assert runs.started == []


def test_every_action_refuses_a_runs_step_naming_the_run():
    a_step = kit.show(n=21, parent=RUN, piece_of={"split": None, "run": RUN, "n": 30, "piece": None, "step": 1,
                                                  "team": "route"})
    srv, out, runs = _srv(shows={"21": a_step})
    for rid, (name, given) in enumerate((("land", {"job": 21, "verdict": "passed", "files": 2, "plus": 46, "minus": 2}),
                        ("discard", {"job": 21, "files": 2, "plus": 46, "minus": 2}), ("cancel", {"job": 21}),
                        ("land_run", {"job": 21, "tier3": 0, "steps": "1-1 of 3", "so_far": False, "passed": 1,
                                      "fixed": 0, "files": 2, "plus": 46, "minus": 2}),
                        ("auto_off", {"job": 21, "step": 1})), 1):
        failed, said = _do(srv, out, name, given, rid=rid)
        assert failed and "wrong_state" in said and "run #30" in said, (name, said)
    assert runs.started == []


def test_the_ledger_keeps_the_runs_facts():
    srv, out, runs = _srv(running=True)
    _do(srv, out, "auto_on", ON)
    line = json.loads(srv.sr.ledger.path.read_text().splitlines()[-1])
    assert line["tool"] == "auto_on" and line["facts"] == {
        "plan": 12, "from_step": 1, "to_step": 3, "budget": 20, "allowance": 3, "attempts": 1, "tiers": 2,
        "suggested_budget": 14, "suggested_allowance": 2, "suggested_attempts": 2, "first_stop_here": "none",
        "spec_changed": False, "usage_given": True, "warnings_count": 1, "numbers_from": "owner_answer",
        "answer": mt.answer_hash(ON["owner_answer"])}
    assert "41%" not in srv.sr.ledger.path.read_text()  # the owner's /usage words never reach the ledger
