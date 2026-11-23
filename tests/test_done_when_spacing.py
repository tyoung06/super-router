"""MCP brief 3, row 1 (A14, #239 and #256): a step's done-when and a spec item reach docs/PLAN.md, the STEP block and
the check's finish line with the planner's (or the owner's) own inner spaces. Only a line break becomes one space."""
from router import plan, spec

TWO = "python3 -m unittest -q passes and `label(1,  1)` returns 'A  1'"


def _record(done_when=TWO, covers=None):
    return {"steps": [{"text": "Add  the table.", "team": "route", "why": "a  reason", "done_when": done_when,
                       "covers": covers or []}], "needs": []}


def test_flat_keeps_inner_spaces_and_turns_line_breaks_into_one_space():
    assert plan._flat("a  b") == "a  b"
    assert plan._flat("a\nb") == "a b"
    assert plan._flat("a\r\nb\rc") == "a b c"
    assert plan._flat(None) == ""


def test_a_double_space_reaches_docs_plan_md():
    text = plan.render(_record(), n=7, date="2026-11-17")
    assert f"  - Done when: {TWO}" in text


def test_a_done_when_holding_a_line_break_reads_as_one_line():
    text = plan.render(_record("tests pass\nand the line prints"), n=7, date="2026-11-17")
    assert "  - Done when: tests pass and the line prints\n" in text


def _step_text(monkeypatch, record, kind):
    monkeypatch.setattr(plan, "step_of", lambda task: {"plan": "sr-plan", "step": 1})
    monkeypatch.setattr(plan.log, "get_task", lambda conn, task_id: {"n": 7, "task_id": task_id})
    monkeypatch.setattr(plan, "record_of", lambda row: record)
    return plan.step_text(None, {"task_id": "sr-step"}, kind)


def test_a_double_space_reaches_the_step_block_and_the_check_line(monkeypatch):
    for kind in ("do", "check", "recheck"):
        assert f"Its finish line: {TWO}." in _step_text(monkeypatch, _record(), kind)


def test_a_covered_examples_inner_spaces_reach_the_step_block(monkeypatch):
    one = _record(covers=[{"label": "E1", "text": "label(1,  1) is 'A  1'"}])
    assert "It covers SPEC.md's E1: label(1,  1) is 'A  1'." in _step_text(monkeypatch, one, "do")
    two = _record(covers=[{"label": "E1", "text": "a  b"}, {"label": "E2", "text": "c\nd"}])
    assert "E1 (a  b) and E2 (c d)" in _step_text(monkeypatch, two, "check")


def test_a_spec_items_inner_spaces_are_kept_at_read():
    text = "# S\n\n## Examples\n\n- `label(1,  1)` is `A  1`\n  and nothing  else\n\n## Done when\n\n- tests  pass\n"
    parsed = spec.parse(text)
    assert parsed.examples[0]["text"] == "`label(1,  1)` is `A  1` and nothing  else"
    assert parsed.done_when[0]["text"] == "tests  pass"


def test_a_plan_without_double_spaces_renders_as_before():
    record = {"steps": [{"text": "Add the table.", "team": "route", "why": "a reason", "done_when": "tests pass",
                         "covers": []}], "needs": []}
    text = plan.render(record, n=3, date="2026-11-17")
    assert "- [ ] **Step 1.** Add the table.\n  - Team: route\n  - Done when: tests pass\n  - Why: a reason\n" in text
