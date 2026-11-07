"""The connector brief, row 7: `sr status --json` gains `connectors` (name, state, has_key, the last check and its time,
the tools with kind, the server's read-only mark and drift; never a key), and a task's JSON gains `connectors` (the
names, each planned call with its state and why, each read's size, fetch time and data file, each write's state).
`steps.chain` gets the plan call first (`tools`) when the task has connectors, and `steps.now` names it while it runs.
Every value here is fake."""
import json

import pytest

from router import __main__ as cli
from router import connectors, jsonview, log, status
from tests.fake_mcp import loopback, serve, tool  # noqa: F401 (fixtures)
from tests.fixtures import json_shapes as shapes
from tests.test_connector_plan import PLAN, TASK, _route
from tests.test_connector_reads import world  # noqa: F401 (fixture)
from tests.test_loop import Scripted

KEY = "fake-" + "status-" + "value-0123456789abcd"


def test_status_lists_each_connector_and_never_its_key(tmp_path, serve):
    fake = serve(tools=[tool("execute", "Run code.", read_only=True)], key=KEY)
    env = tmp_path / "router.env"
    env.write_text("")
    run = tmp_path / "run"
    connectors.add("prices", fake.url, "PRICES_KEY", KEY, env_path=env, run_folder=run)
    found = status.connectors_view(env_path=env, run_folder=run)
    assert found["problem"] is None and len(found["list"]) == 1
    entry = found["list"][0]
    assert entry["name"] == "prices" and entry["has_key"] is True and entry["state"] == "ok" and entry["checked_at"]
    assert entry["tools"] == [{"name": "execute", "kind": "off", "read_only": True, "drifted": None,
                               "description": "Run code."}]
    assert KEY not in json.dumps(found)
    assert shapes.check(entry, shapes.CONNECTOR) is None


def test_status_says_a_bad_connectors_file_and_lists_none(tmp_path):
    connectors.PATH.write_text("[]")
    found = status.connectors_view(env_path=tmp_path / ".env", run_folder=tmp_path / "run")
    assert found["list"] == [] and "isn't a JSON object" in found["problem"]


def test_status_without_a_file_lists_none_and_asks_no_server(tmp_path):
    assert status.connectors_view(env_path=tmp_path / ".env", run_folder=tmp_path / "run") == {"list": [], "problem": None}


def test_a_tasks_json_gives_its_connectors_calls_sizes_and_data_files(world):
    fake, conn = world
    code, out, row = _route(conn, worker=Scripted("## Calls\n- coingecko execute " + json.dumps(
        {"intent": "first", "code": "x"}) + "\n- coingecko search_docs {\"query\": \"q\"}", "the result"))
    view = jsonview.task_view(conn, log.get_task(conn, row["task_id"]))
    found = view["connectors"]
    assert found["names"] == ["coingecko"]
    first, second = found["calls"]
    assert (first["k"], first["tool"], first["state"], first["chars"]) == (1, "execute", "done", 37)
    assert first["fetched_at"] and first["data_file"] == f"tasks/{row['task_id']}/connector-1.json"
    assert (second["state"], second["why"]) == ("refused", "search_docs isn't an allowed tool of coingecko")
    assert shapes.check(found, shapes.TASK_CONNECTORS) is None


def test_a_task_without_a_connector_has_none_and_its_chain_is_unchanged():
    c = log.init_db(":memory:")
    log.add_task(c, "sr-1", "x", "cli", {"status": "ok", "label": "writing", "confidence": 0.9, "tokens": 0})
    log.set_route(c, "sr-1", agents=["claude", "chatgpt"], agent="claude", route_reason="best", skill="writing",
                  checker="chatgpt", check_state="pending")
    view = jsonview.task_view(c, log.get_task(c, "sr-1"))
    assert view["connectors"] is None and view["steps"]["chain"] is None


def test_the_chain_starts_with_the_plan_call_and_now_names_it_before_it_runs():
    c = log.init_db(":memory:")
    snap = {"coingecko": {"tools": {"execute": {"kind": "read"}}}}
    log.add_task(c, "sr-1", "x", "cli", {"status": "ok", "label": "writing", "confidence": 0.9, "tokens": 0},
                 connectors=snap)
    log.set_route(c, "sr-1", agents=["claude", "chatgpt"], agent="claude", route_reason="best", skill="writing",
                  checker="chatgpt", check_state="pending")
    steps = jsonview.task_view(c, log.get_task(c, "sr-1"))["steps"]
    assert steps["chain"] == [{"stage": None, "role": "tools", "agent": "claude"},
                              {"stage": None, "role": "do", "agent": "claude"},
                              {"stage": None, "role": "check", "agent": "chatgpt"}]
    assert steps["now"] == {"kind": "tools", "stage": None, "role": None, "agent": "claude"}
    log.add_call(c, "sr-1-tools", "sr-1", "tools", "claude", status="failed", text="limit", reason_code="plan_limit")
    log.add_call(c, "sr-1-tools-takeover", "sr-1", "tools", "chatgpt", status="done", text="## No calls",
                 resume_of="sr-1-tools")
    steps = jsonview.task_view(c, log.get_task(c, "sr-1"))["steps"]
    assert steps["chain"][0]["agent"] == "chatgpt" and steps["now"]["kind"] == "do"
