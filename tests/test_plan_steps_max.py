"""MCP brief 3, row 2 (A9): the step limit is a setting, `plan_steps_max` (24 by default, at least 1, no ceiling in
code; a bad value reads as 24 and status says so). The planner is told the number; a revision's d + new is held to it."""
import json
from pathlib import Path

import pytest

from router import mcp_tools, plan, settings, status
from tests.test_plan_contract import MENU, _steps


def _set(value):
    path = Path(settings.LOCAL_PATH)
    doc = json.loads(path.read_text()) if path.exists() else {}
    doc["plan_steps_max"] = value
    path.write_text(json.dumps(doc))


def _revision(d, n):
    body = "".join(f"{k}. Step {k} of the work.\n   team: route\n   why: it is next\n   done when: test_{k} passes\n"
                   for k in range(d + 1, d + n + 1))
    return f"## Steps\n{body}\n## Needs from you\nnone\n\n## Changed\nnone\n"


def test_the_default_is_24_in_the_tracked_file_and_the_code():
    assert settings.NOTES_DEFAULTS["plan_steps_max"] == 24
    assert json.loads(settings.REPO_SETTINGS.read_text())["plan_steps_max"] == 24
    assert plan.max_steps() == 24 and not hasattr(plan, "MAX_STEPS")


def test_a_24_step_plan_reads_and_a_25_step_one_misses_the_contract():
    assert plan.contract(_steps(24), MENU) == []
    assert "Steps: need 1 to 24 numbered steps, found 25" in plan.contract(_steps(25), MENU)


def test_the_setting_at_30_reads_25_steps():
    _set(30)
    assert plan.max_steps() == 30
    assert plan.contract(_steps(25), MENU) == []
    assert "Steps: need 1 to 30 numbered steps, found 31" in plan.contract(_steps(31), MENU)


def test_there_is_no_ceiling_in_code():
    _set(500)
    assert plan.max_steps() == 500 and plan.contract(_steps(100), MENU) == []


@pytest.mark.parametrize("bad", [0, -3, "24", 2.5, True, None])
def test_a_bad_value_reads_as_24_and_status_says_so(bad):
    _set(bad)
    assert plan.max_steps() == 24
    found = status.limits()
    assert found["plan_steps_max"] == 24
    assert "plan_steps_max" in found["plan_steps_max_problem"] and "positive whole number" in found["plan_steps_max_problem"]
    line = [x for x in status.lines(_doc(found)) if x.startswith("Plan steps:")]
    assert line == [f"Plan steps: at most 24 ({found['plan_steps_max_problem']})"]


def test_a_good_value_has_no_status_line():
    _set(30)
    found = status.limits()
    assert found["plan_steps_max_problem"] is None
    assert not [x for x in status.lines(_doc(found)) if x.startswith("Plan steps:")]


def _doc(limits):
    return {"agents": [], "open_tasks": [], "running": [], "limits": limits, "log_version": 24, "version": "2.67",
            "jev": {"tokens_month": 0, "cap": 1, "over_cap": False},
            "memory": {"setting": "auto", "online": False, "documents": None}}


@pytest.mark.parametrize("covers", [False, True])
def test_the_prompt_names_the_settings_number(covers):
    assert "`## Steps` (1 to 24 numbered steps;" in plan.steps_form(covers)
    assert "1 to 24 numbered steps" in plan.SHAPE and "1 to 24 numbered steps" in plan.PLAN_FORM
    _set(30)
    assert "`## Steps` (1 to 30 numbered steps;" in plan.steps_form(covers)
    assert "1 to 30 numbered steps" in plan.SHAPE and "1 to 12" not in plan.SHAPE


def test_a_revision_at_d_20_takes_4_new_steps_and_refuses_5():
    assert plan.contract(_revision(20, 4), MENU, revision=20) == []
    missing = plan.contract(_revision(20, 5), MENU, revision=20)
    assert any("20 done steps plus 5 new make 25; a plan holds at most 24" in m for m in missing), missing


def test_a_revisions_prompt_says_how_many_it_may_add():
    form = plan.steps_form(False, revision=20)
    assert "the steps after the 20 done ones, numbered from 21, at most 4;" in form
    assert "at most 4 of them" in plan.revision_line(20)
    assert "at most 24 steps" in plan.revision_line(0)


def test_the_chat_approves_refusal_names_the_steps():
    text = "x\n" + "".join(f"- [ ] **Step {k}.** " + "w" * 9000 + "\n" for k in range(1, 6))
    with pytest.raises(mcp_tools.Refused) as caught:
        mcp_tools.parts_or_refused(text, 9500)
    assert caught.value.code == "too_long_for_chat"
    assert "Approve or save it on the page" in str(caught.value)  # MCP brief 3 (C): a plan is read whole, to 40,000
