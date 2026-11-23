"""MCP brief 1, row 5: `dispatch`. Its guards, each a refusal with nothing run (the team, the team's call count, the
text's length, a plan's step); the one command it builds through the page's own builder; and how it answers: with the
job once the router has made its row (matched by the run's process id), with the router's own refusal, or "started, no
job yet". The reads are canned and the commands are a stand-in or tests/fake_sr.py: no router, no model."""
import json
import time

import pytest

from router import mcp_server as ms, mcp_tools as mt
from tests import mcp_stdio as kit
from tests.mcp_stdio import PLAN_ID, PROJECT, TID2
from tests.test_mcp_reads import MARKS, refusal_of, text_of
from tests.test_mcp_server import call, server

SEND = ["--json", "--source", "mcp", "--project", PROJECT]
STEP_TEXT = "Add a frost warning to the herb bed."


def with_plan(k=3, team="redteam", text=STEP_TEXT, **docs):
    found = kit.canned(**docs)
    found["projects"]["projects"][0]["plan"] = {"task_id": PLAN_ID, "n": 5, "done": k - 1, "total": 6,
                                                "next": {"k": k, "text": text, "team": team}}
    return found


def sent(given, docs=None, runs=None):
    """One dispatch call: (the answer, the commands started, the reads run)."""
    runs = runs or kit.FakeRuns()
    srv, out, seen, _n = server(docs, runs=runs)
    srv.tick, srv.dispatch_wait = 0, 0
    return call(srv, out, "dispatch", given), runs.started, seen


# ---------- the command it builds ----------

@pytest.mark.parametrize("team,calls,head", [("route", 2, ["route"]), ("research-build", 3, ["relay", "research-build"]),
                                             ("collab", 4, ["relay", "collab"]), ("redteam", 5, ["relay", "redteam"])])
def test_the_command_for_each_team_is_the_builders_own_from_source_mcp(team, calls, head):
    text = 'Water the basil at dawn. He said "hi" & `ls` $HOME --anyway --skill code'
    answer, started, _seen = sent({"team": team, "text": text, "calls": calls})
    assert started == [[*head, *SEND, "--", text]]
    assert ms.allowed(started[0], PROJECT) and "Sent: job #8" in text_of(answer)


def test_the_command_for_a_step_carries_the_plan_and_the_steps_number():
    answer, started, seen = sent({"team": "redteam", "text": STEP_TEXT, "calls": 5, "step": 3}, with_plan())
    assert started == [["relay", "redteam", *SEND, "--step", f"{PLAN_ID}:3", "--", STEP_TEXT]]
    assert ["project", "list", "--json"] in seen and "Sent: job #8" in text_of(answer)


def test_a_route_step_goes_on_route():
    _answer, started, _seen = sent({"team": "route", "text": STEP_TEXT, "calls": 2, "step": 1},
                                   with_plan(k=1, team="route"))
    assert started == [["route", *SEND, "--step", f"{PLAN_ID}:1", "--", STEP_TEXT]]


# ---------- the guards, each with nothing run ----------

def refused(given, docs=None):
    answer, started, _seen = sent(given, docs)
    assert started == []
    said = refusal_of(answer)
    assert said.endswith("Nothing ran.")
    return said


@pytest.mark.parametrize("team", ["versus", "vote", "split", "plan", "auto", "Route", "", "route --anyway"])
def test_a_team_that_is_not_one_of_the_four_is_refused(team):
    said = refused({"team": team, "text": "x", "calls": 2})
    assert "Refused (bad_team)" in said and "route, research-build, collab, redteam" in said


def test_a_team_the_router_says_cannot_run_now_is_refused_with_why():
    found = kit.canned()
    found["status"]["split"]["teams"][1].update(ready=False, why="ChatGPT isn't signed in")
    said = refused({"team": "research-build", "text": "x", "calls": 3}, found)
    assert "Refused (bad_team)" in said and "ChatGPT isn't signed in" in said


@pytest.mark.parametrize("team,calls,real", [("route", 1, 2), ("route", 4, 2), ("research-build", 2, 3),
                                             ("collab", 5, 4), ("redteam", 4, 5), ("redteam", 7, 5)])
def test_a_call_count_that_is_not_the_routers_is_refused(team, calls, real):
    said = refused({"team": team, "text": "x", "calls": calls})
    assert "Refused (wrong_calls)" in said and f"the router's count for {team} is {real}" in said


def test_the_count_is_read_from_the_routers_status_not_from_a_list_in_the_code():
    found = kit.canned()
    found["status"]["split"]["teams"][4].update(calls=4, max_calls=6)  # one attacker today
    answer, started, _seen = sent({"team": "redteam", "text": "x", "calls": 4}, found)
    assert len(started) == 1 and "4 calls typical (6 at most)" in text_of(answer)
    assert "wrong_calls" in refused({"team": "redteam", "text": "x", "calls": 5}, found)


def test_a_text_longer_than_a_part_is_refused():
    """MCP cleanup, row 7 (c): a job's text is at most 9,500 characters, as a part is (brief 2's measured figure)."""
    assert mt.TEXT_MAX == mt.PART_MAX == 9500
    answer, started, _seen = sent({"team": "route", "text": "w" * 9500, "calls": 2})
    assert len(started) == 1 and started[0][-1] == "w" * 9500
    said = refused({"team": "route", "text": "w" * 9501, "calls": 2})
    assert "Refused (text_too_long)" in said and "9,501" in said and "9,500" in said and "4,000" not in said


@pytest.mark.parametrize("text", ["", "   \n  "])
def test_an_empty_text_is_refused(text):
    assert "Refused (bad_input)" in refused({"team": "route", "text": text, "calls": 2})


def test_a_text_no_command_line_can_carry_is_refused_by_the_builder():
    assert "Refused (bad_input)" in refused({"team": "route", "text": "water\x00the basil", "calls": 2})


def test_a_step_when_there_is_no_plan_or_no_open_step_is_refused():
    assert "Refused (bad_step)" in refused({"team": "route", "text": "x", "calls": 2, "step": 1})
    done = with_plan()
    done["projects"]["projects"][0]["plan"]["next"] = None
    assert "Refused (bad_step)" in refused({"team": "redteam", "text": STEP_TEXT, "calls": 5, "step": 3}, done)


@pytest.mark.parametrize("step", [1, 2, 4, 6])
def test_a_step_that_is_not_the_first_open_one_is_refused(step):
    said = refused({"team": "redteam", "text": STEP_TEXT, "calls": 5, "step": step}, with_plan())
    assert "Refused (bad_step)" in said and "the first open step is step 3" in said


@pytest.mark.parametrize("text", [STEP_TEXT[:-1], STEP_TEXT + " ", STEP_TEXT.replace("frost", "Frost"),
                                  STEP_TEXT + "\n", " " + STEP_TEXT])
def test_a_steps_text_one_character_off_is_refused(text):
    said = refused({"team": "redteam", "text": text, "calls": 5, "step": 3}, with_plan())
    assert "Refused (bad_step)" in said and "isn't that step's, byte for byte" in said
    assert STEP_TEXT not in said  # the refusal never hands the planner's words back as the server's own


def test_a_steps_team_that_is_not_the_steps_own_is_refused():
    said = refused({"team": "route", "text": STEP_TEXT, "calls": 2, "step": 3}, with_plan())
    assert "Refused (bad_step)" in said and "its team is redteam" in said


def test_the_guards_run_in_the_briefs_order():
    both = {"team": "versus", "text": "w" * (mt.TEXT_MAX + 1), "calls": 99, "step": 9}
    assert "bad_team" in refused(both)
    assert "wrong_calls" in refused({**both, "team": "route"})
    assert "text_too_long" in refused({**both, "team": "route", "calls": 2})
    assert "bad_step" in refused({"team": "route", "text": "x", "calls": 2, "step": 9}, with_plan())


def test_dispatch_has_no_way_to_carry_anything_else():
    for extra in ("skill", "file", "web", "from", "chat", "slots", "model", "idea", "playbook", "connector", "project",
                  "no_files", "anyway"):
        said = refused({"team": "route", "text": "x", "calls": 2, extra: "x"})
        assert "Refused (bad_input)" in said and extra in said


def test_a_project_that_left_the_registry_is_refused():
    found = kit.canned()
    found["status"]["projects"] = [p for p in found["status"]["projects"] if p["name"] != PROJECT]
    assert "Refused (other_project)" in refused({"team": "route", "text": "x", "calls": 2}, found)


# ---------- how it answers ----------

def test_the_job_is_found_by_the_runs_process_id_while_the_command_still_runs():
    found = kit.canned()
    mine = {k: v for k, v in kit.running(pid=4242).items() if k not in ("calls", "result")}
    found["log"]["tasks"] = [kit.row(pid=None), mine, kit.row(task_id=kit.OTHER_ID, n=3, pid=999)]
    runs = kit.FakeRuns(running=True)
    answer, started, seen = sent({"team": "route", "text": "Water the basil.", "calls": 2}, found, runs)
    text = text_of(answer)
    assert text == (f"Sent: job #8 ({TID2}), route on herb-garden, 2 calls typical (4 at most). It is running.\n"
                    "Call wait(job=8) once, then stop: it returns when the job ends or needs the owner.")
    assert ["log", "--json", "--limit", "20", "--project", PROJECT] in seen and len(started) == 1


def test_the_server_remembers_which_run_made_which_job():
    found = kit.canned()
    found["log"]["tasks"] = [{k: v for k, v in kit.running(pid=4242).items() if k not in ("calls", "result")}]
    runs = kit.FakeRuns(running=True)
    srv, out, _seen, _n = server(found, runs=runs)
    srv.tick, srv.dispatch_wait = 0, 0
    call(srv, out, "dispatch", {"team": "route", "text": "x", "calls": 2})
    assert srv.started == {TID2: "run-1"}


def test_a_run_that_ended_at_once_answers_with_its_job_and_state():
    runs = kit.FakeRuns(lambda args: (3, kit.envelope(3, task_id=TID2, n=8, status="returned", waiting_on="needs_label",
                                                      reason_code="needs_label", message="Jev: under the floor")))
    answer, _started, _seen = sent({"team": "route", "text": "x", "calls": 2}, runs=runs)
    text = text_of(answer)
    assert f"Sent: job #8 ({TID2}), route on herb-garden" in text and "It ended already: needs a skill." in text
    assert "Call job(job=8)" in text and "wait(" not in text


@pytest.mark.parametrize("code", ["project_busy", "notes_invalid", "bad_step", "spec_refused", "setup"])
def test_the_routers_own_refusal_is_relayed_with_its_code(code):
    runs = kit.FakeRuns(lambda args: (2, kit.envelope(2, reason_code=code,
                                                      message="Refused: #7 waits to land. Nothing was logged or sent.")))
    answer, started, _seen = sent({"team": "route", "text": "x", "calls": 2}, runs=runs)
    said = refusal_of(answer)
    assert said == f"The router refused ({code}): Refused: #7 waits to land. Nothing was logged or sent."
    assert len(started) == 1  # the command ran, and the router itself said no


def test_a_command_that_died_without_an_envelope_says_so():
    runs = kit.FakeRuns(lambda args: (1, None))
    said = refusal_of(sent({"team": "route", "text": "x", "calls": 2}, runs=runs)[0])
    assert "The router refused (no_answer)" in said and "exit 1" in said


def test_no_row_after_the_wait_is_started_no_job_yet():
    runs = kit.FakeRuns(running=True)
    srv, out, seen, _n = server(runs=runs)  # the canned log holds no row with the run's pid
    ticks = iter(range(0, 1000, 10))
    srv.tick, srv.dispatch_wait, srv.clock = 0, 30, lambda: next(ticks)
    text = text_of(call(srv, out, "dispatch", {"team": "route", "text": "x", "calls": 2}))
    assert text.startswith("Started, no job yet") and "jobs()" in text
    assert 2 <= seen.count(["log", "--json", "--limit", "20", "--project", PROJECT]) <= 5  # it looked, then gave up


def test_dispatch_drops_the_kept_status_so_the_next_read_is_fresh():
    srv, out, seen, _n = server()
    srv.tick, srv.dispatch_wait = 0, 0
    call(srv, out, "status", rid=1)
    call(srv, out, "dispatch", {"team": "route", "text": "x", "calls": 2}, rid=2)
    call(srv, out, "status", rid=3)
    assert seen.count(["status", "--json"]) == 2


# ---------- over real pipes: the command outlives the session ----------

def test_the_servers_input_closing_ends_it_and_leaves_a_started_command_running(tmp_path):
    client = kit.Client(tmp_path, env={"FAKE_SR_SLEEP": "2"})
    client.hello()
    client.ask("tools/call", {"name": "dispatch", "arguments": {"team": "route", "text": "Water the basil.", "calls": 2}})
    end = time.monotonic() + 10
    while not any(a[:1] == ["status"] for a in client.argvs()) and time.monotonic() < end:
        time.sleep(0.05)  # the server has read the status, so the command starts next
    time.sleep(0.5)
    began = time.monotonic()
    assert client.close() == 0 and time.monotonic() - began < 1.5  # the server ended while the command still slept
    assert not any(a[:1] == ["route"] for a in client.argvs())
    end = time.monotonic() + 10
    while not any(a[:1] == ["route"] for a in client.argvs()) and time.monotonic() < end:
        time.sleep(0.1)
    routes = [a for a in client.argvs() if a[:1] == ["route"]]
    assert routes == [["route", *SEND, "--", "Water the basil."]]  # it ran on, in its own session, and finished


def test_over_real_pipes_a_dispatch_answers_with_the_fake_commands_job(tmp_path):
    client = kit.Client(tmp_path, env={"FAKE_SR_TASK": TID2})
    try:
        client.hello()
        answer = client.call("dispatch", {"team": "collab", "text": "Plan the herb bed.", "calls": 4}, seconds=20)
        assert f"({TID2})" in answer["result"]["content"][0]["text"] and answer["result"]["isError"] is False
        refused = client.call("dispatch", {"team": "versus", "text": "x", "calls": 4})
        assert "bad_team" in refused["result"]["content"][0]["text"]
    finally:
        client.close()
    started = [a for a in client.argvs() if a[:1] in (["route"], ["relay"])]
    assert started == [["relay", "collab", *SEND, "--", "Plan the herb bed."]]
    assert 'start ["relay", "collab", "--json", "--source", "mcp", "--project", "herb-garden", "--", ' \
           '"<text, 18 characters>"]' in client.stderr()
