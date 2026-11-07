"""Lift brief 1, row 3: log version 23 adds, as each was when it ran, `calls.abilities` (asked, on, off with why),
`calls.commands` ({ran, failed, file}), `calls.page_reads` (each address and size), `tasks.playbooks` (names and hashes at
intake), `tasks.instructions` (which files, characters, hashes, how they were sent) and `connector_calls.link` (rider 23).
`sr migrate` copies the log into backups/ first, then adds them in place; every older log lands on 23. Fake values."""
import sqlite3
from datetime import datetime, timezone

import pytest

from router import log
from tests.helpers import V22_SCHEMA
from tests.test_log_v22 import _v21_log

WHEN = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _v22_log(path):
    _v21_log(path)
    c = sqlite3.connect(path)
    c.executescript(" ALTER TABLE tasks ADD COLUMN connectors TEXT; " + log.CONNECTOR_CALLS_SCHEMA_V22.strip()
                    + "; PRAGMA user_version = 22;")
    c.commit()
    c.close()


def test_a_new_log_is_version_23_with_the_lift_columns():
    c = log.init_db(":memory:")
    assert c.execute("PRAGMA user_version").fetchone()[0] == log.VERSION == 24
    assert _columns(c, "tasks")[-4:] == ["connectors", "playbooks", "instructions", "subagents"]
    assert _columns(c, "calls")[-3:] == ["abilities", "commands", "page_reads"]
    assert _columns(c, "connector_calls")[-1] == "link"
    assert V22_SCHEMA.count("playbooks") == 0


def test_a_version_22_log_migrates_in_place(tmp_path):
    db = tmp_path / "router.db"
    _v22_log(db)
    with pytest.raises(log.VersionError, match="version 22 log"):
        log.init_db(db)
    done = log.migrate(db, tmp_path / "backups", now=WHEN)
    assert done["from"] == 22 and done["added"] == log.V23_ADDED + "; " + log.V24_ADDED
    c = sqlite3.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 24
    assert _columns(c, "calls")[-3:] == ["abilities", "commands", "page_reads"] and _columns(c, "connector_calls")[-1] == "link"
    assert c.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 3
    c.close()


def test_a_version_21_log_lands_on_23(tmp_path):
    db = tmp_path / "router.db"
    _v21_log(db)
    done = log.migrate(db, tmp_path / "backups", now=WHEN)
    assert done["from"] == 21
    c = sqlite3.connect(db)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 24
    assert _columns(c, "tasks")[-4:] == ["connectors", "playbooks", "instructions", "subagents"]
    assert _columns(c, "connector_calls")[-1] == "link"
    c.close()


def test_every_older_upgrade_lands_on_23():
    for from_version, plan in log.UPGRADES.items():
        if from_version == 23:  # lift brief 3's 23 -> 24 adds later columns only
            continue
        assert plan["added"].endswith(log.V23_ADDED + "; " + log.V24_ADDED), from_version
        assert "playbooks TEXT" in plan["statements"], from_version


def test_a_calls_abilities_commands_and_page_reads_and_a_tasks_playbooks_and_instructions():
    c = log.init_db(":memory:")
    log.add_task(c, "sr-1", "t", "cli", {"status": "ok", "label": "code", "confidence": 0.9, "tokens": 0},
                 playbooks=[{"name": "break-ui", "sha256": "ab" * 32}],
                 instructions=[{"file": "CLAUDE.md", "chars": 120, "sha256": "cd" * 32, "sent": "pointer"}])
    row = log.get_task(c, "sr-1")
    assert log.playbooks_of(row)[0]["name"] == "break-ui" and log.instructions_of(row)[0]["sent"] == "pointer"
    abilities = {"role": "builder", "asked": ["files_write", "commands"], "on": ["files_write"],
                 "off": {"commands": "x"}}
    log.add_call(c, "sr-1", "sr-1", "do", "claude", status="done", text="ok", abilities=abilities,
                 commands={"ran": 3, "failed": 1, "file": "01-commands-claude.txt"},
                 page_reads=[{"url": "https://example.com/", "chars": 528}])
    call = log.calls_for(c, "sr-1")[0]
    assert log.call_abilities_of(call) == abilities
    assert log.call_commands_of(call) == {"ran": 3, "failed": 1, "file": "01-commands-claude.txt"}
    assert log.call_page_reads_of(call) == [{"url": "https://example.com/", "chars": 528}]
    k = log.add_connector_call(c, "sr-1", "postiz", "integrationSchedulePostTool", "write", {}, state="waiting")
    log.finish_connector_call(c, "sr-1", k, state="made", result_id="post-1", link="https://platform.postiz.com/p/1")
    assert log.connector_calls_for(c, "sr-1")[0]["link"] == "https://platform.postiz.com/p/1"
