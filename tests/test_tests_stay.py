"""Lift brief 1, row 5 (rules 2.60, Checking, "Tests stay"): every check and re-check of a file-mode task carries the
tests line, a must judged from the diff, and so does the fix prompt; never off file mode. Fake values."""
from router import checking

LINE = ("Fail a change that removes, skips or weakens an existing test, or changes how the tests run, unless the task asks "
        "for it.")
FIRST = checking.read_check("FIX\n1. [must] x")


def test_the_line_is_the_rules_words():
    assert checking.TESTS_LINE == LINE


def test_every_file_mode_check_and_recheck_carries_it():
    for copy in (True, "commands"):
        assert LINE in checking.checker_prompt("t", "r", no_tools=True, copy=copy)
        assert LINE in checking.checker_prompt("t", "r", no_tools=True, copy=copy, first=FIRST)


def test_the_fix_prompt_carries_it_on_file_mode():
    assert LINE in checking.fix_prompt("t", "r", "1. [must] x", reading=FIRST, copy=True)
    assert LINE not in checking.fix_prompt("t", "r", "1. [must] x", reading=FIRST, copy=False)


def test_never_off_file_mode_or_on_a_read_only_copy():
    for copy in (False, "read"):
        assert LINE not in checking.checker_prompt("t", "r", no_tools=True, copy=copy)
