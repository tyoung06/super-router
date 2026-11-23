"""MCP brief 2, row 5: `plan` and `answer`. `plan` sends `sr plan --json --source mcp --project <p> -- <text>` only
when the router lists Plan as ready, the call count is the router's and `revises` is what the router will do; nothing but
the text and the project rides. `answer` sends `sr plan --answer` with each answer as one argument and its `by`, only for
a plan waiting on its answers, with every question passed back byte for byte. Fakes only."""
import json

import pytest

from router import mcp_server as ms
from router import mcp_tools as mt
from tests import mcp_stdio as kit
from tests.test_mcp_server import call, server

P = kit.PROJECT
PLAN_READY = {"ready": True, "why": None, "calls": 5, "max_calls": 9, "project": True}
QUESTIONS = [{"k": 1, "text": "Which units come first after temperatures?", "guess": "A",
              "options": [{"letter": "A", "text": "Lengths"}, {"letter": "B", "text": "Weights"}]},
             {"k": 2, "text": "How does the converter take its input?", "guess": "A",
              "options": [{"letter": "A", "text": "Command-line arguments"}, {"letter": "B", "text": "A prompt"}]}]


def asking(**over):
    doc = kit.show(task_id=kit.TID2, n=8, mode="plan", preset="redteam", status="returned", waiting_on="answers",
                   outcome=None, check_state=None, result=None, project_files={"mode": "on", "state": "none",
                                                                               "copy": True, "changed": []},
                   questions={"asked": QUESTIONS, "answers": None, "k": 2, "waiting": True, "planning": False},
                   calls=[])
    doc.update(over)
    return doc


def _srv(*, plan=PLAN_READY, current=None, shows=None, answer=None, running=True):
    docs = kit.canned(status=kit.status(plan=plan))
    if current is not None:
        docs["projects"]["projects"][0]["plan"] = current
    docs["shows"].update(shows or {})
    runs = kit.FakeRuns(answer=answer, running=running)
    srv, out, seen, notes = server(docs, runs=runs)
    srv.tick, srv.dispatch_wait, srv.action_wait, srv.pause = 0, 0, 0, lambda seconds: None
    return srv, out, runs


def _do(srv, out, name, given, rid=1):
    found = call(srv, out, name, given, rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


# ---------- plan ----------

def test_plan_sends_the_text_and_the_project_and_nothing_else():
    srv, out, runs = _srv()
    srv.sr.run = kit.canned_run(dict(kit.canned(status=kit.status(plan=PLAN_READY)),
                                     log={"api_version": 1, "tasks": [kit.row(task_id=kit.TID2, n=8, mode="plan",
                                                                              pid=4242)], "next_before": None}))
    failed, said = _do(srv, out, "plan", {"text": "Plan the units --anyway --from x", "calls": 5, "revises": "none"})
    assert not failed, said
    assert runs.started == [["plan", "--json", "--source", "mcp", "--project", P, "--", "Plan the units --anyway --from x"]]
    assert ms.allowed(runs.started[0], P) and "wait(job=8)" in said and srv.run_of("8")[0] == kit.TID2


@pytest.mark.parametrize("given, code", [
    ({"text": "x", "calls": 4, "revises": "none"}, "wrong_calls"),
    ({"text": "x", "calls": 5, "revises": 3}, "wrong_facts"),
    ({"text": "x" * 9501, "calls": 5, "revises": "none"}, "text_too_long"),
    ({"text": "   ", "calls": 5, "revises": "none"}, "bad_input"),
])
def test_plan_refuses_a_fact_that_isnt_the_routers(given, code):
    srv, out, runs = _srv()
    failed, said = _do(srv, out, "plan", given)
    assert failed and code in said and runs.started == []


def test_a_plan_text_of_9500_characters_is_taken_and_9501_refused():
    """MCP cleanup, row 7 (c): the same limit as dispatch's."""
    srv, out, runs = _srv()
    failed, said = _do(srv, out, "plan", {"text": "p" * 9500, "calls": 5, "revises": "none"})
    assert not failed, said
    assert runs.started[-1][-1] == "p" * 9500
    srv, out, runs = _srv()
    failed, said = _do(srv, out, "plan", {"text": "p" * 9501, "calls": 5, "revises": "none"})
    assert failed and "text_too_long" in said and "9,501" in said and "9,500" in said and runs.started == []


def test_plan_refuses_when_the_router_doesnt_list_plan_as_ready():
    srv, out, runs = _srv(plan={"ready": False, "why": "Claude isn't available", "calls": None, "project": True})
    failed, said = _do(srv, out, "plan", {"text": "x", "calls": 5, "revises": "none"})
    assert failed and "bad_team" in said and "Claude isn't available" in said and runs.started == []


def test_revises_is_the_current_plans_number_when_it_has_an_open_step():
    current = {"task_id": kit.PLAN_ID, "n": 12, "done": 1, "total": 3, "next": {"k": 2, "text": "t", "team": "route"}}
    srv, out, runs = _srv(current=current)
    failed, said = _do(srv, out, "plan", {"text": "x", "calls": 5, "revises": "none"})
    assert failed and "wrong_facts" in said and "12" in said
    failed, said = _do(srv, out, "plan", {"text": "x", "calls": 5, "revises": 12}, rid=2)
    assert not failed, said
    done = dict(current, done=3, next=None)
    srv, out, runs = _srv(current=done)
    assert not _do(srv, out, "plan", {"text": "x", "calls": 5, "revises": "none"})[0]


def test_the_routers_plan_refused_comes_back_with_its_code():
    refused = kit.envelope(2, reason_code="plan_refused", message="Refused: a plan needs file mode on herb-garden.")
    srv, out, runs = _srv(answer=lambda args: (2, refused), running=False)
    failed, said = _do(srv, out, "plan", {"text": "x", "calls": 5, "revises": "none"})
    assert failed and "plan_refused" in said and "file mode" in said


# ---------- answer ----------

def _answers(**over):
    found = {"job": 8, "questions": [q["text"] for q in QUESTIONS],
             "answers": [{"k": 1, "pick": "B", "by": "owner"}, {"k": 2, "words": "with flags; rm -rf $(x)",
                                                                  "by": "main_agent"}]}
    found.update(over)
    return found


def test_answer_sends_picks_words_and_by_each_as_one_argument():
    srv, out, runs = _srv(shows={"8": asking(), kit.TID2: asking()})
    failed, said = _do(srv, out, "answer", _answers())
    assert not failed, said
    assert runs.started == [["plan", "--json", "--source", "mcp", "--answer", kit.TID2, "--pick", "1=B", "--other",
                             "2=with flags; rm -rf $(x)", "--by", "1=owner", "--by", "2=main_agent"]]
    assert ms.allowed(runs.started[0], P) and "wait(job=8)" in said
    assert srv.run_of("8")[0] == kit.TID2  # wait watches this server's own run


def test_best_guess_sends_best_guess_alone_and_refuses_answers_with_it():
    srv, out, runs = _srv(shows={"8": asking()})
    failed, said = _do(srv, out, "answer", {"job": 8, "questions": [q["text"] for q in QUESTIONS], "best_guess": True})
    assert not failed, said
    assert runs.started[-1] == ["plan", "--json", "--source", "mcp", "--answer", kit.TID2, "--best-guess"]
    failed, said = _do(srv, out, "answer", _answers(best_guess=True), rid=2)
    assert failed and "bad_input" in said and len(runs.started) == 1


@pytest.mark.parametrize("over, code, word", [
    ({"questions": ["Which units come first after temperatures!", QUESTIONS[1]["text"]]}, "wrong_facts", "question 1"),
    ({"questions": [QUESTIONS[0]["text"]]}, "wrong_facts", "2 questions"),
    ({"answers": [{"k": 1, "pick": "B"}, {"k": 2, "pick": "A", "by": "owner"}]}, "bad_input", "by"),
    ({"answers": [{"k": 1, "pick": "B", "by": "owner"}]}, "bad_input", "question 2"),
    ({"answers": [{"k": 1, "pick": "B", "by": "owner"}, {"k": 1, "pick": "A", "by": "owner"}]}, "bad_input", "twice"),
    ({"answers": [{"k": 1, "pick": "C", "by": "owner"}, {"k": 2, "pick": "A", "by": "owner"}]}, "bad_input", "option"),
    ({"answers": [{"k": 1, "pick": "B", "words": "x", "by": "owner"}, {"k": 2, "pick": "A", "by": "owner"}]},
     "bad_input", "pick or words"),
    ({"answers": [{"k": 1, "pick": "B", "by": "claude"}, {"k": 2, "pick": "A", "by": "owner"}]}, "bad_input", "by"),
    ({"answers": [{"k": 1, "pick": "B", "by": "owner"}, {"k": 2, "words": "", "by": "owner"}]}, "bad_input", "words"),
])
def test_answer_refuses_with_nothing_run(over, code, word):
    srv, out, runs = _srv(shows={"8": asking()})
    failed, said = _do(srv, out, "answer", _answers(**over))
    assert failed and code in said and word in said, said
    assert runs.started == []


def test_answer_refuses_a_plan_that_doesnt_wait_on_answers():
    srv, out, runs = _srv(shows={"8": asking(waiting_on="land", questions=None)})
    failed, said = _do(srv, out, "answer", _answers())
    assert failed and "wrong_state" in said and runs.started == []


def test_the_ledger_keeps_by_and_never_the_words():
    srv, out, runs = _srv(shows={"8": asking()})
    _do(srv, out, "answer", _answers())
    raw = srv.sr.ledger.path.read_text()
    assert "with flags" not in raw and "Which units" not in raw
    line = json.loads(raw.splitlines()[-1])
    assert line["tool"] == "answer" and line["facts"]["by"] == ["owner", "main_agent"]
