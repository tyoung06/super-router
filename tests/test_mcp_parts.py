"""MCP brief 2, row 2: a long text in parts (section 3) and the server's ledger. `plan_parts` cuts a rendered plan
only where a step, `## Needs from you` or `## Decided before planning` starts, each part at most P, and the parts join to
the text byte for byte; more than four parts is the page's. `spec_parts_ok` checks the parts the main agent cut. The
ledger holds facts, never a text. Pure, or a temp folder; invented values."""
import json
import re

import pytest

from router import mcp_tools as mt
from router import plan


def _record(steps, *, needs=(), decided=()):
    return {"steps": [{"text": f"Step {k} builds part {k} of the units. " + "words " * 50, "team": "route",
                       "why": "w " * 30, "done_when": f"python3 -m unittest -q passes with step {k}'s test"}
                      for k in range(1, steps + 1)],
            "needs": list(needs), "answers": list(decided)}


def _text(steps, **kw):
    return plan.render(_record(steps, **kw), n=12, date="2026-11-15")


STEP_START = re.compile(r"^- \[[ x]\] \*\*Step \d+\.\*\*|^## Needs from you$|^## Decided before planning$")


@pytest.mark.parametrize("steps", [1, 8, 12])
def test_a_plan_cut_into_parts_joins_to_the_text_and_never_cuts_mid_step(steps):
    text = _text(steps)
    parts = mt.plan_parts(text, 1500)
    assert "".join(parts) == text
    assert all(len(p) <= 1500 for p in parts)
    assert parts[0].startswith("# Plan")
    for p in parts[1:]:
        assert STEP_START.match(p.splitlines()[0]), p.splitlines()[0]


def test_a_plan_that_fits_is_one_part():
    text = _text(3)
    assert mt.plan_parts(text, mt.PART_MAX) == [text]


def test_the_decided_section_is_a_place_to_cut():
    decided = [{"k": 1, "question": "Which units?", "answer": "Lengths " * 40, "how": "picked"}]
    text = _text(2, decided=decided)
    tail = text[text.index("## Decided before planning"):]
    parts = mt.plan_parts(text, len(text) - len(tail))
    assert parts[-1] == tail and "".join(parts) == text


def test_a_step_longer_than_p_alone_is_an_error_never_a_cut_mid_step():
    with pytest.raises(ValueError):
        mt.plan_parts(_text(1), 200)


def test_the_floor_a_text_past_four_parts_is_refused_naming_the_page():
    text = _text(12)
    limit = len(text) // 5
    assert len(mt.plan_parts(text, limit)) > mt.PARTS_MOST
    with pytest.raises(mt.Refused) as e:
        mt.parts_or_refused(text, limit)
    assert e.value.code == "too_long_for_chat" and "page" in e.value.message


def test_p_is_phase_0s_and_the_floor_four():
    assert mt.PART_MAX == 9500 and mt.PARTS_MOST == 4


# ---------- the spec's parts, as the main agent cut them ----------

SPEC = "# Bench\n\n" + "".join(f"- line {i} of the spec\n" for i in range(200))


def _cut(text, k):
    lines = text.splitlines(keepends=True)
    size = len(lines) // k + 1
    return ["".join(lines[i:i + size]) for i in range(0, len(lines), size)]


def test_spec_parts_cut_at_line_ends_pass():
    parts = _cut(SPEC, 2)
    assert mt.spec_parts_ok(parts, mt.PART_MAX) is None


@pytest.mark.parametrize("parts, word", [
    (["a\r\nb\n"], "\\r"),
    (["one line without its end", "two\n"], "line end"),
    (["x" * 30 + "\n"], "at most"),
    (["a\n", "b\n", "c\n", "d\n", "e\n"], "four"),
    (["", "b\n"], "empty"),
])
def test_spec_parts_that_break_a_rule_are_named(parts, word):
    assert word in mt.spec_parts_ok(parts, 20 if word == "at most" else mt.PART_MAX)


# ---------- the ledger: facts, never a text ----------

CANARY = "CANARY-7f3a91 a text that must never be written"


def test_the_ledger_line_keeps_only_facts(tmp_path):
    path = tmp_path / "run" / "mcp" / "ledger.jsonl"
    ledger = mt.Ledger(path, clock=lambda: 1794800000.0)
    ledger.call("save_spec", job=None, facts={"part": 2, "of": 2, "chars": 4878, "hash": "6662fc7154b9239a",
                                              "text": CANARY, "was": "none", "head": CANARY},
                exit=0, reason=None)
    ledger.part("approve", job="sr-20261115-120000-ab12", n=7, facts={"part": 1, "of": 2, "hash": "abcdef0123456789",
                                                                      "text": CANARY})
    ledger.call("answer", job="sr-20261115-120000-ab12", n=7,
                facts={"by": ["owner", "main_agent"], "questions": [CANARY], "answers": [{"words": CANARY}]},
                exit=2, reason="bad_answers")
    raw = path.read_text()
    assert CANARY not in raw and "CANARY" not in raw
    lines = [json.loads(line) for line in raw.splitlines()]
    assert [r["kind"] for r in lines] == ["call", "part", "call"]
    assert lines[0]["facts"] == {"part": 2, "of": 2, "chars": 4878, "hash": "6662fc7154b9239a", "was": "none"}
    assert lines[2]["facts"] == {"by": ["owner", "main_agent"]} and lines[2]["reason_code"] == "bad_answers"
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_the_ledger_drops_a_string_that_isnt_a_fact(tmp_path):
    ledger = mt.Ledger(tmp_path / "l.jsonl", clock=lambda: 0.0)
    ledger.call("pin", job=None, facts={"hash": "not a hash at all", "verdict": "passed; rm -rf", "steps": "1-2 of 3",
                                        "commit": "abc1234"}, exit=0, reason=None)
    facts = json.loads((tmp_path / "l.jsonl").read_text())["facts"]
    assert facts == {"steps": "1-2 of 3", "commit": "abc1234"}


def test_the_ledger_never_fails_a_call(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    ledger = mt.Ledger(blocked / "under-a-file.jsonl", clock=lambda: 0.0)
    ledger.call("plan", job=None, facts={}, exit=0, reason=None)  # can't be written: nothing raised
