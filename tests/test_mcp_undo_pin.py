"""MCP brief 2, row 8: `undo` and `pin`. Undo takes a landed job, plan or run back with `undo --json <id>`, only with its
kind, its land's commit (7 characters) and its size as the router gives them; the router's own refusals come back. A pin
is a passage of a delivered job's result, word for word, sent by `project pin`. Fakes only."""
import json

import pytest

from router import mcp_server as ms
from tests import mcp_stdio as kit
from tests.test_mcp_server import call, server

P = kit.PROJECT
COMMIT = "b9cb88c0123456789abcdef0123456789abcdef0"


def landed(mode="route", **over):
    doc = kit.show(waiting_on=None, outcome="passed", mode=mode, preset="redteam" if mode == "plan" else None,
                   project_files={"mode": "on", "state": "landed", "copy": False, "commit": COMMIT,
                                  "changed": [{"path": "garden/water.py", "plus": 14, "minus": 2, "status": "changed"}]})
    doc.update(over)
    return doc


def _srv(job, answer=None):
    docs = kit.canned()
    docs["shows"].update({"7": job, kit.TID: job})
    runs = kit.FakeRuns(answer=answer)
    srv, out, seen, notes = server(docs, runs=runs)
    srv.tick, srv.action_wait, srv.pause = 0, 0, lambda seconds: None
    return srv, out, runs


def _do(srv, out, name, given, rid=1):
    found = call(srv, out, name, given, rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


UNDO = {"job": 7, "kind": "job", "commit": COMMIT[:7], "files": 1, "plus": 14, "minus": 2}


@pytest.mark.parametrize("mode, kind", [("route", "job"), ("plan", "plan"), ("auto", "run")])
def test_undo_of_each_kind_runs_undo_by_id(mode, kind):
    srv, out, runs = _srv(landed(mode))
    failed, said = _do(srv, out, "undo", dict(UNDO, kind=kind))
    assert not failed, said
    assert runs.started == [["undo", "--json", kit.TID]] and ms.allowed(runs.started[0], P)


@pytest.mark.parametrize("over", [{"commit": "b9cb88d"}, {"files": 2}, {"plus": 13}, {"minus": 3}, {"kind": "plan"},
                                  {"commit": "b9cb88c0"}])
def test_each_fact_one_off_is_refused_and_nothing_runs(over):
    srv, out, runs = _srv(landed())
    failed, said = _do(srv, out, "undo", dict(UNDO, **over))
    assert failed and ("wrong_facts" in said or "wrong_state" in said or "bad_input" in said) and runs.started == []


def test_undo_refused_twice_and_on_a_job_not_landed():
    srv, out, runs = _srv(landed(project_files={"mode": "on", "state": "undone", "commit": COMMIT, "changed": []}))
    failed, said = _do(srv, out, "undo", UNDO)
    assert failed and "wrong_state" in said and "undone" in said
    srv, out, runs = _srv(kit.show())  # waits to land
    assert "wrong_state" in _do(srv, out, "undo", UNDO)[1] and runs.started == []


def test_the_routers_refusal_comes_back():
    refused = kit.envelope(2, reason_code="undo_refused", message="Refused: plan #12's step 1 has ticked; undo it first.")
    srv, out, runs = _srv(landed("plan"), answer=lambda args: (2, refused))
    failed, said = _do(srv, out, "undo", dict(UNDO, kind="plan"))
    assert failed and "undo_refused" in said and "ticked" in said


def test_undo_refuses_a_runs_step_naming_the_run():
    step = landed(parent="sr-20261115-130000-aaaa", piece_of={"split": None, "run": "sr-20261115-130000-aaaa", "n": 30,
                                                              "piece": None, "step": 1, "team": "route"})
    srv, out, runs = _srv(step)
    failed, said = _do(srv, out, "undo", UNDO)
    assert failed and "run #30" in said and runs.started == []


# ---------- pin ----------

RESULT = "Added `remind` to garden/water.py.\n\nIt waters the basil at dawn and the thyme at dusk, never both on one day."


def delivered(**over):
    doc = kit.show(waiting_on=None, outcome="passed", result=RESULT,
                   project_files={"mode": "on", "state": "landed", "commit": COMMIT, "changed": []})
    doc.update(over)
    return doc


def test_a_pin_of_a_passage_runs_project_pin_with_the_passage_as_one_argument():
    srv, out, runs = _srv(delivered())
    passage = "It waters the basil at dawn and the thyme at dusk"
    failed, said = _do(srv, out, "pin", {"job": 7, "text": passage})
    assert not failed, said
    assert runs.started == [["project", "pin", "--json", P, "--task", kit.TID, "--", passage]]
    assert ms.allowed(runs.started[0], P)


@pytest.mark.parametrize("text", ["It waters the basil at dawn and the mint at dusk", "Claude added a reminder",
                                  "It  waters the basil", ""])
def test_a_pin_that_isnt_a_passage_word_for_word_is_refused(text):
    srv, out, runs = _srv(delivered())
    failed, said = _do(srv, out, "pin", {"job": 7, "text": text})
    assert failed and ("not_a_passage" in said or "bad_input" in said) and runs.started == []


def test_a_pin_on_a_running_job_or_one_with_no_result_is_refused():
    srv, out, runs = _srv(kit.running(result=None))
    assert "wrong_state" in _do(srv, out, "pin", {"job": 7, "text": "x"})[1]
    srv, out, runs = _srv(delivered(result=None))
    assert "wrong_state" in _do(srv, out, "pin", {"job": 7, "text": "x"})[1]
    assert runs.started == []


def test_a_pin_past_4000_characters_is_refused():
    long = "w " * 2100
    srv, out, runs = _srv(delivered(result=long))
    failed, said = _do(srv, out, "pin", {"job": 7, "text": long.strip()})
    assert failed and "4,000" in said and runs.started == []


def test_the_ledger_never_holds_the_pin():
    srv, out, runs = _srv(delivered())
    _do(srv, out, "pin", {"job": 7, "text": "It waters the basil at dawn"})
    raw = srv.sr.ledger.path.read_text()
    assert "basil" not in raw and json.loads(raw.splitlines()[-1])["tool"] == "pin"


def test_a_pin_on_a_runs_step_is_refused_naming_the_run():
    """Section 6: every action refuses a run's step (the live check's set-up found pin didn't)."""
    step = delivered(parent="sr-20261115-130000-aaaa", piece_of={"split": None, "run": "sr-20261115-130000-aaaa", "n": 30,
                                                                 "piece": None, "step": 2, "team": "route"})
    srv, out, runs = _srv(step)
    failed, said = _do(srv, out, "pin", {"job": 7, "text": "It waters the basil at dawn"})
    assert failed and "wrong_state" in said and "run #30" in said and runs.started == []
