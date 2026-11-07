"""Cleanup 3, row 2 (L2-6), exception 1a: a split's piece that fails keeps the split's copy (the split owns it). Kept apart
from test_c3_fail_copy.py because the split's `project` fixture shares its name with the routed one."""
from router import copies, log
from router.claude_worker import WorkerError
from tests.test_split_project import conn, project, registry  # noqa: F401 (fixtures)
from tests.test_split_project_flow import World, _pieces, runner  # noqa: F401 (fixtures)


def test_a_split_piece_that_fails_keeps_the_splits_copy(project, conn, runner):
    w = World(WorkerError("claude exited 1: a fake stop"), chatgpt=())
    row = w.split(conn)
    one = log.get_task(conn, _pieces(conn, row)[0]["task_id"])
    assert one["status"] == "failed"
    assert copies.exists(row["task_id"]) and copies.history_of(row["task_id"]).exists()
    assert log.project_files_of(log.get_task(conn, row["task_id"]))["copy"]
