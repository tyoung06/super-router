"""MCP cleanup, row 9 (d): the notes' one section "Current plan's decisions" marks the main agent's guess, as
`docs/PLAN.md` already does (`plan.how_words`). An answer by the owner reads as before; the planner's guess too."""
from router import plansection


def _one(answer):
    section = plansection.render([{"k": 1, "question": "Which unit first?", **answer}])
    assert section.splitlines()[:2] == [plansection.HEADING, ""]
    return section.splitlines()[2]


def test_an_answer_by_the_owner_has_no_mark():
    assert _one({"answer": "Length", "how": "picked", "by": "owner"}) == "- Which unit first? **Length**"


def test_an_answer_from_before_the_by_field_has_no_mark():
    assert _one({"answer": "Length", "how": "other"}) == "- Which unit first? **Length**"


def test_the_planners_guess_is_marked_as_before():
    assert _one({"answer": "Length", "how": "guess"}) == "- Which unit first? **Length** (the planner's guess)"


def test_an_answer_the_main_agent_gave_is_its_guess():
    assert _one({"answer": "Length", "how": "picked", "by": "main_agent"}) == \
        "- Which unit first? **Length** (the main agent's guess)"


def test_the_main_agents_answer_is_its_guess_even_when_it_took_the_planners():
    assert _one({"answer": "Length", "how": "guess", "by": "main_agent"}) == \
        "- Which unit first? **Length** (the main agent's guess)"


def test_a_mixed_set_marks_each_by_its_own():
    section = plansection.render([
        {"k": 1, "question": "Q1?", "answer": "A", "how": "picked", "by": "owner"},
        {"k": 2, "question": "Q2?", "answer": "B", "how": "other", "by": "main_agent"},
        {"k": 3, "question": "Q3?", "answer": "C", "how": "guess"}])
    assert section.splitlines()[2:] == ["- Q1? **A**", "- Q2? **B** (the main agent's guess)",
                                        "- Q3? **C** (the planner's guess)"]
