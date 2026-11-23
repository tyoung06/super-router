"""MCP brief 3, row 4: the night record and the run-on numbers (`sr auto --on --budget --allowance --attempts --tiers
[--usage -- '<words>']`, all or none), the budget counted without the fix tasks, and the evening check on the dry run
(`--evening`), refusing what is certain to stop the night and warning on the rest (the owner's answer 3). Fakes only (a
throwaway git project under tmp); no model call."""
import pytest

from router import __main__ as cli
from router import auto, evening, log, night, plan, projects, projtest, receipt, testrun
from tests.helpers import fake_label
from tests.test_auto_run import LOADED, STEP1, STEP2, _approved, _route_plan
from tests.test_filemode_flow import CODE, CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_loop import Clock, Webhook
from tests.test_relay import CONFIG, ROSTER, Chat

NIGHT = {"budget": 30, "allowance": 2, "attempts": 1, "tiers": 3}


def _on(conn, *, flags=None, usage=None, dry_run=False, evening_=False, worker=None, chatgpt=None):
    clock, hook = Clock(), Webhook()
    out = receipt.Receipt()
    code = cli.cmd_auto(["garden"], conn=conn, config=CONFIG, roster=ROSTER, loaded=LOADED, environ={}, settings_paths=[],
                        label=fake_label(CODE), post=hook.post, worker=worker or CopyWorker(STEP1, STEP2),
                        chatgpt=chatgpt or Chat("PASS", "PASS", "PASS", "PASS"), codex_login=lambda: True,
                        fetch=hook.fetch, close=hook.close, sleep=clock.sleep, clock=clock,
                        files_ready=lambda: (True, None), on=True, dry_run=dry_run, out=out,
                        night_flags=flags or {}, usage=usage is not None, text=usage, evening=evening_)
    runs = [r for r in log.recent_tasks(conn, 50) if r["mode"] == "auto"]
    return code, out, runs[0] if runs else None


@pytest.fixture
def tests_pass(monkeypatch):
    monkeypatch.setattr(testrun, "available", lambda: True)
    monkeypatch.setattr(projtest, "RUNNER", lambda copy, words, **kw: testrun.Result(0, "passed", "OK", "Ran 6 tests\n\nOK"))


# ---------- the numbers ----------

@pytest.mark.parametrize("steps, calls", [(4, 2), (5, 4), (12, 6), (24, 12), (3, 2), (1, 2), (0, 0)])
def test_the_suggested_allowance(steps, calls):
    assert night.suggested_allowance(steps) == calls


def test_the_allowance_reads_as_calls_and_about_attempts():
    assert night.allowance_words(12) == "12 calls, about 6 fix attempts"
    assert night.allowance_words(2) == "2 calls, about 1 fix attempt"


@pytest.mark.parametrize("over, words", [
    ({"attempts": 0}, "--attempts is 1 to 5, not 0"), ({"attempts": 6}, "--attempts is 1 to 5, not 6"),
    ({"tiers": 4}, "--tiers is 1 to 3, not 4"), ({"tiers": 0}, "--tiers is 1 to 3, not 0"),
    ({"allowance": -1}, "--allowance is at least 0"), ({"budget": 0}, "--budget is at least 1"),
    ({"budget": None}, "all or none: --budget missing"),
])
def test_a_bad_number_is_refused_with_nothing_written(project, conn, runner, over, words):
    _route_plan(conn, _approved(conn))
    before = conn.execute("SELECT count(*) FROM tasks").fetchone()[0]
    code, out, run = _on(conn, flags={**NIGHT, **over})
    assert code == 2 and words in out.message and out.code == "usage"
    assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == before


def test_usage_words_are_one_line_of_80_characters_never_a_key():
    assert night.usage_words("41% of the week") == "41% of the week"
    for bad in ("x" * 81, "two\nlines", "sk-" + "a" * 40):
        with pytest.raises(night.NightError):
            night.usage_words(bad)
    with pytest.raises(night.NightError, match="--usage goes with the night flags"):
        night.numbers({}, usage="41%")


def test_a_night_record_only_with_the_flags(project, conn, runner, tests_pass):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, dry_run=True)
    assert code == 0 and out.extra_any["auto"]["night"] is None
    code, out, run = _on(conn, flags=NIGHT, usage="41% of the week", dry_run=True)
    found = out.extra_any["auto"]["night"]
    assert {k: found[k] for k in ("allowance", "attempts", "tiers", "used", "usage_before", "closed")} == {
        "allowance": 2, "attempts": 1, "tiers": 3, "used": 0, "usage_before": "41% of the week", "closed": None}
    assert out.extra_any["auto"]["budget"] == 30  # his number over budget_for's


def test_the_dry_run_gives_the_routers_suggestions_beside_his(project, conn, runner):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, dry_run=True)
    doc = out.extra_any["auto"]
    assert doc["suggested"] == {"budget": doc["budget"], "allowance": 2, "attempts": 2, "tiers": 3}
    assert doc["allowance_words"] == "2 calls, about 1 fix attempt" and doc["evening"] is None


def test_a_run_turned_on_with_the_flags_carries_exactly_his_numbers(project, conn, runner, tests_pass):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags=NIGHT, usage="41% of the week")
    assert code == 0, out.message
    found = log.auto_of(run)["night"]
    assert (found["allowance"], found["attempts"], found["tiers"], found["usage_before"]) == (2, 1, 3, "41% of the week")
    assert log.auto_of(run)["budget"] == 30 and found["suggested"]["allowance"] == 2


def test_a_run_turned_on_from_the_page_has_no_night(project, conn, runner):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn)
    assert code == 0 and "night" not in log.auto_of(run)


# ---------- the budget leaves out the fix tasks ----------

def test_the_budget_counts_the_steps_calls_and_never_a_fix_tasks(project, conn, runner):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn)
    used = auto.used_calls(conn, run["task_id"])
    fix_id = "sr-20261117-230000-f1x0"
    plan_id = log.auto_of(run)["plan"]
    log.add_task(conn, fix_id, "the fix's reason", "mcp", {"status": "not_asked", "tokens": 0}, mode=auto.FIX_MODE,
                 project="garden", parent=run["task_id"], plan_step={"plan": plan_id, "step": 1})
    log.add_call(conn, f"{fix_id}-c1", fix_id, "check", "chatgpt", "done")
    assert auto.used_calls(conn, run["task_id"]) == used


# ---------- the evening check ----------

def test_a_test_command_that_cant_run_refuses_the_night_and_nothing_runs(project, conn, runner, monkeypatch):
    """#177's fault: `python` isn't on the sandboxed PATH, so the command can't start."""
    _route_plan(conn, _approved(conn))
    monkeypatch.setattr(testrun, "available", lambda: True)
    monkeypatch.setattr(projtest, "RUNNER", lambda copy, words, **kw: testrun.Result(
        None, "failed", "the test command could not start (FileNotFoundError)", ""))
    projects.set_tests("garden", ["python", "-m", "unittest", "-q"])
    code, out, run = _on(conn, flags=NIGHT, dry_run=True, evening_=True)
    ev = out.extra_any["auto"]["evening"]
    assert ev["tests"]["outcome"] == "cant_run" and ev["refusals"][0]["code"] == "cant_run"
    before = conn.execute("SELECT count(*) FROM tasks").fetchone()[0]
    code, out, run = _on(conn, flags=NIGHT)
    assert code == 2 and out.code == auto.REFUSED and "can't run" in out.message
    assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == before


@pytest.mark.parametrize("record, tail, outcome", [
    ({"outcome": "failed", "exit": 127, "summary": "zsh: command not found: python"}, "", "cant_run"),
    ({"outcome": "failed", "exit": 126, "summary": "permission denied"}, "", "cant_run"),
    ({"outcome": "timed_out", "exit": None, "summary": "timed out after 600 s"}, "", "cant_run"),
    ({"outcome": "failed", "exit": 1, "summary": "FAILED"}, "ls: x: No such file or directory", "cant_run"),
    ({"outcome": "failed", "exit": 1, "summary": "FAILED (failures=1)"}, "AssertionError: 145 != 144", "failed"),
    ({"outcome": "passed", "exit": 0, "summary": "OK"}, "Ran 6 tests", "passed"),
])
def test_the_test_outcome(record, tail, outcome):
    assert evening.tests_outcome(record, tail)["outcome"] == outcome


def test_no_test_command_cant_run():
    assert evening.tests_outcome(None, refused="garden has no test command")["outcome"] == "cant_run"


def test_a_step_naming_spec_md_is_a_warning_never_a_refusal():
    """#182's step named SPEC.md: a fix there would be tier 4, so the owner is told before the night."""
    tests = {"outcome": "passed", "words": "the tests pass at the head"}
    found = evening.check(tests=tests, steps=[(1, "Update SPEC.md's examples.", "tests pass"), (2, "Add x.py", "ok")],
                          needs=[], unmet=None, keychain_rows=[])
    assert found["refusals"] == [] and found["steps"] == [{"k": 1, "paths": ["SPEC.md"]}]
    assert any("step 1 names SPEC.md" in w for w in found["warnings"])


def test_an_unmet_need_and_a_keychain_that_cant_run_refuse_the_rest_warn():
    tests = {"outcome": "failed", "words": "the tests fail at the head: FAILED"}
    found = evening.check(tests=tests, steps=[], needs=[{"kind": "account", "what": "a seed shop login", "step": 2}],
                          unmet={"kind": "key", "words": "Before step 1: set SHOP_KEY"},
                          keychain_rows=[{"agent": "claude", "state": "cant_run", "version": "2.1.327"},
                                         {"agent": "chatgpt", "state": "not_yet", "version": "0.170.0"}])
    assert [r["code"] for r in found["refusals"]] == ["need", "keychain"]
    assert any("the tests fail at the head" in w for w in found["warnings"])
    assert any("chatgpt's command check hasn't passed on 0.170.0" in w for w in found["warnings"])
    assert any("a seed shop login" in w for w in found["warnings"])


def test_the_keychain_rows(tmp_path):
    security = tmp_path / "security"
    security.write_text("")
    journal = tmp_path / "journal.txt"
    rows = evening.keychain(["claude", "chatgpt", "cursor"], passed=lambda key, v: key == "claude_commands",
                            versions={"claude": "2.1.327", "chatgpt": "0.170.0"}, journal=journal, security=security)
    assert [(r["agent"], r["state"]) for r in rows] == [("claude", "passed"), ("chatgpt", "not_yet")]
    rows = evening.keychain(["claude"], passed=lambda k, v: True, versions={}, journal=journal,
                            security=tmp_path / "missing")
    assert rows[0]["state"] == "cant_run"


def test_the_builders_of_the_plans_teams():
    assert evening.builders(["route", "route"], {}) == ["claude"]
    presets = {name: cli.presets_mod.project_shape(p) for name, p in LOADED.presets.items()}
    assert evening.builders(["redteam"], presets) == ["claude"]


def test_the_dry_run_with_evening_holds_its_document(project, conn, runner, tests_pass):
    _route_plan(conn, _approved(conn))
    code, out, run = _on(conn, flags=NIGHT, dry_run=True, evening_=True)
    ev = out.extra_any["auto"]["evening"]
    assert code == 0 and ev["tests"]["outcome"] == "passed" and ev["refusals"] == []
    assert set(ev) == {"tests", "steps", "needs", "keychain", "refusals", "warnings"}


def test_the_log_stays_version_24():
    assert log.VERSION == 24
