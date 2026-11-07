"""Lift brief 2, row 8 (K2 to K4): Cursor in every slot of every preset, on and off a project, in text (a builder slot in
file mode from the file view); a checker last in line (second → Claude → ChatGPT → Cursor, never the doer or a stopped
agent), in routing and in the relay check loop; never judging its own work; never a stand-in or a takeover; no search.
The fixed lists (`SLOTS_FOR`, `PROJECT_ALLOWS`, `PROJECT_REFUSES`) are gone. Every value is fake; no model call."""
import pytest

from router import availability, presets, routing, status, takeover
from tests.test_presets_fill import LOADED, ROSTER

YES = lambda agent: availability.YES  # noqa: E731


@pytest.mark.parametrize("preset, slot", [(p, s.name) for p in ("research-build", "collab", "versus", "redteam", "vote")
                                          for s in LOADED.presets[p].slots])
def test_cursor_may_fill_any_slot_of_any_preset(preset, slot):
    filled, reasons = presets.slot_refusals(LOADED.presets[preset], [(slot, "cursor")], ROSTER)
    own = [r for r in reasons if "its own" in r or "both hold" in r or "different agents" in r or "three different" in r]
    assert filled is not None or own, reasons  # only an own-work or same-agent rule may still refuse it
    assert not any("may fill" in r for r in reasons)


def test_the_fixed_lists_are_gone():
    for name in ("SLOTS_FOR", "PROJECT_ALLOWS", "PROJECT_REFUSES", "slot_allowed", "project_refused", "project_held",
                 "project_refuses_in"):
        assert not hasattr(presets, name), name


def test_cursor_still_never_judges_its_own_work():
    _filled, reasons = presets.slot_refusals(LOADED.presets["versus"], [("a", "cursor"), ("b", "cursor")], ROSTER)
    assert reasons


def test_the_checker_order_ends_with_cursor():
    assert routing.checkers({"second": "chatgpt"}) == ["chatgpt", "claude", "cursor"]
    # Claude did it, ChatGPT stopped: Cursor checks
    assert routing.pick_checker({"second": "chatgpt"}, "claude", YES, stopped={"chatgpt": "plan limit"}) == ("cursor", None)
    # Cursor did it: never Cursor
    found, why = routing.pick_checker({"second": "chatgpt"}, "cursor", YES,
                                      stopped={"chatgpt": "x", "claude": "y"})
    assert found is None


def test_a_takeovers_checker_after_a_claude_plan_limit_on_a_chatgpt_build_is_cursor():
    found, why = routing.pick_checker({"second": "chatgpt"}, "chatgpt", YES, stopped={"claude": "Claude hit its plan limit"})
    assert found == "cursor"


def test_cursor_never_takes_over():
    assert "cursor" in takeover.NEVER


def test_status_slot_lists_hold_every_live_agent_and_refuse_none_on_a_project():
    live = ["claude", "chatgpt", "grok", "cursor"]
    for name in ("research-build", "collab", "versus", "redteam", "vote"):
        found = status.preset_view(LOADED.presets[name], live)
        assert found["project_refuses"] == []
        for s in found["slots"]:
            assert s["allowed"] == live and s["project_refuses"] == []
        # lift brief 2, row 5: Grok is refused in a file-mode builder slot of every preset with one
        has_build = any(st.role in ("build", "revise", "execute") for st in LOADED.presets[name].stages)
        assert found["file_mode_refuses"] == (["grok"] if has_build else [])


def test_the_relay_checker_after_a_takeover_ends_with_cursor():
    found, why = takeover._first(["chatgpt", "claude", "cursor"], {"chatgpt": "x"}, YES, False, skip=["claude"],
                                 checker=True)
    assert found == "cursor"
    found, why = takeover._first(["cursor"], {}, YES, False)  # never a takeover's doer
    assert found is None and "never takes over" in why
