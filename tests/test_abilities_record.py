"""Lift brief 1, row 3: every call row keeps its abilities as it ran (`calls.abilities`: role, asked, on, off with why);
`sr show` and the card give one line for a call that ran with less than its role allows; status gives each agent's
abilities and their proof. Fakes only."""
import json
from datetime import datetime, timezone

import pytest

from router import __main__ as cli
from router import jsonview, log, roles, status
from tests.test_loop import Scripted
from tests.test_takeover_run import POEM, _route


@pytest.fixture
def conn():
    c = log.init_db(":memory:")
    yield c
    c.close()


def test_a_routed_call_keeps_its_role_and_abilities(conn):
    code, out, row, *_ = _route(conn, POEM, "writing", worker=Scripted("Two lines."))
    calls = log.calls_for(conn, row["task_id"])
    do, check = calls[0], calls[1]
    assert log.call_abilities_of(do)["role"] == "answer" and log.call_abilities_of(do)["asked"] == ["search"]
    assert log.call_abilities_of(check)["role"] == "judge"
    assert "commands" not in log.call_abilities_of(check)["asked"]


def test_the_json_and_sr_show_give_the_line_for_less(conn, capsys):
    log.add_task(conn, "sr-1", "t", "cli", {"status": "ok", "label": "code", "confidence": 0.9, "tokens": 0})
    less = {"role": "builder", "asked": ["files_write", "commands", "search", "pages"], "on": ["files_write"],
            "off": {"commands": "Claude Code 2.1.319's commands check hasn't run yet",
                    "search": "a file call without --web has no search",
                    "pages": "Claude Code 2.1.319's page-read check hasn't run yet"}}
    log.add_call(conn, "sr-1", "sr-1", "do", "claude", status="done", text="ok", abilities=less)
    view = jsonview.call_view(log.calls_for(conn, "sr-1")[0], 1)
    assert view["abilities"] == less
    assert view["less"] == ("Ran without commands: Claude Code 2.1.319's commands check hasn't run yet; "
                            "without page reads: Claude Code 2.1.319's page-read check hasn't run yet")
    assert cli._less_line_for(log.calls_for(conn, "sr-1")[0]) == view["less"]
    log.add_call(conn, "sr-1-c1", "sr-1", "check", "chatgpt", status="done", text="PASS", verdict="PASS")
    assert cli._less_line_for(log.calls_for(conn, "sr-1")[1]) is None


def test_status_gives_each_agents_abilities_and_proof(monkeypatch):
    monkeypatch.setattr(roles.search, "same_root", lambda key, entry: True)  # lift brief 3: the root's own tests elsewhere
    found = roles.agent_view("claude", {"claude_files": {"version": "2.1.319"}}, {"claude": "2.1.319"})
    assert found["files_write"] == {"on": True, "why": None}
    assert found["commands"] == {"on": False, "why": "Claude Code 2.1.319's commands check hasn't run yet"}
    assert roles.agent_view("chatgpt", {}, {"chatgpt": "0.162.1"})["commands"] == {
        "on": False, "why": "Codex 0.162.1's build check hasn't run yet"}  # lift brief 2, row 2



def test_status_cards_carry_the_abilities(conn, tmp_path):
    cards = status.agents_view(conn, None, {}, {}, {"claude": "2.1.319"}, tmp_path / "probe_state.json",
                               datetime(2026, 11, 6, tzinfo=timezone.utc))
    claude = next(c for c in cards if c["name"] == "claude")
    assert claude["abilities"]["commands"] == {"on": False, "why": "Claude Code 2.1.319's commands check hasn't run yet"}
