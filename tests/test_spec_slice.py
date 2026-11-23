"""MCP brief 3, row 3 (A13): the spec's cap is 20,000, and a plan step's builder calls (do, fix, revise) get the spec
with each `## Examples` item its `covers:` leaves out replaced by one line. The free text and `## Done when` stay whole;
judges, a task that isn't a plan step, a plan with no labelled examples and a step with no `covers:` line get it whole."""
import json

import pytest

from router import context, plan, settings, spec

SPEC = """# Garden

Free text about the beds.

## Examples

- E-one: `c_to_f(0)` is 32
- E-two: `c_to_f(100)` is 212,
  and the line goes on here
1. E-three: `f_to_c(212)` is 100
- E-four: `c_to_f(-40)` is -40

## Done when

- tests pass
- nothing prints
"""


def test_the_cap_is_20000_in_the_file_and_the_code():
    assert settings.NOTES_DEFAULTS["spec_max"] == 20000
    assert json.loads(settings.REPO_SETTINGS.read_text())["spec_max"] == 20000
    assert spec.max_chars() == 20000


def test_a_20000_character_spec_is_accepted_and_20001_refused():
    body = "# S\n\n" + "a" * 80 + "\n"
    text = (body * 400)[:19999] + "\n"
    assert len(text) == 20000 and spec.problem(text) is None
    assert "20,000" in str(spec.problem(text[:-1] + "a\n"))


def test_a_step_covering_e1_and_e3_gets_e2_and_e4_as_one_line_each():
    sliced, left = spec.slice_for(SPEC, ["E1", "E3"])
    assert left == ["E2", "E4"]
    assert "- E-one: `c_to_f(0)` is 32" in sliced and "1. E-three: `f_to_c(212)` is 100" in sliced
    assert "- (E2 left out: this step doesn't cover it)\n" in sliced and "and the line goes on here" not in sliced
    assert "- (E4 left out: this step doesn't cover it)\n" in sliced and "E-four" not in sliced
    assert "Free text about the beds." in sliced and "- tests pass\n- nothing prints\n" in sliced
    assert [e["label"] for e in spec.parse(sliced).examples] == ["E1", "E2", "E3", "E4"]  # the labels don't move


def test_covers_none_leaves_every_example_out():
    sliced, left = spec.slice_for(SPEC, [])
    assert left == ["E1", "E2", "E3", "E4"] and "E-one" not in sliced and "E-four" not in sliced
    assert sliced.count("left out: this step doesn't cover it") == 4


def test_covering_every_example_is_the_spec_byte_for_byte():
    assert spec.slice_for(SPEC, ["E1", "E2", "E3", "E4"]) == (SPEC, [])


def test_an_example_in_a_code_fence_is_never_an_item():
    text = "## Examples\n\n```\n- not an item\n```\n- real one\n"
    sliced, left = spec.slice_for(text, [])
    assert "- not an item" in sliced and left == ["E1"] and "real one" not in sliced


# ---------- who gets the slice: context._spec_for ----------

STEP_TASK = {"task_id": "sr-step", "parent": None, "mode": "route", "project": "garden"}


def _world(monkeypatch, *, covers=("E1", "E3"), examples=True, has_covers=True, step=True):
    step_record = {"text": "Do it.", "team": "route", "why": "w", "done_when": "d"}
    if has_covers:
        step_record["covers"] = [{"label": c, "text": "x"} for c in covers]
    record = {"steps": [step_record], "needs": [],
              "spec": {"examples": [{"label": f"E{i}", "text": "x"} for i in range(1, 5)] if examples else [],
                       "done_when": []}}
    monkeypatch.setattr(spec, "copy_of", lambda folder, task: (SPEC, task["task_id"]))
    monkeypatch.setattr(context.log, "project_of", lambda task: "garden")
    monkeypatch.setattr(plan, "step_of", lambda task: {"plan": "sr-plan", "step": 1} if step else None)
    monkeypatch.setattr(context.log, "get_task", lambda conn, task_id: {"task_id": task_id, "n": 4})
    monkeypatch.setattr(plan, "record_of", lambda row: record)
    from router import rounds
    monkeypatch.setattr(rounds, "log_folder", lambda conn: None)


@pytest.mark.parametrize("kind, role", [("do", None), ("fix", None), ("stage", "build"), ("stage", "revise"),
                                        ("reask", "revise")])
def test_a_plan_steps_builder_calls_get_the_slice(monkeypatch, kind, role):
    _world(monkeypatch)
    block, record = context._spec_for(object(), STEP_TASK, kind, role)
    assert "(E2 left out: this step doesn't cover it)" in block and "E-two" not in block
    assert record["left_out_examples"] == ["E2", "E4"]
    assert record["whole_hash"] == spec.digest(SPEC) and record["hash"] != spec.digest(SPEC)


@pytest.mark.parametrize("kind, role", [("check", None), ("recheck", None), ("stage", "attack"), ("stage", "review")])
def test_its_judges_get_the_whole_spec(monkeypatch, kind, role):
    _world(monkeypatch)
    block, record = context._spec_for(object(), STEP_TASK, kind, role)
    assert "E-two" in block and "E-four" in block and "left out" not in block
    assert "left_out_examples" not in record and record["hash"] == spec.digest(SPEC)
    assert spec.JUDGE_LINE in block


@pytest.mark.parametrize("over", [{"step": False}, {"examples": False}, {"has_covers": False}])
def test_whole_for_a_task_that_isnt_a_step_no_labelled_examples_or_no_covers_line(monkeypatch, over):
    _world(monkeypatch, **over)
    block, record = context._spec_for(object(), STEP_TASK, "do", None)
    assert "E-two" in block and "left out" not in block and "left_out_examples" not in record


def test_covers_none_on_a_step_leaves_every_example_out_of_its_build(monkeypatch):
    _world(monkeypatch, covers=())
    block, record = context._spec_for(object(), STEP_TASK, "do", None)
    assert record["left_out_examples"] == ["E1", "E2", "E3", "E4"]


def test_the_tasks_kept_copy_is_the_whole_file(monkeypatch, tmp_path):
    """The slice is made at send, from the whole copy: `tasks/<id>/SPEC.md` is never the sliced text."""
    _world(monkeypatch)
    kept = tmp_path / "SPEC.md"
    kept.write_text(SPEC)
    context._spec_for(object(), STEP_TASK, "do", None)
    assert kept.read_text() == SPEC
