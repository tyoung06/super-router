"""The connector brief (row 4): log version 22 adds `tasks.connectors` (the names chosen and each allowed tool's snapshot at
intake) and the table `connector_calls` (one row per planned connector call: its connector, tool, kind, arguments,
state, why, size, times, data file and the server's id for a write). A connector call is never a `calls` row: an agent
there must be a roster agent. `sr migrate` copies the log into backups/ first, then adds both in place; every older
column and count is the same after. Every value here is fake."""
import json
import sqlite3
from datetime import datetime, timezone

import pytest

from router import __main__ as cli
from router import log
from tests.helpers import V21_SCHEMA, V22_CALLS_SCHEMA

NOW = "2026-11-06T09:00:00+00:00"
WHEN = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)


def _v21_log(path, tasks=3):
    conn = sqlite3.connect(path)
    conn.executescript(f"{V21_SCHEMA}; {V22_CALLS_SCHEMA}; {log.IDEAS_SCHEMA}; PRAGMA user_version = 21;")
    for n in range(1, tasks + 1):
        task_id = f"sr-20261106-09000{n}-ab1{n}"
        conn.execute("INSERT INTO tasks (task_id, created_at, updated_at, source, task, jev_status, skill, status, auto) "
                     "VALUES (?, ?, ?, 'cli', ?, 'ok', 'code', 'done', ?)",
                     (task_id, NOW, NOW, f"task {n}", '{"plan": "x"}' if n == 2 else None))
        conn.execute("INSERT INTO calls (call_id, task_id, kind, agent, status, sent_at, text) "
                     "VALUES (?, ?, 'do', 'claude', 'done', ?, 'result')", (task_id, task_id, NOW))
    conn.commit()
    conn.close()


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


CC_COLUMNS = ["id", "task_id", "k", "connector", "tool", "kind", "args", "state", "why", "chars", "started_at",
              "finished_at", "file", "result_id", "link"]  # lift brief 1 (rider 23): link


def test_a_new_log_is_version_22_with_connectors_and_the_connector_calls_table():
    c = log.init_db(":memory:")
    assert c.execute("PRAGMA user_version").fetchone()[0] == log.VERSION == 24
    assert _columns(c, "tasks")[-5:] == ["auto", "connectors", "playbooks", "instructions", "subagents"]
    assert _columns(c, "connector_calls") == CC_COLUMNS
    assert log.V21_COLUMNS[-1] == "auto"


def test_a_version_21_log_is_refused_until_migrated(tmp_path):
    db = tmp_path / "router.db"
    _v21_log(db)
    with pytest.raises(log.VersionError, match=r"version 21 log.*sr migrate.*version 24 \(" + log.V22_ADDED + "; " + log.V23_ADDED + "; " + log.V24_ADDED + r"\)"):
        log.init_db(db)


def test_migrate_adds_both_in_place_and_keeps_every_older_column(tmp_path, capsys):
    db = tmp_path / "router.db"
    _v21_log(db)
    done = log.migrate(db, tmp_path / "backups", now=WHEN)
    assert done["from"] == 21 and done["added"] == log.UPGRADES[21]["added"] == log.V22_ADDED + "; " + log.V23_ADDED + "; " + log.V24_ADDED
    c = sqlite3.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 24
    assert _columns(c, "tasks")[-5:] == ["auto", "connectors", "playbooks", "instructions", "subagents"] and _columns(c, "connector_calls") == CC_COLUMNS
    rows = c.execute("SELECT auto, connectors FROM tasks ORDER BY rowid").fetchall()
    assert rows == [(None, None), ('{"plan": "x"}', None), (None, None)]
    assert c.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 3
    c.close()
    with pytest.raises(log.MigrateRefused, match="already a version 24"):
        log.migrate(db, tmp_path / "backups", now=WHEN)
    assert cli.cmd_migrate(db_path=db, backups_dir=tmp_path / "backups", now=WHEN) == 2
    assert "already a version 24" in capsys.readouterr().out


def test_every_older_upgrade_lands_on_22():
    for from_version, plan in log.UPGRADES.items():
        if from_version in (22, 23):  # lift brief 1's 22 -> 23 and lift brief 3's 23 -> 24 add later columns only
            continue
        assert plan["added"].endswith(log.V22_ADDED + "; " + log.V23_ADDED + "; " + log.V24_ADDED), from_version
        assert "connector_calls" in plan["statements"] and "connectors TEXT" in plan["statements"], from_version


def test_a_tasks_connectors_and_its_connector_calls():
    c = log.init_db(":memory:")
    chosen = {"coingecko": {"tools": {"execute": {"kind": "read", "description_sha256": "ab" * 32, "read_only": True}}}}
    log.add_task(c, "sr-1", "bitcoin now", "cli", {"status": "ok", "label": "writing", "confidence": 0.9, "tokens": 0},
                 connectors=chosen)
    assert log.connectors_of(log.get_task(c, "sr-1")) == chosen
    k = log.add_connector_call(c, "sr-1", "coingecko", "execute", "read", {"intent": "x", "code": "y"}, state="allowed")
    assert k == 1
    log.finish_connector_call(c, "sr-1", 1, state="done", chars=1009, file="connector-1.json")
    log.add_connector_call(c, "sr-1", "coingecko", "search_docs", "off", {"query": "q"}, state="refused",
                           why="the tool is off")
    rows = log.connector_calls_for(c, "sr-1")
    assert [(r["k"], r["tool"], r["state"], r["chars"]) for r in rows] == [(1, "execute", "done", 1009),
                                                                            (2, "search_docs", "refused", None)]
    assert json.loads(rows[0]["args"]) == {"intent": "x", "code": "y"} and rows[0]["finished_at"] and rows[1]["why"]
    with pytest.raises(ValueError):
        log.add_connector_call(c, "sr-1", "coingecko", "execute", "maybe", {}, state="allowed")
    with pytest.raises(ValueError):
        log.add_connector_call(c, "sr-1", "coingecko", "execute", "read", {}, state="whatever")
    assert log.connectors_of(log.get_task(c, "sr-missing") or {"connectors": None}) is None
