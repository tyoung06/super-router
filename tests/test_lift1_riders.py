"""Lift brief 1, row 1 (the riders, router half): 30 the check's "sent on" line names the Mac's time zone; 32 `sr migrate`'s
backup copy leaves no -shm or -wal beside it; 34 a passed change still waiting to land is marked "not landed yet" among
the newest 3; 24 each connector write's raw answer, redacted, in its own file; 25 the tool plan names the account list when
a write tool is chosen; 26 the writes' states on a project's handoff entry; 42 `sr memory rebuild --yes`. Every value is
fake."""
import json
import os
import sqlite3
from types import SimpleNamespace

import pytest

from router import __main__ as cli
from router import checking, connread, log, memory, toolplan
from tests.fake_hindsight import FakeHindsight
from tests.test_connector_writes import GOOD, READ, _route, _writes, postiz  # noqa: F401 (fixture)
from tests.test_connector_plan import Scripted
from tests.test_memory_block import _done
from tests.fake_mcp import ACCOUNTS, made_post, post_tool, serve, tool, loopback  # noqa: F401 (fixtures)


# ---------- 30: the time zone on the "sent on" line ----------

def test_sent_on_names_the_local_date_and_the_zone(monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    __import__("time").tzset()
    try:
        assert memory.local_zone() == "America/Los_Angeles"
        assert memory.sent_on("2026-11-07T03:00:00+00:00") == "2026-11-06 (America/Los_Angeles)"
    finally:
        monkeypatch.delenv("TZ")
        __import__("time").tzset()


def test_without_tz_the_zone_comes_from_localtime(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(memory.os.path, "realpath", lambda p: "/var/db/timezone/zoneinfo/Europe/Paris")
    assert memory.local_zone() == "Europe/Paris"
    monkeypatch.setattr(memory.os.path, "realpath", lambda p: "/somewhere/else")
    assert memory.local_zone()  # the abbreviation, never empty


def test_the_check_prompts_sent_on_line_carries_the_zone():
    line = checking.SENT_ON_LINE.format(date=memory.sent_on("2026-11-06T12:00:00+00:00"))
    assert line.startswith("The task was sent on 20") and line.endswith(f"({memory.local_zone()}).")


# ---------- 32: the migrate's backup leaves no -shm or -wal ----------

def test_the_upgrade_backup_has_no_shm_or_wal_beside_it(tmp_path):
    from tests.test_log_v22 import _v21_log
    db = tmp_path / "router.db"
    _v21_log(db)
    c = sqlite3.connect(db)
    c.execute("PRAGMA journal_mode=WAL")
    c.close()
    done = log.migrate(db, tmp_path / "backups")
    backup = done["backup"]
    assert backup.exists()
    assert not backup.with_name(backup.name + "-wal").exists()
    assert not backup.with_name(backup.name + "-shm").exists()


# ---------- 34: "not landed yet" among the newest 3 ----------

def test_a_passed_change_waiting_to_land_is_marked_not_landed_in_the_newest_three():
    conn = log.init_db(":memory:")
    try:
        _done(conn, "sr-1", "first task", "first result")
        log.set_project_files(conn, "sr-1", {"mode": "on", "state": "waiting"})
        row = log.get_task(conn, "sr-1")
        assert memory.storable(row)
        assert memory.entry_of(row, log.calls_for(conn, "sr-1")).status == memory.NOT_LANDED
        log.set_project_files(conn, "sr-1", {"mode": "on", "state": "landed"})
        row = log.get_task(conn, "sr-1")
        assert memory.entry_of(row, log.calls_for(conn, "sr-1")).status is None
    finally:
        conn.close()


# ---------- 24: a write's raw answer in its own file ----------

def test_each_writes_raw_answer_is_kept_redacted_in_its_own_file(postiz):
    fake, conn = postiz
    code, out, row = _route(conn, Scripted(READ, GOOD))
    assert code == 0, out
    folder = connread.data_folder(conn, row["task_id"])
    for k, state, _, _ in _writes(conn, row):
        doc = json.loads((folder / f"connector-write-{k}.json").read_text())
        assert state == "made" and doc["tool"] == "schedulePostTool" and "post-" in doc["answer"]
        assert oct(os.stat(folder / f"connector-write-{k}.json").st_mode & 0o777) == "0o600"


# ---------- 25: the plan names the account list when a write tool is chosen ----------

SNAP_READ = {"postiz": {"tools": {"integrationList": {"kind": "read", "description": "d", "input_schema": {}}}}}
SNAP_WRITE = {"postiz": {"tools": {**SNAP_READ["postiz"]["tools"],
                                   "integrationSchedulePostTool": {"kind": "write", "description": "w", "input_schema": {}}}}}
LIMITS = {"calls": 5, "data": 50_000, "code": 4_000}


def test_the_account_line_rides_only_with_a_write_tool():
    with_write = toolplan.prompt("t", SNAP_WRITE, LIMITS)
    assert toolplan.ACCOUNTS_LINE in with_write
    assert with_write.index(toolplan.ACCOUNTS_LINE) < with_write.index(toolplan.FORM)
    assert toolplan.ACCOUNTS_LINE not in toolplan.prompt("t", SNAP_READ, LIMITS)
    assert toolplan.ACCOUNTS_LINE in toolplan.reask_prompt("t", SNAP_WRITE, LIMITS)


# ---------- 26: the writes' states on the entry ----------

def test_the_drafts_line_counts_each_state():
    rows = [{"kind": "auto", "state": "made", "why": None}, {"kind": "auto", "state": "made", "why": None},
            {"kind": "write", "state": "refused", "why": "no account"}, {"kind": "read", "state": "done", "why": None},
            {"kind": "write", "state": "refused", "why": toolplan.WRITES_FROM_FORM}]
    assert connread.states_line(rows) == "Drafts: 2 made, 1 refused"
    assert connread.states_line([{"kind": "read", "state": "done", "why": None}]) is None


def test_the_entry_gets_the_drafts_line(monkeypatch):
    conn = log.init_db(":memory:")
    try:
        _done(conn, "sr-1", "first task", "first result\n\n## Handoff\nProduced: x\nStatus: y\nNext: z")
        conn.execute("UPDATE tasks SET project = 'garden', chat = NULL WHERE task_id = 'sr-1'")
        conn.commit()
        log.add_connector_call(conn, "sr-1", "postiz", "schedulePostTool", "auto", {}, state="made")
        log.add_connector_call(conn, "sr-1", "postiz", "schedulePostTool", "auto", {}, state="refused", why="no account")
        seen = {}
        monkeypatch.setattr(cli.projects, "folder_of", lambda name: "/nowhere")
        monkeypatch.setattr(cli.landing, "write_entry",
                            lambda conn, folder, n, entry, journal_dir: seen.setdefault("entry", entry)
                            and SimpleNamespace(lines=1, block_start=0, warning=None))
        cli._project_entry(conn, "sr-1", lambda line: None)
        assert seen["entry"].endswith("\nDrafts: 1 made, 1 refused")
    finally:
        conn.close()


# ---------- 42: sr memory rebuild --yes ----------

def test_rebuild_yes_answers_its_question(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(cli, "_memory_rebuild", lambda client, **kw: asked.append(kw["ask"]("q? ")) or 0)
    monkeypatch.setattr(cli.settings, "memory_mode", lambda: "auto")
    code = cli.cmd_memory(["rebuild"], request=None, environ={}, home=tmp_path, popen=None, sleep=None, clock=None,
                          kill=None, db_path=tmp_path / "router.db", ask=None, yes=True, out=lambda line: None)
    assert code == 0 and asked == ["y"]


def test_the_memory_parser_takes_yes():
    args = cli._parser(None, quiet=True).parse_args(["memory", "rebuild", "--yes"])
    assert args.yes is True
