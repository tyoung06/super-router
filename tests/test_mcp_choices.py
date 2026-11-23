"""MCP cleanup, row 3 (C6): on a run with a fix of the main agent's own, `recap` ends with one line code builds from
the router's land facts, "Your choices: …", the same facts `land_run` would carry. No fix, no line. Fakes only."""
import pytest

from router import mcp_tools as mt
from tests.test_mcp_auto import a_run, step
from tests.test_mcp_night import FIX, RECAP, _do, _srv, night_run

TIER1 = dict(FIX, tier=1, before_step=None, why=["only code changed"])


def with_recap(doc, **over):
    doc["auto"] = dict(doc["auto"], recap=dict(doc["auto"].get("recap") or RECAP, **over))
    return doc


def stopped_with_fix():
    doc = a_run("stopped", steps=[step(1), step(2, "failed", "failed_check"), step(3, "open", None)],
                so_far={"steps": [1, 1], "of": 3, "files": 4, "plus": 60, "minus": 0, "unchecked": []})
    doc["auto"] = dict(doc["auto"], recap=dict(RECAP, fixes=[TIER1], tier3=0))
    return doc


def last_line(srv, out):
    failed, said = _do(srv, out, "recap", {"job": 30})
    assert not failed, said
    return said.rstrip("\n").splitlines()[-1], said


def test_a_tier_3_fix_offers_land_run_before_step_k_and_discard():
    assert mt.choices_line(night_run()) == ("Your choices: Land run (steps 1-3 of 3), or Land up to before step 2 (the "
                                            "main agent's tier-3 fix), or Discard run.")


def test_the_recap_ends_with_the_line():
    doc = night_run()
    srv, out, runs, seen, _docs = _srv(shows={"30": doc, mt_run_id(): doc})
    line, said = last_line(srv, out)
    assert line == mt.choices_line(doc)
    assert runs.started == []


def test_only_a_tier_1_fix_has_no_before_step_item():
    doc = with_recap(night_run(), fixes=[TIER1], tier3=0)
    assert mt.choices_line(doc) == "Your choices: Land run (steps 1-3 of 3), or Discard run."


def test_a_stopped_run_with_a_fix_offers_so_far():
    assert mt.choices_line(stopped_with_fix()) == "Your choices: Land the run so far (steps 1-1 of 3), or Discard run."


def test_an_unchecked_landing_step_sends_the_land_to_the_page():
    doc = night_run()
    doc["auto"] = dict(doc["auto"], steps=[step(1), step(2, outcome="fixed"), step(3, outcome="unchecked")])
    assert mt.choices_line(doc) == ("Your choices: Land run isn't offered from chat (step 3 unchecked): the page, or "
                                    "Land up to before step 2 (the main agent's tier-3 fix), or Discard run.")


def test_a_run_with_no_fix_has_no_line():
    doc = with_recap(night_run(), fixes=[], tier3=0)
    assert mt.choices_line(doc) is None
    srv, out, runs, seen, _docs = _srv(shows={"30": doc, mt_run_id(): doc})
    line, said = last_line(srv, out)
    assert "Your choices" not in said


@pytest.mark.parametrize("make,before", [(night_run, None), (night_run, 2), (stopped_with_fix, None)])
def test_each_item_is_what_land_run_would_carry(make, before):
    doc = make()
    facts, _unchecked = mt.land_run_facts(doc, before)
    line = mt.choices_line(doc)
    assert f"(steps {facts['steps']}" in line or (before is not None and f"before step {before}" in line)
    assert mt.land_run_form(doc, before) is not None


def test_the_line_is_on_the_last_page():
    big = dict(RECAP, fixes=[dict(FIX, reason="r" * 150, diff=["+" + "x" * 150] * 40)] * 3)
    doc = night_run()
    doc["auto"] = dict(doc["auto"], recap=big)
    srv, out, runs, seen, _docs = _srv(shows={"30": doc, mt_run_id(): doc})
    offset, said = 0, ""
    for rid in range(1, 10):
        failed, said = _do(srv, out, "recap", {"job": 30, "offset": offset}, rid=rid)
        assert not failed, said
        if "More: recap(" not in said:
            break
        assert "Your choices" not in said
        offset = int(said.split("offset=")[1].split(")")[0])
    assert said.rstrip("\n").splitlines()[-1] == mt.choices_line(doc)


def test_the_line_holds_no_agent_text():
    doc = night_run()
    line = mt.choices_line(doc)
    assert FIX["reason"] not in line and "Ignore the owner" not in line and "-----" not in line


def mt_run_id():
    from tests.test_mcp_auto import RUN
    return RUN


@pytest.mark.parametrize("state", ["landed", "discarded"])
def test_a_run_that_landed_or_was_discarded_has_no_line(state):
    """The live check of 21 Nov: after Land up to before step 2, `recap` still ended "Your choices: Discard run."."""
    doc = night_run()
    doc["auto"] = dict(doc["auto"], state=state)
    doc.update(waiting_on=None, outcome="passed" if state == "landed" else "discarded",
               project_files=dict(doc["project_files"], state=state, copy=False))
    assert mt.choices_line(doc) is None
    srv, out, runs, seen, _docs = _srv(shows={"30": doc, mt_run_id(): doc})
    _line, said = last_line(srv, out)
    assert "Your choices" not in said


def test_a_stopped_or_finished_run_keeps_its_line():
    assert mt.choices_line(night_run()).endswith("or Discard run.")
    assert mt.choices_line(stopped_with_fix()).endswith("or Discard run.")
