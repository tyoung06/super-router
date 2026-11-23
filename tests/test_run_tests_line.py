"""MCP brief 3, row 1 (A11, friction item): `job` on an Auto run read "Tests: none" because a run has no calls of its
own; the steps hold the test runs. Now the line is the run's own sum (`auto.tests_sum`, already on the card and in the
entry) with each step's last line quoted."""
from router import auto
from router import mcp_tools as mt
from tests import mcp_stdio as kit

RUN = "sr-20261117-200000-ab30"
SUM = "Tests: `python3 -m unittest -q` · 3 runs across 3 steps, all passing at the end"


def run_doc(**auto_over):
    record = {"plan": {"task_id": "sr-plan", "n": 29}, "state": "finished", "steps": [], "budget": 12, "used": 6,
              "tests": SUM, "step_tests": [{"step": 1, "outcome": "passed", "summary": "Ran 7 tests in 0.01s OK"},
                                           {"step": 2, "outcome": "passed", "summary": "Ran 9 tests in 0.01s OK"},
                                           {"step": 3, "outcome": "passed", "summary": "Ran 11 tests in 0.02s OK"}]}
    record.update(auto_over)
    return kit.show(task_id=RUN, n=30, mode="auto", preset=None, agent=None, checker=None, calls=[], auto=record)


def test_a_runs_tests_line_is_its_sum_with_each_steps_last_line():
    text = mt.job_answer(run_doc(), "M")
    lines = text.splitlines()
    assert SUM + "." in lines
    assert '  step 1: passed. Its last line: "Ran 7 tests in 0.01s OK"' in lines
    assert '  step 3: passed. Its last line: "Ran 11 tests in 0.02s OK"' in lines
    assert "Tests: none." not in lines


def test_a_run_with_no_test_run_says_the_routers_own_words():
    text = mt.job_answer(run_doc(tests=auto.NO_TESTS, step_tests=[]), "M")
    assert f"{auto.NO_TESTS}." in text.splitlines()


def test_a_routed_job_keeps_its_own_line():
    text = mt.job_answer(kit.show(), "M")
    assert 'Tests: passed (exit 0). Its last line: "Ran 9 tests in 0.004s OK"' in text.splitlines()


def test_the_runs_view_gives_each_passed_steps_last_test_line():
    by_step = {1: [{"outcome": "failed", "summary": "FAILED (failures=1)"}, {"outcome": "passed", "summary": "OK 7"}],
               2: [{"outcome": "passed", "summary": "OK 9"}], 3: []}
    assert auto.last_tests(by_step) == [{"step": 1, "outcome": "passed", "summary": "OK 7"},
                                        {"step": 2, "outcome": "passed", "summary": "OK 9"}]


def test_the_sum_reads_three_runs_across_three_steps():
    runs = {k: [{"outcome": "passed", "summary": "OK", "command": ["python3", "-m", "unittest", "-q"]}] for k in (1, 2, 3)}
    assert auto.tests_sum(runs) == SUM
