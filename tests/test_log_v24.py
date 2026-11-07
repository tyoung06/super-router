"""Lift brief 3, row 4: log version 24 adds `tasks.subagents`, a task's sub-agent snapshot at intake ({on, max,
source}). `sr migrate` copies the log into backups/ first, then adds it in place; every older log lands on 24; an older
task reads off. Fake values."""
import sqlite3
from datetime import datetime, timezone

import pytest

from router import log
from tests.test_log_v23 import _v22_log

WHEN = datetime(2026, 11, 7, 9, 0, tzinfo=timezone.utc)


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _v23_log(path):
    _v22_log(path)
    c = sqlite3.connect(path)
    c.executescript(log._LIFT_TASK_COLUMNS + log._LIFT_CALL_COLUMNS + log._LINK_COLUMN + " PRAGMA user_version = 23;")
    c.commit()
    c.close()


def test_a_new_log_is_version_24_with_the_subagents_column():
    c = log.init_db(":memory:")
    assert c.execute("PRAGMA user_version").fetchone()[0] == log.VERSION == 24
    assert _columns(c, "tasks")[-1] == "subagents"


def test_a_version_23_log_migrates_in_place_and_its_tasks_read_off(tmp_path):
    db = tmp_path / "router.db"
    _v23_log(db)
    with pytest.raises(log.VersionError, match="version 23 log"):
        log.init_db(db)
    done = log.migrate(db, tmp_path / "backups", now=WHEN)
    assert done["from"] == 23 and done["added"] == log.V24_ADDED
    c = log.init_db(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 24 and _columns(c, "tasks")[-1] == "subagents"
    assert all(log.subagents_of(r) is None for r in c.execute("SELECT * FROM tasks"))
    c.close()


def test_every_older_upgrade_lands_on_24():
    for from_version, plan in log.UPGRADES.items():
        assert plan["added"].endswith(log.V24_ADDED), from_version
        assert "subagents TEXT" in plan["statements"], from_version


def test_a_tasks_snapshot_round_trips():
    c = log.init_db(":memory:")
    log.add_task(c, "sr-1", "t", "cli", {"status": "ok", "label": "code", "confidence": 0.9, "tokens": 0},
                 subagents={"on": True, "max": 3, "source": "task"})
    assert log.subagents_of(log.get_task(c, "sr-1")) == {"on": True, "max": 3, "source": "task"}
    c.close()
