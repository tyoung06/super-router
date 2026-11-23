"""MCP brief 2, row 3: `save_spec`. A spec goes in parts, each its own marked call: part k is taken only after part
k − 1 of the same spec; part 1 names the whole text's hash and length and the spec's hash now (`was`), checked again on
the last part; the parts joined must be that text. Then `project spec --save --expect <hash> -- <text>` runs once, the
joined text one argument. Fakes only: no process but the test's own."""
import json

import pytest

from router import mcp_server as ms
from router import mcp_tools as mt
from tests import mcp_stdio as kit
from tests.test_mcp_server import call, server

P = kit.PROJECT
SPEC = "# Herb garden\n\n" + "".join(f"- line {i}: water the basil every morning\n" for i in range(120))
PARTS = [SPEC[:SPEC.index("- line 60")], SPEC[SPEC.index("- line 60"):]]
HASH = mt.short_hash(SPEC)


def spec_doc(text=None):
    from router import spec
    return {"api_version": 1, "spec": {"name": P, "exists": text is not None, "text": text or "",
                                       "hash": spec.digest(text or ""), "chars": len(text or ""), "max": 6000}}


def _srv(spec_reads=None, answer=None):
    docs = kit.canned(reads={f"project spec --json {P}": spec_reads or [spec_doc()]})
    runs = kit.FakeRuns(answer=answer or (lambda args: (0, kit.envelope(0, message="Saved SPEC.md",
                                                                       project={"name": P, "commit": "a1b2c3d4e5f6a7b8"}))))
    srv, out, seen, notes = server(docs, runs=runs)
    srv.tick, srv.action_wait, srv.pause = 0, 0, lambda seconds: None
    return srv, out, runs


def _part(srv, out, k, text, *, rid, of=2, was="none", chars=len(SPEC), h=HASH):
    found = call(srv, out, "save_spec", {"part": k, "of": of, "text": text, "was": was, "chars": chars, "hash": h},
                 rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


def test_a_two_part_save_runs_once_on_the_last_part_with_the_joined_text_as_one_argument():
    srv, out, runs = _srv()
    failed, said = _part(srv, out, 1, PARTS[0], rid=1)
    assert not failed and "Part 1 of 2 taken" in said and runs.started == []
    failed, said = _part(srv, out, 2, PARTS[1], rid=2)
    assert not failed, said
    assert runs.started == [["project", "spec", "--json", P, "--save", "--expect", spec_doc()["spec"]["hash"], "--", SPEC]]
    assert "Saved" in said and "a1b2c3d" in said
    assert ms.allowed(runs.started[0], P)


def test_a_part_out_of_order_is_refused_and_nothing_runs():
    srv, out, runs = _srv()
    failed, said = _part(srv, out, 2, PARTS[1], rid=1)
    assert failed and "bad_part" in said and runs.started == []
    _part(srv, out, 1, PARTS[0], rid=2)
    _part(srv, out, 1, PARTS[0], rid=3)  # part 1 again starts over
    failed, said = _part(srv, out, 2, PARTS[1], rid=4)
    assert not failed, said


def test_a_part_with_one_character_changed_after_part_1s_hash_is_refused_and_nothing_runs():
    srv, out, runs = _srv()
    _part(srv, out, 1, PARTS[0], rid=1)
    changed = PARTS[1].replace("basil", "basim", 1)
    failed, said = _part(srv, out, 2, changed, rid=2)
    assert failed and "part_differs" in said and runs.started == []
    failed, said = _part(srv, out, 2, PARTS[1], rid=3)  # the refusal cleared the parts: part 1 is needed again
    assert failed and "bad_part" in said and runs.started == []


def test_a_stale_was_is_refused_on_part_1_and_on_the_last_part():
    srv, out, runs = _srv()
    failed, said = _part(srv, out, 1, PARTS[0], rid=1, was="0123456789abcdef")
    assert failed and "wrong_facts" in said and "was" in said and runs.started == []
    edited = "# Someone saved a spec meanwhile\n"
    srv, out, runs = _srv([spec_doc(), spec_doc(edited)])
    assert not _part(srv, out, 1, PARTS[0], rid=1)[0]
    failed, said = _part(srv, out, 2, PARTS[1], rid=2)
    assert failed and "wrong_facts" in said and runs.started == []


def test_a_carriage_return_a_part_past_p_and_a_cut_mid_line_are_refused():
    srv, out, runs = _srv()
    failed, said = _part(srv, out, 1, PARTS[0].replace("\n", "\r\n", 1), rid=1)
    assert failed and "\\r" in said and runs.started == []
    failed, said = _part(srv, out, 1, "x" * (mt.PART_MAX + 1), rid=2)
    assert failed and "at most" in said
    failed, said = _part(srv, out, 1, PARTS[0][:-1], rid=3)
    assert failed and "line end" in said


def test_a_third_part_past_chars_is_refused():
    srv, out, runs = _srv()
    thirds = [SPEC[:1000], SPEC[1000:2000], SPEC[2000:]]
    thirds = [SPEC[:SPEC.index("- line 40")], SPEC[SPEC.index("- line 40"):SPEC.index("- line 80")],
              SPEC[SPEC.index("- line 80"):]]
    assert not _part(srv, out, 1, thirds[0], rid=1, of=3)[0]
    assert not _part(srv, out, 2, thirds[1], rid=2, of=3)[0]
    failed, said = _part(srv, out, 3, thirds[2] + "- one line more\n", rid=3, of=3)
    assert failed and "chars" in said and runs.started == []


def test_a_spec_past_spec_max_or_the_floor_is_refused():
    srv, out, runs = _srv()
    big = "x\n" * 3500
    failed, said = _part(srv, out, 1, big, rid=1, of=1, chars=len(big), h=mt.short_hash(big))
    assert failed and "6,000" in said and runs.started == []
    failed, said = _part(srv, out, 1, "a\n", rid=2, of=5)
    assert failed and runs.started == []


def test_the_routers_own_refusal_comes_back_with_its_code():
    refused = kit.envelope(2, reason_code="spec_refused", message="SPEC.md was not saved: line 3 looks like a key")
    srv, out, runs = _srv(answer=lambda args: (2, refused))
    failed, said = _part(srv, out, 1, SPEC, rid=1, of=1)
    assert failed and "spec_refused" in said and "line 3" in said


def test_each_taken_part_and_the_save_leave_ledger_lines_without_the_text():
    srv, out, runs = _srv()
    _part(srv, out, 1, PARTS[0], rid=1)
    _part(srv, out, 2, PARTS[1], rid=2)
    raw = srv.sr.ledger.path.read_text()
    assert "water the basil" not in raw
    lines = [json.loads(x) for x in raw.splitlines()]
    assert [(r["kind"], r["tool"]) for r in lines] == [("part", "save_spec"), ("part", "save_spec"), ("call", "save_spec")]
    assert lines[-1]["facts"]["hash"] == HASH and lines[-1]["exit"] == 0
