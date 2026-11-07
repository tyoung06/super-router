"""Lift brief 1, row 2 (rules 2.60, Limits; the owner's Q3 and Q4): a call with no new stream line for `stuck_minutes` is
stopped (router/callrun.py) and its row fails with `reason_code` `stuck`: the task comes back to the owner ("Stuck: no
output for 10 minutes"), it is never taken over, it is resumed once by hand by the same agent (as a process-ended stop),
and an Auto run stops on it. `SR_INJECT_STUCK=<agent>` (test-only, refused on the real log) swaps that agent's next call
for a process that prints one stream event and goes silent, so the watcher and the group stop run for real. Fakes only."""
import os
import subprocess
import sys

import pytest

from router import __main__ as cli
from router import callrun, claude_worker, jsonview, log, plan_limit, receipt, resume, state, takeover
from tests.helpers import fake_label
from tests.test_loop import Clock, Scripted, Webhook
from tests.test_resume_process_ended import ROSTER, _decide, _routed
from tests.test_resume_run import _resume
from tests.test_takeover_run import POEM, _calls, _route
from tests.test_routing_availability import jev

STUCK = callrun.STUCK
WORDS = "stuck: no output for 10 minutes"
REAL_POPEN = subprocess.Popen


@pytest.fixture
def conn():
    c = log.init_db(":memory:")
    yield c
    c.close()


def _stuck(conn, tid, call_id, kind, agent):
    log.add_call(conn, call_id, tid, kind, agent, status="failed", text=WORDS, reason_code=STUCK)
    log.set_failed(conn, tid, WORDS)


# ---------- the vocabulary ----------

def test_stuck_is_a_reason_code_and_an_outcome():
    assert STUCK in log.REASON_CODES and STUCK in state.OUTCOMES
    assert STUCK not in takeover.COVERED
    assert callrun.stuck_words(600) == WORDS and callrun.stuck_words(60) == "stuck: no output for 1 minute"


def test_a_stuck_stop_is_the_tasks_outcome(conn):
    _routed(conn)
    _stuck(conn, "sr-1", "sr-1", "do", "claude")
    found = state.of(log.get_task(conn, "sr-1"), log.calls_for(conn, "sr-1"))
    assert (found.waiting_on, found.outcome) == (None, STUCK)


# ---------- the worker ----------

def test_the_worker_turns_the_watcher_into_a_stuck_failure():
    def stuck_run(argv, **kw):
        raise callrun.Stuck(argv, 600, stdout="{}")
    with pytest.raises(claude_worker.WorkerError) as e:
        claude_worker.run("a task", run=stuck_run)
    assert e.value.code == STUCK and str(e.value) == WORDS


# ---------- never taken over; the task comes back ----------

def test_a_stuck_first_call_is_never_taken_over_and_comes_back_with_resume(conn):
    failed = claude_worker.WorkerError(WORDS, code=STUCK)
    code, out, row, *_ = _route(conn, POEM, "writing", worker=Scripted(failed))
    assert row["status"] == "failed" and _calls(conn, row["task_id"]) == [("t", "do", "claude", "failed", STUCK, None)]
    assert f"Stuck on claude: no output for 10 minutes. Run: sr resume {row['n']}  (claude makes the call again)" in out
    view = jsonview.task_view(conn, log.get_task(conn, row["task_id"]), live=ROSTER.live)
    assert view["outcome"] == STUCK and view["resume"]["ok"] is True


# ---------- resumed once, by the same agent ----------

def test_a_stuck_call_is_made_again_by_the_same_agent_once(conn):
    _routed(conn)
    _stuck(conn, "sr-1", "sr-1", "do", "claude")
    plan = _decide(conn)
    assert (plan.ok, plan.substitute, plan.kind, plan.call_id) == (True, "claude", "do", "sr-1-resume")
    assert resume.describe(log.get_task(conn, "sr-1"), plan)[0].endswith("stopped: stuck: no output for 10 minutes.")
    log.add_call(conn, "sr-1-resume", "sr-1", "do", "claude", status="failed", text=WORDS, reason_code=STUCK,
                 resume_of="sr-1")
    again = _decide(conn)
    assert not again.ok and again.code == "already_used"


def test_sr_resume_runs_the_stuck_call_again_with_claude(conn):
    failed = claude_worker.WorkerError(WORDS, code=STUCK)
    code, out, row, *_ = _route(conn, POEM, "writing", worker=Scripted(failed))
    code, out, row, worker, _ = _resume(conn, row, worker=Scripted("Two lines."))
    assert code == 0 and row["status"] == "done"
    assert [(c["call_id"].replace(row["task_id"], "t"), c["agent"], c["status"]) for c in log.calls_for(conn, row["task_id"])][:2] == [
        ("t", "claude", "failed"), ("t-resume", "claude", "done")]


# ---------- the inject hook ----------

def test_the_hook_is_refused_on_the_real_log(tmp_path):
    with pytest.raises(plan_limit.InjectRefused):
        plan_limit.stuck_hook("chatgpt", tmp_path / "router.db", root=tmp_path)
    git = lambda *a, **k: subprocess.CompletedProcess(a, 0, str(tmp_path / ".git") + "\n", "")  # noqa: E731
    with pytest.raises(plan_limit.InjectRefused):  # router.db in the main checkout
        plan_limit.stuck_hook("claude", tmp_path / "router.db", root=tmp_path, run=git)
    with pytest.raises(plan_limit.InjectRefused):  # git can't say: fails closed
        plan_limit.stuck_hook("claude", tmp_path / "scratch.db", root=tmp_path,
                              run=lambda *a, **k: subprocess.CompletedProcess(a, 128, "", "not a git repository"))


def test_the_hook_swaps_the_next_call_for_a_silent_process(tmp_path, monkeypatch):
    def popen(args, *a, **kw):
        if os.path.basename(str(list(args)[0])) not in ("python", "python3", os.path.basename(sys.executable), "ps", "lsof"):
            raise RuntimeError("a test tried to start a real program")
        return REAL_POPEN(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(callrun, "STOP_WAIT_S", 1)
    wrap = plan_limit.stuck_hook("claude", tmp_path / "router.db", root=tmp_path,
                                 run=lambda *a, **k: subprocess.CompletedProcess(a, 0, str(tmp_path / "main" / ".git"), ""))
    run = wrap(callrun.runner(stuck_s=1))
    with pytest.raises(callrun.Stuck) as e:
        run(["claude", "-p"], input="the prompt", capture_output=True, text=True, timeout=60, env=dict(os.environ))
    pid = int((tmp_path / "run" / "inject-stuck-claude.pid").read_text())
    assert e.value.stdout.startswith('{"type": "system"') and not callrun.alive(pid)
    ran = run([sys.executable, "-c", 'print(\'{"type": "result", "result": "ok"}\')'], input="", timeout=30)
    assert ran.returncode == 0  # one call only: the next goes through


# ---------- Auto ----------

def test_an_auto_step_that_is_stuck_stops_the_run_with_its_words():
    assert "stuck" in cli.auto.STOPS
    assert cli._auto_stuck_words(3, 12, WORDS) == "step 3 (#12) stuck: no output for 10 minutes"

