"""MCP brief 3, row 1 (A14): a blocked routed or relay task's copy follows Cleanup 3's `after_fail` rule: removed with
its history unless it holds a change (the record's, or files written since the newest call's snapshot), the router can't
tell, a parent owns it, or Resume can use it. Real git in temp folders; fake agents; every value fake."""
from router import copies, filecalls, log
from tests.test_c3_fail_copy import _gone, _kept
from tests.test_filemode_flow import BUILD, CopyWorker, conn, project, route, runner  # noqa: F401 (fixtures)
from tests.test_handoff_contract import HANDOFF
from tests.test_relay import Chat

BLOCKED = "BLOCKED: the notes from yesterday's meeting"
NOTHING = ("Nothing needed changing.\n\n" + HANDOFF, {})


def test_a_blocked_task_with_no_change_loses_its_copy_and_history(project, conn, runner):
    code, out, row = route(conn, worker=CopyWorker(NOTHING), chatgpt=Chat(BLOCKED))
    row = log.get_task(conn, row["task_id"])
    assert (row["status"], row["check_state"]) == ("failed", "blocked"), out
    assert _gone(row), out
    assert log.project_files_of(row)["copy"] is False


def test_a_blocked_task_with_a_change_keeps_it_for_discard(project, conn, runner):
    code, out, row = route(conn, worker=CopyWorker(BUILD), chatgpt=Chat(BLOCKED))
    row = log.get_task(conn, row["task_id"])
    assert row["check_state"] == "blocked" and _kept(row)
    assert "the check was blocked" in out


def test_a_blocked_task_whose_copy_changed_after_its_record_keeps_it(project, conn, runner, monkeypatch):
    """The record says nothing changed, but the copy differs from the newest call's snapshot: kept, as after_fail keeps."""
    real = filecalls._changed_since_snapshot
    monkeypatch.setattr(filecalls, "_changed_since_snapshot", lambda owner, calls: True)
    code, out, row = route(conn, worker=CopyWorker(NOTHING), chatgpt=Chat(BLOCKED))
    row = log.get_task(conn, row["task_id"])
    assert _kept(row), out
    monkeypatch.setattr(filecalls, "_changed_since_snapshot", real)


def test_a_blocked_task_the_router_cant_read_keeps_its_copy(project, conn, runner, monkeypatch):
    monkeypatch.setattr(filecalls, "_changed_since_snapshot", lambda owner, calls: None)
    code, out, row = route(conn, worker=CopyWorker(NOTHING), chatgpt=Chat(BLOCKED))
    row = log.get_task(conn, row["task_id"])
    assert _kept(row), out
    assert copies.exists(row["task_id"])


def test_a_blocked_copy_whose_files_changed_since_the_builds_snapshot_reads_as_changed(project, conn, runner, monkeypatch):
    """The real compare: a file written into the copy after the build call's snapshot is a change, so the copy stays."""
    real_deliver = filecalls.after_blocked

    def write_then(conn_, task_id, out=print):
        (copies.folder_of(task_id) / "late.txt").write_text("written after the build\n")
        return real_deliver(conn_, task_id, out)
    monkeypatch.setattr(filecalls, "after_blocked", write_then)
    code, out, row = route(conn, worker=CopyWorker(NOTHING), chatgpt=Chat(BLOCKED))
    row = log.get_task(conn, row["task_id"])
    assert _kept(row) and "the check was blocked" in out, out
