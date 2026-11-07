"""Cleanup 3, row 2 (L2-6, Q5; rules `:626`): a task that fails with no change loses its copy and its history, except a copy
a parent owns (a split's piece, an Auto step), one with a change (the record's, or files a failed call wrote: the copy
differs from the snapshot before its newest call), one where the router can't tell (the owner's change 3: kept), and one
Resume can still use. One helper, `filecalls.after_fail`, called by `_fail` and the relay stage fail. Real git in temp
folders; fake agents; every value fake."""
from pathlib import Path

from router import __main__ as cli
from router import claude_worker, copies, filecalls, log, resume
from tests.test_filemode_flow import BUILD, CopyWorker, conn, project, relay, route, runner  # noqa: F401 (fixtures)
from tests.test_handoff_contract import HANDOFF
from tests.test_collab import LOADED
from tests.test_loop import Webhook
from tests.test_relay import CONFIG, ROSTER, Chat

NO_HANDOFF = ("Fixed nothing, and no handoff.", {})
REMOVED = "Files: no file changed; the copy is removed."


def _gone(row):
    return not copies.exists(row["task_id"]) and not copies.history_of(row["task_id"]).exists()


def _kept(row):
    return copies.exists(row["task_id"]) and copies.history_of(row["task_id"]).exists()


def test_plain_a_routed_doer_that_misses_its_contract_twice_loses_its_copy_and_history(project, conn, runner):
    code, out, row = route(conn, worker=CopyWorker(NO_HANDOFF, NO_HANDOFF))
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and "contract still missing" in row["result"]
    assert _gone(row) and log.project_files_of(row)["copy"] is False
    assert REMOVED in out


def test_an_auto_step_that_fails_keeps_the_runs_copy(project, conn, runner):
    from tests.test_auto_run import _approved, _auto, _route_plan, _steps
    plan_row = _route_plan(conn, _approved(conn))
    code, out, run = _auto(conn, worker=CopyWorker(NO_HANDOFF, NO_HANDOFF))
    step = _steps(conn, run)[0]
    assert step["status"] == "failed" and filecalls.is_piece(step)
    assert copies.exists(run["task_id"]) and copies.history_of(run["task_id"]).exists()
    assert log.project_files_of(step)["copy"] is True


def test_a_failed_plan_with_a_resumable_claude_stop_keeps_its_copy():
    """Exception 2 for a plan is `_plan_copy_after_stop`, unchanged (row 2 never touches it): pinned in test_plan_rest."""
    import inspect
    source = inspect.getsource(cli._stop_chain)
    assert "_plan_copy_after_stop(conn, task_id, preset, out)" in source


def test_a_routed_build_stopped_on_a_plan_limit_keeps_its_copy_and_resume_restores_and_runs(project, conn, runner):
    limit = claude_worker.WorkerError("plan limit on claude: You've hit your limit", code="plan_limit")
    code, out, row = route(conn, worker=CopyWorker(limit))
    row = log.get_task(conn, row["task_id"])
    calls = log.calls_for(conn, row["task_id"])
    assert row["status"] == "failed" and calls[-1]["reason_code"] == "plan_limit"
    assert _kept(row) and log.project_files_of(row)["copy"] is True
    assert f"Files: the copy is kept for sr resume {row['n']} (sr discard {row['n']} drops it)." in out
    assert resume.decide(row, calls, live=ROSTER.live).ok
    lines, worker = [], CopyWorker(BUILD)
    code = cli.cmd_resume([str(row["n"])], conn=conn, config=CONFIG, roster=ROSTER, loaded=LOADED, environ={},
                          settings_paths=[], post=Webhook().post, worker=worker, chatgpt=Chat("PASS"),
                          codex_login=lambda: True, out=lines.append)
    assert code == 0, lines
    assert log.project_files_of(log.get_task(conn, row["task_id"]))["state"] == "waiting"


def test_a_fail_after_a_build_that_changed_a_file_keeps_the_copy(project, conn, runner):
    changed = ("Fixed add, no handoff.", {"calc.py": "def add(a, b):\n    return a + b\n"})
    code, out, row = route(conn, worker=CopyWorker(changed, ("Still no handoff.", {})))
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and log.project_files_of(row)["changed"]
    assert _kept(row) and log.project_files_of(row)["copy"] is True
    assert f"sr discard {row['n']} drops the copy" in out and REMOVED not in out


class _WritesThenFails(CopyWorker):
    """A doer that writes a file, then fails with a stop Resume can't make again (no plan limit, not a process end)."""

    def __call__(self, prompt, copy=None, **kw):
        if copy is not None:
            (Path(copy.folder) / "half-done.txt").write_text("partial\n")
        raise claude_worker.WorkerError("claude exited 1: a fake stop")


def test_a_failed_call_that_wrote_a_file_before_failing_keeps_the_copy(project, conn, runner, monkeypatch):
    monkeypatch.setattr(resume, "decide", lambda *a, **k: resume._no("faked: not resumable"))
    code, out, row = route(conn, worker=_WritesThenFails())
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and not log.project_files_of(row).get("changed")
    assert _kept(row) and (copies.folder_of(row["task_id"]) / "half-done.txt").exists()
    assert f"sr discard {row['n']} drops the copy" in out


def test_a_failed_call_with_no_write_and_no_resume_loses_its_copy(project, conn, runner, monkeypatch):
    monkeypatch.setattr(resume, "decide", lambda *a, **k: resume._no("faked: not resumable"))
    code, out, row = route(conn, worker=CopyWorker(claude_worker.WorkerError("claude exited 1: a fake stop")))
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and _gone(row) and REMOVED in out


def test_cant_tell_a_call_that_failed_before_its_snapshot_keeps_the_copy(project, conn, runner, monkeypatch):
    monkeypatch.setattr(resume, "decide", lambda *a, **k: resume._no("faked: not resumable"))
    real = copies.snapshot

    def no_before(task_id, name, paths=None):
        if name.startswith("before-"):
            raise copies.CopyError("faked: the snapshot couldn't be taken")
        return real(task_id, name, paths)
    monkeypatch.setattr(copies, "snapshot", no_before)
    code, out, row = route(conn, worker=CopyWorker(NO_HANDOFF))
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and _kept(row) and REMOVED not in out
    assert f"sr discard {row['n']} drops the copy" in out


def test_cant_tell_a_compare_that_raises_keeps_the_copy(project, conn, runner, monkeypatch):
    def boom(*a, **k):  # no build changed a file, so only the fail's own compare reaches it
        raise copies.CopyError("faked: the compare failed")
    monkeypatch.setattr(copies, "same_tree", boom)
    code, out, row = route(conn, worker=CopyWorker(NO_HANDOFF, NO_HANDOFF))
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and _kept(row) and REMOVED not in out
    assert f"sr discard {row['n']} drops the copy" in out


def test_relay_a_research_build_that_fails_at_a_stage_with_no_change_loses_its_copy(project, conn, runner):
    from tests.test_relay import RelayHook, GOOD_NOTE
    hook = RelayHook(s1=GOOD_NOTE)
    code, out, row, hook = relay(conn, "research-build", worker=CopyWorker(NO_HANDOFF, NO_HANDOFF), hook=hook)
    row = log.get_task(conn, row["task_id"])
    assert row["status"] == "failed" and "relay failed at stage" in row["result"]
    assert _gone(row) and REMOVED in out
