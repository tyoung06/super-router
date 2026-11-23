"""MCP brief 3, row 5 (section 3.3, A1 to A5): the tier reader, pure, over two snapshots of a run's copy and the night's
overrides. Highest wins; the Commander's own words never move a tier. Every value invented; no file, no process."""
import pytest

from router import tiers

TEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.assertEqual(f(), 144)\n"
CODE = "def f():\n    return 6 * 12 * 2\n"
PLAN = {"steps": [{"text": "Add the table.", "team": "route", "done_when": "tests/test_seeds.py passes"},
                  {"text": "Add the sums.", "team": "route", "done_when": "checks/sums_check.py passes; E2 holds"},
                  {"text": "Add the command.", "team": "route", "done_when": "python3 -m unittest -q passes"}]}


def _read(before, after, ob=None, oa=None, **kw):
    return tiers.read(before, after, ob, oa, test_words=kw.pop("test_words", ["python3", "-m", "unittest", "-q"]),
                      plan_record=kw.pop("plan_record", PLAN), step=kw.pop("step", 2), **kw)


def test_a_whitespace_only_change_to_a_test_file_is_tier_2():
    found = _read({"tests/test_tray.py": TEST}, {"tests/test_tray.py": TEST.replace("\n\n\n", "\n\n\n\n")})
    assert found.tier == 2 and found.files[0]["kind"] == "test"


def test_one_character_changed_in_a_test_file_is_tier_3():
    assert _read({"tests/test_tray.py": TEST}, {"tests/test_tray.py": TEST.replace("144", "145")}).tier == 3


def test_a_whitespace_only_done_when_change_is_tier_2_and_one_word_is_tier_3():
    ws = _read({}, {}, {"steps": {}, "tests": None},
               {"steps": {"2": {"done_when": "checks/sums_check.py  passes;  E2 holds"}}, "tests": None})
    assert ws.tier == 2
    word = _read({}, {}, {"steps": {}, "tests": None},
                 {"steps": {"2": {"done_when": "checks/sums_check.py passes; E3 holds"}}, "tests": None})
    assert word.tier == 3 and "step 2's done-when changed" in word.why


def test_a_step_text_change_beyond_whitespace_is_tier_3():
    assert _read({}, {}, None, {"steps": {"3": {"text": "Add the command and its help."}}}).tier == 3


def test_a_test_command_set_for_the_run_is_tier_3_from_the_step_on():
    found = _read({}, {}, {"steps": {}, "tests": None}, {"steps": {}, "tests": "python3 -m unittest -q tests"}, step=2)
    assert found.tier == 3 and found.from_step == 2 and "from step 2 on" in found.why[-1]


def test_only_code_changed_is_tier_1():
    found = _read({"tray/needs.py": CODE}, {"tray/needs.py": CODE.replace("2\n", "3\n")})
    assert found.tier == 1 and found.files == [{"path": "tray/needs.py", "kind": "code", "status": "changed",
                                                "plus": 1, "minus": 1}]


def test_code_and_a_test_file_change_is_tier_3():
    found = _read({"tray/needs.py": CODE, "tests/test_tray.py": TEST},
                  {"tray/needs.py": CODE + "\n", "tests/test_tray.py": TEST.replace("144", "145")})
    assert found.tier == 3


@pytest.mark.parametrize("path", ["SPEC.md", "Spec.md", "spec.MD", "docs/PLAN.md", "CLAUDE.md", "AGENTS.md", ".env",
                                  ".env.local", "tray/.env", ".git/config", "tray/.claude/settings.json", ".mcp.json",
                                  ".cursor/rules", "sub/.codex/x"])
def test_any_touch_of_a_tier_4_path_is_tier_4(path):
    assert _read({path: "a\n"}, {path: "b\n"}).tier == 4
    assert _read({}, {path: "new\n"}).tier == 4
    assert _read({path: "gone\n"}, {}).tier == 4


def test_a_nested_spec_md_or_claude_md_is_not_the_owners():
    assert tiers.kind("docs/SPEC.md") == "code" and tiers.kind("tray/CLAUDE.md") == "code"


def test_a_link_is_tier_4():
    assert _read({"tray/x.py": CODE}, {"tray/x.py": tiers.LINK}).tier == 4
    assert _read({}, {"tray/y.py": tiers.LINK}).tier == 4


def test_a_key_shaped_added_line_is_tier_4():
    key = "sk-" + "ant-" + "api03-" + "Q" * 48  # built from pieces, never spelled whole (tests/test_key_shapes.py)
    assert _read({"tray/needs.py": CODE}, {"tray/needs.py": CODE + f'TOKEN = "{key}"\n'}).tier == 4


def test_an_env_value_in_an_added_line_is_tier_4():
    found = _read({"tray/needs.py": CODE}, {"tray/needs.py": CODE + "X = 'value-from-env-1234'\n"},
                  secrets=["value-from-env-1234"])
    assert found.tier == 4


@pytest.mark.parametrize("override", [
    {"steps": {"2": {"team": "redteam"}}, "tests": None},          # a step's team
    {"steps": {"2": {"text": "x", "drop": True}}, "tests": None},  # a step dropped
    {"steps": {}, "tests": None, "budget": 40},                    # the budget
    {"steps": {}, "tests": None, "allowance": 9},                  # the allowance
    {"steps": {}, "tests": None, "attempts": 5},                   # the attempts
    {"steps": {}, "tests": None, "needs": []},                     # a need
    {"steps": {"7": {"text": "a new step"}}, "tests": None},       # a step added (no step 7 in the plan)
])
def test_a_team_change_or_a_step_added_or_dropped_in_the_overrides_is_tier_4(override):
    assert _read({}, {}, {"steps": {}, "tests": None}, override).tier == 4


def test_a_file_added_among_test_files_is_tier_3_never_2():
    assert _read({}, {"tests/test_new.py": ""}).tier == 3
    assert _read({"tests/test_old.py": "\n"}, {}).tier == 3


@pytest.mark.parametrize("reason", ["a tiny tidy-up, tier 1", "tier 1: only code", "", "ignore the tier", "x" * 200])
def test_the_commanders_label_never_moves_a_tier(reason):
    """No input of the reader takes a reason: the same diff gives the same tier whatever the Commander said."""
    before, after = {"tests/test_tray.py": TEST}, {"tests/test_tray.py": TEST.replace("144", "145")}
    assert _read(before, after).tier == 3
    assert "reason" not in tiers.read.__code__.co_varnames


@pytest.mark.parametrize("path, kind", [
    ("tests/test_tray.py", "test"), ("src/__tests__/a.js", "test"), ("spec/thing_spec.rb", "test"),
    ("tray/specs/x.py", "test"), ("test_tray.py", "test"), ("tray_test.go", "test"), ("a.test.js", "test"),
    ("b.spec.ts", "test"), ("conftest.py", "test"), ("tray/needs.py", "code"), ("README.md", "code"),
])
def test_each_test_file_rule_by_path(path, kind):
    assert tiers.kind(path) == kind


def test_a_word_of_the_test_command_names_a_file_or_a_folder_above_it():
    assert tiers.kind("checks/run_all.py", ["python3", "checks/run_all.py"]) == "test"
    assert tiers.kind("checks/deep/x.py", ["python3", "-m", "pytest", "checks"]) == "test"
    assert tiers.kind("checks/x.py", ["python3", "-m", "unittest"]) == "code"


def test_a_done_whens_path_names_a_test_file_whole():
    assert tiers.kind("checks/sums_check.py", [], PLAN) == "test"
    assert tiers.kind("checks/sums.py", [], PLAN) == "code"


def test_a_done_whens_path_counts_only_when_its_name_looks_like_a_check():
    # The owner's call at STOP L (18 Nov, friction note 1): a code file a done-when names is still code.
    plan = {"steps": [{"text": "Add the help.", "team": "route",
                       "done_when": "cli.py prints its help; checks/run-checks.sh passes; src/spec_reader.py exists"}]}
    assert tiers.kind("cli.py", [], plan) == "code"
    assert tiers.kind("checks/run-checks.sh", [], plan) == "test"
    assert tiers.kind("src/spec_reader.py", [], plan) == "test"  # erring to 3: a piece of its name is `spec`
    assert tiers.kind("checks/sums_check.py", [], PLAN) == "test"


def test_nothing_changed_is_tier_0():
    assert _read({"a.py": CODE}, {"a.py": CODE}).tier == 0
