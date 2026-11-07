"""Lift brief 2, row 6 (Q3): a stopped Claude build, revise or fix call on a file-mode task goes to ChatGPT once its build
check passed on the installed Codex, in the same copy put back to its snapshot from before the stopped call; never a
stuck stop or a process that ended, a plan task's call, versus or vote. The checker after is the next in line who is
neither the doer nor stopped, else unchecked. Once per task. Every value is fake; no model call."""
import json
from pathlib import Path

import pytest

from router import __main__ as cli
from router import chatgpt_worker, claude_worker, copies, filecalls, log, takeover
from tests.test_filemode_flow import BUILD, CopyWorker, project, route, runner  # noqa: F401 (fixtures)
from tests.test_takeover import SKILLS, _after, _route, _stop, conn, table, unchecked  # noqa: F401
from tests.test_takeover import _decide, _relay, _done

FILE_ON = {"mode": "on", "state": "none", "copy": True, "base": "abc", "branch": "main"}


@pytest.fixture
def chatgpt_writes(monkeypatch):
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")


def _file_mode(conn):
    log.set_project_files(conn, "t", FILE_ON)


def test_a_routed_claude_build_at_its_plan_limit_goes_to_chatgpt_and_cursor_checks(conn, chatgpt_writes):
    _route(conn, skill="code", agent="claude", checker="chatgpt")
    _file_mode(conn)
    _stop(conn, "t", "do", "claude")
    plan = _decide(conn, available=table(cursor=True))
    assert plan.ok and plan.to == "chatgpt" and plan.call_id == "t-takeover"
    assert _after(plan)[:4] == ("chatgpt", "chatgpt", "cursor", "pending")  # row 8: Cursor last in line
    from router import availability
    no_cursor = lambda a: availability.Availability(False, "Cursor is signed out", "signed_out") if a == "cursor" \
        else availability.YES  # noqa: E731
    out = _decide(conn, available=no_cursor)  # Cursor out too: nobody is left to check
    assert _after(out) == ("chatgpt", "chatgpt", None, "unchecked", unchecked("Claude hit its plan limit"))


def test_a_fix_round_is_taken_over_too(conn, chatgpt_writes):
    _route(conn, skill="code", agent="claude", checker="chatgpt")
    _file_mode(conn)
    _done(conn, "t", "do", "claude")
    _done(conn, "t-c1", "check", "chatgpt", text="FIX\n1. [must] x", verdict="FIX")
    _stop(conn, "t-f1", "fix", "claude", code=None)
    plan = _decide(conn)
    assert plan.ok and plan.to == "chatgpt" and plan.kind == "fix"


def test_without_chatgpts_build_check_a_file_mode_build_is_never_taken_over(conn):
    _route(conn, skill="code", agent="claude", checker="chatgpt")
    _file_mode(conn)
    _stop(conn, "t", "do", "claude")
    plan = _decide(conn)
    assert not plan.ok and plan.reason.startswith("a file-mode build call is never taken over")
    assert "ChatGPT's build check" in plan.reason and "sr resume" in plan.reason


@pytest.mark.parametrize("code", ["stuck", "process_ended"])
def test_a_stuck_stop_or_a_process_that_ended_is_never_taken_over(conn, chatgpt_writes, code):
    _route(conn, skill="code", agent="claude", checker="chatgpt")
    _file_mode(conn)
    _stop(conn, "t", "do", "claude", code=code, text="stuck: no output for 10 minutes")
    task, calls = log.get_task(conn, "t"), log.calls_for(conn, "t")
    plan = takeover.decide(task, calls, calls[-1], available=table(), skills=SKILLS)
    assert not plan.ok and "never taken over" in plan.reason


def test_a_research_build_build_stage_goes_to_chatgpt_with_nobody_left_to_check(conn, chatgpt_writes):
    from tests.test_presets_fill import LOADED
    preset = LOADED.presets["research-build"]
    _relay(conn, preset)
    _file_mode(conn)
    _done(conn, "t-s1", "stage", preset.stage(1).agent, stage=1, role="research")
    _stop(conn, "t-s2", "stage", "claude", stage=2, role="build")
    plan = _decide(conn, preset=preset)
    assert plan.ok and plan.to == "chatgpt" and plan.stage == 2


def test_a_plan_tasks_claude_call_is_never_taken_over(chatgpt_writes, monkeypatch):
    call = {"kind": "stage", "role": "plan", "agent": "claude"}
    monkeypatch.setattr(filecalls, "plan_call", lambda task, kind, role, agent: True)
    assert not takeover.file_build_takeover({}, call)
    monkeypatch.setattr(filecalls, "plan_call", lambda task, kind, role, agent: False)
    assert takeover.file_build_takeover({}, call)
    assert not takeover.file_build_takeover({}, {**call, "agent": "chatgpt"})  # only a stopped Claude build


def test_once_per_task(conn, chatgpt_writes):
    _route(conn, skill="code", agent="claude", checker="chatgpt")
    _file_mode(conn)
    _stop(conn, "t", "do", "claude")
    _stop(conn, "t-takeover", "do", "chatgpt", code=None, resume_of="t")
    task, calls = log.get_task(conn, "t"), log.calls_for(conn, "t")
    plan = takeover.decide(task, calls, calls[-1], available=table(), skills=SKILLS)
    assert not plan.ok


# ---------- end to end: the copy put back, ChatGPT's build in it ----------

class HalfThenStop(CopyWorker):
    """Claude writes half a change, then hits its plan limit."""

    def __call__(self, prompt, copy=None, **kw):
        if copy is not None and copy.write:
            (Path(copy.folder) / "half-done.txt").write_text("partial\n")
            raise claude_worker.WorkerError("plan limit on claude: You've hit your limit", code="plan_limit")
        return super().__call__(prompt, copy=copy, **kw)


def test_the_copy_goes_back_to_its_snapshot_and_chatgpt_builds_in_it(project, runner, tmp_path, monkeypatch):
    from tests.test_lift2_c1 import CopyChatGPT
    conn = log.init_db(cli.DB_PATH)
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    seen = {}
    fake = CopyChatGPT(*BUILD)
    original = fake.__call__

    def watching(prompt, *, copy, model, choice, **kw):
        seen["half"] = (Path(copy.folder) / "half-done.txt").exists()
        return original(prompt, copy=copy, model=model, choice=choice, **kw)
    monkeypatch.setattr(chatgpt_worker, "in_copy", watching)
    from tests.helpers import fake_label
    from tests.test_filemode_flow import CODE, CONFIG, ROSTER, Chat, Clock, Webhook
    from tests.test_takeover_run import Gate
    lines, clock, hook = [], Clock(), Webhook()
    code = cli.cmd_route("Fix add() in calc.py.", conn=conn, config=CONFIG, roster=ROSTER, environ={}, settings_paths=[],
                         label=fake_label(CODE), post=hook.post, worker=HalfThenStop(), chatgpt=Chat("PASS"),
                         codex_login=lambda: True, fetch=hook.fetch, close=hook.close, sleep=clock.sleep, clock=clock,
                         wait=True, out=lines.append, project="garden", files_ready=lambda: (True, None),
                         available=Gate())
    out, row = "\n".join(lines), log.recent_tasks(conn)[0]
    calls = log.calls_for(conn, row["task_id"])
    over = next((c for c in calls if takeover.is_takeover(c)), None)
    assert over is not None, out
    assert over["agent"] == "chatgpt" and seen["half"] is False  # Claude's partial work never reached ChatGPT
    assert "ChatGPT took over" in out and "Claude hit its plan limit" in out
    found = log.project_files_of(log.get_task(conn, row["task_id"]))
    assert "calc.py" in str(found["changed"]) and "half-done.txt" not in str(found["changed"])
    assert log.call_commands_of(over)["file"].endswith("-commands-chatgpt.txt")
    assert log.get_task(conn, row["task_id"])["check_state"] == "unchecked"  # Claude stopped, ChatGPT built
    conn.close()


def test_the_injected_plan_limit_reaches_a_file_mode_build_call_at_its_process_boundary(tmp_path):
    """Brief 24's SR_INJECT_PLAN_LIMIT=claude (scratch log only): the worker's `run` is the one-shot hook, and a file-mode
    builder (commands on) still stops on the limit as its stream reports one, so L3 can make the takeover happen."""
    import subprocess
    from router import plan_limit, sandbox_settings
    asked = []

    def one_shot(argv, **kw):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, **plan_limit._injected_reply("claude", argv))
    copy = filecalls.CopySpec(tmp_path, True, False, commands=True, domains=("pypi.org",))
    with pytest.raises(claude_worker.WorkerError) as e:
        claude_worker.run("Build it.", run=one_shot, copy=copy)
    assert e.value.code == plan_limit.CODE and len(asked) == 1 and "stream-json" in asked[0]
