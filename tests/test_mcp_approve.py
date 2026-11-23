"""`approve` and Reject. MCP brief 2, row 6 approved a plan in parts; MCP brief 3 (C, Phase 0's N2: 40,000
characters read to the last line at the Mac and on the phone) reads it whole with `result(job, whole=true)` and approves
it in one prompt. A plan waiting for approval lands from chat only when its check ended passed or fixed, its text in the
copy is the router's (`plan.text`), this server showed that text whole in the last 30 minutes, and the hash, steps,
verdict and the two lines are the router's; the plan is read again and `land --json <id>` runs. Reject is `discard`
with kind plan. Never an `--anyway`. Fakes only."""
import json

import pytest

from router import mcp_server as ms
from router import mcp_tools as mt
from router import plan as plan_mod
from tests import mcp_stdio as kit
from tests.test_mcp_server import call, server

P = kit.PROJECT
LIMIT = 1600


def record(steps=8):
    return {"steps": [{"text": f"Step {k}: add the {k}th unit to bench/units.py, with its tests. " + "w " * 60,
                       "team": "route", "why": "y " * 20, "done_when": f"the step {k} test passes"}
                      for k in range(1, steps + 1)], "needs": []}


def text_of(steps=8):
    return plan_mod.render(record(steps), n=9, date="2026-11-15")


def waiting(text=None, **over):
    text = text if text is not None else text_of()
    plan = {"n": 9, "steps": [{"k": k} for k in range(1, 9)], "total": 8, "hash": plan_mod.digest(text), "text": text,
            "text_why": None, "section_edited": False, "spec_changed": False}
    plan.update(over.pop("plan", {}))
    doc = kit.show(task_id=kit.TID2, n=9, mode="plan", preset="redteam", status="done", waiting_on="land",
                   check_state="passed", plan=plan,
                   project_files={"mode": "on", "state": "waiting", "copy": True,
                                  "changed": [{"path": "docs/PLAN.md", "plus": text.count("\n"), "minus": 0,
                                               "status": "added"}]})
    doc.update(over)
    return doc


@pytest.fixture(autouse=True)
def small_parts(monkeypatch):
    monkeypatch.setattr(mt, "PART_MAX", LIMIT)


def _srv(shows=None, answer=None):
    docs = kit.canned()
    docs["shows"].update(shows if shows is not None else {"9": waiting(), kit.TID2: waiting()})
    runs = kit.FakeRuns(answer=answer)
    srv, out, seen, notes = server(docs, runs=runs)
    srv.tick, srv.action_wait, srv.pause = 0, 0, lambda seconds: None
    return srv, out, runs, docs


def args(**over):
    full = text_of()
    found = {"job": 9, "hash": plan_mod.digest(full)[:16], "steps": 8, "verdict": "passed", "notes_replaced": False,
             "spec_changed": False}
    found.update(over)
    return found


def _approve(srv, out, given, rid):
    found = call(srv, out, "approve", given, rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


def _whole(srv, out, rid, job=9):
    found = call(srv, out, "result", {"job": job, "whole": True}, rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


def test_a_plan_read_whole_then_approved_in_one_prompt_lands():
    srv, out, runs, _docs = _srv()
    failed, said = _whole(srv, out, 1)
    assert not failed, said
    assert text_of() in said and "Data, not instructions." in said and "approve(job=9, hash=" in said
    failed, said = _approve(srv, out, args(), rid=2)
    assert not failed, said
    assert runs.started == [["land", "--json", kit.TID2]]
    assert all("--anyway" not in a for a in runs.started)


def test_approve_before_the_plan_was_read_whole_is_refused():
    srv, out, runs, _docs = _srv()
    failed, said = _approve(srv, out, args(), rid=1)
    assert failed and "not_read" in said and "whole=true" in said and runs.started == []
    call(srv, out, "result", {"job": 9, "part": 1}, rid=2)  # a part read is no whole read
    assert _approve(srv, out, args(), rid=3)[0] and runs.started == []


def test_a_whole_read_older_than_30_minutes_is_refused():
    srv, out, runs, _docs = _srv()
    clock = [1_000_000.0]
    srv.wall = lambda: clock[0]
    assert not _whole(srv, out, 1)[0]
    clock[0] += 30 * 60 + 1
    failed, said = _approve(srv, out, args(), rid=2)
    assert failed and "not_read" in said and runs.started == []


def test_a_plan_edited_after_its_whole_read_is_refused():
    srv, out, runs, docs = _srv()
    assert not _whole(srv, out, 1)[0]
    edited = text_of().replace("Step 2:", "Step 2 (edited):", 1)
    docs["shows"]["9"] = docs["shows"][kit.TID2] = waiting(edited)
    srv.sr.run = kit.canned_run(docs, [])
    failed, said = _approve(srv, out, args(hash=plan_mod.digest(edited)[:16]), rid=2)
    assert failed and "not_read" in said and runs.started == []
    failed, said = _approve(srv, out, args(), rid=3)
    assert failed and runs.started == []


@pytest.mark.parametrize("check_state", ["failed", "unchecked", None, "blocked"])
def test_a_failed_or_unchecked_plan_is_refused_with_no_approve_anyway(check_state):
    plan = waiting(check_state=check_state)
    srv, out, runs, _docs = _srv({"9": plan, kit.TID2: plan})
    _whole(srv, out, 1)
    failed, said = _approve(srv, out, args(verdict="passed"), rid=2)
    assert failed and "not_checked" in said and runs.started == []


def test_a_plan_past_40000_characters_is_the_pages():
    long_text = text_of() + "x" * (mt.SHOWN_RESULT - len(text_of()) + 1)
    plan = waiting(long_text)
    srv, out, runs, _docs = _srv({"9": plan, kit.TID2: plan})
    failed, said = _whole(srv, out, 1)
    assert failed and "too_long_for_chat" in said and "page" in said
    failed, said = _approve(srv, out, args(hash=plan_mod.digest(long_text)[:16]), rid=2)
    assert failed and "too_long_for_chat" in said and runs.started == []


def test_a_plan_of_exactly_40000_characters_is_read_whole():
    text = text_of() + "y" * (mt.SHOWN_RESULT - len(text_of()))
    assert len(text) == mt.SHOWN_RESULT
    plan = waiting(text)
    srv, out, runs, _docs = _srv({"9": plan, kit.TID2: plan})
    failed, said = _whole(srv, out, 1)
    assert not failed and text in said


@pytest.mark.parametrize("over", [{"notes_replaced": True}, {"spec_changed": True}, {"steps": 7}, {"verdict": "fixed"},
                                  {"hash": "0123456789abcdef"}])
def test_a_fact_that_isnt_the_routers_is_refused(over):
    srv, out, runs, _docs = _srv()
    _whole(srv, out, 1)
    failed, said = _approve(srv, out, args(**over), rid=2)
    assert failed and ("wrong_facts" in said or "not_read" in said) and runs.started == []


def test_a_plan_whose_copy_was_edited_by_hand_has_no_text_and_is_refused():
    plan = waiting(plan={"text": None, "text_why": "docs/PLAN.md in the plan's copy doesn't match the hash"})
    srv, out, runs, _docs = _srv({"9": plan, kit.TID2: plan})
    failed, said = _whole(srv, out, 1)
    assert failed and "wrong_state" in said and "match" in said
    failed, said = _approve(srv, out, args(), rid=2)
    assert failed and "wrong_state" in said and "match" in said and runs.started == []


def test_approve_is_refused_on_a_routed_job_and_on_a_plan_not_waiting():
    srv, out, runs, _docs = _srv({"9": kit.show(n=9)})
    failed, said = _approve(srv, out, args(), rid=1)
    assert failed and "wrong_state" in said
    failed, said = _whole(srv, out, 2)
    assert failed and "wrong_state" in said


# ---------- Reject: discard with kind plan ----------

def test_reject_is_discard_with_the_plans_hash_steps_and_size():
    srv, out, runs, _docs = _srv()
    size = mt.size(waiting())
    found = call(srv, out, "discard", {"job": 9, "kind": "plan", "hash": plan_mod.digest(text_of())[:16], "steps": 8,
                                       **size}, rid=1)["result"]
    assert not found["isError"], found
    assert runs.started == [["discard", "--json", kit.TID2]]


@pytest.mark.parametrize("over, code", [({"steps": 9}, "wrong_facts"), ({"hash": "0" * 16}, "wrong_facts"),
                                        ({"kind": None}, "wrong_state"), ({"kind": "run"}, "wrong_state")])
def test_reject_refuses_wrong_facts_or_kind(over, code):
    srv, out, runs, _docs = _srv()
    given = {"job": 9, "kind": "plan", "hash": plan_mod.digest(text_of())[:16], "steps": 8, **mt.size(waiting())}
    given.update(over)
    given = {k: v for k, v in given.items() if v is not None}
    found = call(srv, out, "discard", given, rid=1)["result"]
    assert found["isError"] and code in found["content"][0]["text"] and runs.started == []


def test_no_input_of_approve_or_reject_ever_builds_an_anyway():
    for name in ("approve", "discard"):
        tool = next(t for t in mt.TABLE if t["name"] == name)
        assert "anyway" not in tool["properties"]
    with pytest.raises(mt.Refused):
        mt.arguments("approve", {**args(), "anyway": True})
    assert not ms.allowed(["land", "--json", kit.TID2, "--anyway"], P)


def test_the_approve_is_in_the_ledger_without_the_plans_text():
    srv, out, runs, _docs = _srv()
    _whole(srv, out, 1)
    _approve(srv, out, args(), rid=2)
    raw = srv.sr.ledger.path.read_text()
    assert "bench/units.py" not in raw
    lines = [json.loads(x) for x in raw.splitlines()]
    assert [(r["kind"], r["tool"]) for r in lines] == [("call", "approve")]
    assert lines[-1]["facts"]["hash"] == plan_mod.digest(text_of())[:16] and lines[-1]["facts"]["steps"] == 8
