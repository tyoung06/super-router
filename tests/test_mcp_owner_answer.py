"""MCP cleanup, row 2A (Phase 0 picked A, C3's fallback): `auto_on` carries `owner_answer`, the owner's reply quoted
word for word. It is refused `not_asked` without one, and `not_in_answer` when a number differs from its suggestion and
isn't a whole word of the quote. The status line hands out no filled-in number, and the ledger keeps the quote's hash,
never the quote. What A can't catch: a quote the main agent made up. Fakes only."""
import hashlib
import json
import re

import pytest

from router import mcp_server as ms
from router import mcp_tools as mt
from tests import mcp_stdio as kit
from tests.test_mcp_auto import ON, _do, _srv, dry
from tests.test_mcp_test import _srv as _status_srv

P = kit.PROJECT
QUOTE = "budget 20, allowance 3, 1 attempt, tiers 2; usage 41% of the week"


def test_night_numbers_is_pinned_to_phase_0s_pick():
    assert mt.NIGHT_NUMBERS == "owner_answer"
    notes = open("NOTES.md", encoding="utf-8").read()
    assert "**The pick: A, `owner_answer`, STOP P.**" in notes  # NOTES quotes the facts the constant follows


def test_auto_on_takes_owner_answer_as_an_optional_one_line_string_shown_in_the_prompt():
    tool = next(t for t in mt.TABLE if t["name"] == "auto_on")
    assert tool["properties"]["owner_answer"]["type"] == "string"
    assert tool["properties"]["owner_answer"]["maxLength"] == mt.ANSWER_MAX == 200
    assert "owner_answer" not in tool["required"]  # a missing one is the router's not_asked, not a schema miss
    assert "owner_answer" in tool["description"]


def test_a_quoted_answer_starts_the_run():
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", dict(ON, owner_answer=QUOTE))
    assert not failed, said
    assert runs.started[0][:15] == ["auto", "--json", "--source", "mcp", P, "--on", "--budget", "20", "--allowance",
                                    "3", "--attempts", "1", "--tiers", "2", "--usage"]
    assert ms.allowed(runs.started[0], P)


@pytest.mark.parametrize("answer", [None, "", "   "])
def test_no_answer_is_not_asked_and_nothing_runs(answer):
    srv, out, runs = _srv(running=True)
    given = {k: v for k, v in ON.items() if k != "owner_answer"} if answer is None else dict(ON, owner_answer=answer)
    failed, said = _do(srv, out, "auto_on", given)
    assert failed and "not_asked" in said and runs.started == []


@pytest.mark.parametrize("answer", ["budget 20\nallowance 3", "x" * 201])
def test_a_second_line_or_a_long_answer_is_refused(answer):
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", dict(ON, owner_answer=answer))
    assert failed and "bad_input" in said and runs.started == []


def test_an_answer_holding_a_key_is_refused_and_never_echoed():
    shaped = "sk-" + "ant-" + "api03-" + "A" * 40  # built from pieces: a key shape, never spelled whole
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", dict(ON, owner_answer=f"budget 20, allowance 3, 1, tiers 2 {shaped}"))
    assert failed and "bad_input" in said and shaped not in said and runs.started == []


@pytest.mark.parametrize("key,quote", [("budget", "allowance 3, 1 attempt, tiers 2"),
                                       ("allowance", "budget 20, 1 attempt, tiers 2"),
                                       ("attempts", "budget 20, allowance 3, tiers 2"),
                                       ("tiers", "budget 20, allowance 3, 1 attempt")])
def test_a_number_off_its_suggestion_and_not_in_the_quote_is_not_in_answer(key, quote):
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", dict(ON, owner_answer=quote))
    assert failed and "not_in_answer" in said and key in said and runs.started == []


def test_a_number_equal_to_its_suggestion_passes_without_being_quoted():
    # "take them" counts as an answer (C2): the suggestions are 14, 2, 2 and 3
    srv, out, runs = _srv(running=True)
    given = dict(ON, budget=14, allowance=2, attempts=2, tiers=3, owner_answer="take them")
    failed, said = _do(srv, out, "auto_on", given)
    assert not failed, said
    assert runs.started[0][6:14] == ["--budget", "14", "--allowance", "2", "--attempts", "2", "--tiers", "3"]


def test_eighteen_isnt_found_in_one_hundred_and_eighty():
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", dict(ON, budget=18, owner_answer="budget 180, allowance 3, 1, tiers 2"))
    assert failed and "not_in_answer" in said and "budget" in said and runs.started == []


def test_a_number_beside_punctuation_is_a_whole_word():
    srv, out, runs = _srv(running=True)
    failed, said = _do(srv, out, "auto_on", dict(ON, owner_answer="20/3, (1), tiers=2."))
    assert not failed, said


def test_a_suggestion_the_dry_run_doesnt_give_must_be_quoted():
    doc = dry(suggested={"budget": 14, "allowance": 2, "attempts": 2})  # no tiers suggestion
    srv, out, runs = _srv(dry_doc=doc, running=True)
    given = dict(ON, budget=14, allowance=2, attempts=2, tiers=3, owner_answer="take them")
    failed, said = _do(srv, out, "auto_on", given)
    assert failed and "not_in_answer" in said and "tiers" in said and runs.started == []


def test_the_ledger_keeps_the_quotes_hash_and_never_the_quote():
    srv, out, runs = _srv(running=True)
    assert not _do(srv, out, "auto_on", dict(ON, owner_answer=QUOTE))[0]
    text = srv.sr.ledger.path.read_text()
    line = json.loads(text.splitlines()[-1])
    assert line["facts"]["numbers_from"] == "owner_answer"
    assert line["facts"]["answer"] == hashlib.sha256(QUOTE.encode("utf-8")).hexdigest()[:16]
    assert "allowance 3, 1 attempt" not in text and "41%" not in text


def test_a_refused_answer_leaves_no_ledger_line():
    srv, out, runs = _srv(running=True)
    _do(srv, out, "auto_on", dict(ON, owner_answer="take them"))
    path = srv.sr.ledger.path
    assert not path.exists() or "auto_on" not in path.read_text()


def test_the_status_line_hands_out_no_filled_in_number():
    srv, out, runs, _seen = _status_srv(reads={f"auto --json {P} --on --dry-run": dry()},
                                        projects=[dict(kit.status()["projects"][0], auto={"state": "off", "switch": "off",
                                                                                          "run": None, "why": None})])
    failed, said = _do(srv, out, "status", {})
    assert not failed, said
    line = next(x for x in said.splitlines() if "auto_on(" in x)
    for key, n in (("budget", 14), ("allowance", 2), ("attempts", 2), ("tiers", 3)):
        assert f"{key}=<the owner's answer; suggested {n}>" in line
        assert not re.search(rf"\b{key}=\d", line)
    assert "owner_answer=<the owner's reply, word for word>" in line
    assert "auto_on's form" not in said
