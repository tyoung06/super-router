"""The connector brief, row 5: `--connector <name>` on `sr route` and `sr relay` (refused `flag_refused` on split, plan,
auto and `--answers`), checked at intake before Jev with nothing written (unknown or down: refused; no tool allowed:
`connector_refused`; twice: `usage`); `tasks.connectors` keeps each allowed tool as of intake. The plan call is one
`calls` row of kind `tools`, Claude, before the build: the router notes, the task and the allowed tools, never memory,
a handoff, a spec, a `--from` block or fetched data; its `## Calls` / `## No calls` contract read by code, one re-ask
(`<task>-tr`), then `contract_miss`; a stopped plan call goes to ChatGPT once (`-takeover`). Fake agents and the fake
MCP server; every value here is fake."""
import json

import pytest

from router import __main__ as cli
from router import connectors, log, memory, notes, toolplan
from tests.fake_mcp import loopback, serve, tool  # noqa: F401 (fixtures)
from tests.helpers import fake_label
from tests.test_loop import Clock, Scripted, Webhook
from tests.test_relay import CONFIG, ROSTER, Chat
from tests.test_resume_run import WRITING, claude_limit

TASK = "Give the current USD price of bitcoin from CoinGecko."
LIMITS = {"calls": 5, "data": 50000, "code": 4000}
CODE = "async function run(client){ return client.coins.markets.get({vs_currency:'usd', ids:'bitcoin'}); }"
PLAN = "## Calls\n- coingecko execute " + json.dumps({"intent": "bitcoin now", "code": CODE})
EXECUTE = tool("execute", "Run code against the CoinGecko SDK.", read_only=True, required=("code", "intent"))
DOCS = tool("search_docs", "Search the docs.", read_only=True, required=("query",))
SNAP = {"coingecko": {"tools": {"execute": {"kind": "read", "description": "Run code.", "description_sha256": "x",
                                            "read_only": True, "input_schema": {"required": ["code", "intent"]}},
                                "post": {"kind": "auto", "description": "Post.", "description_sha256": "y",
                                         "read_only": False, "input_schema": {}}}}}


@pytest.fixture
def conn():
    c = log.init_db(":memory:")
    yield c
    c.close()


@pytest.fixture
def cg(tmp_path, serve, monkeypatch):
    """A keyless fake CoinGecko with `execute` allowed as a read and `search_docs` off."""
    fake = serve(tools=[EXECUTE, DOCS], answers={"execute": lambda a: '{"result": [{"current_price": 1009}]}'})
    env = tmp_path / "router.env"
    env.write_text("")
    monkeypatch.setattr(cli, "ENV_PATH", env)
    run = cli.DB_PATH.parent / "run"
    connectors.add("coingecko", fake.url, None, "", env_path=env, run_folder=run)
    connectors.set_tools("coingecko", ["execute=read"], [], env_path=env, run_folder=run)
    return fake


def _route(conn, *, worker=None, chatgpt=None, names=("coingecko",), task=TASK, **kw):
    lines, clock, hook = [], Clock(), Webhook()
    code = cli.cmd_route(task, conn=conn, config=CONFIG, roster=ROSTER, environ={}, settings_paths=[],
                         label=fake_label(WRITING), post=hook.post, worker=worker or Scripted(PLAN, "the result"),
                         chatgpt=chatgpt or Chat("PASS"), codex_login=lambda: True, fetch=hook.fetch, close=hook.close,
                         sleep=clock.sleep, clock=clock, wait=True, out=lines.append, connector_names=tuple(names), **kw)
    rows = log.recent_tasks(conn)
    return code, "\n".join(lines), rows[0] if rows else None


# ---------- the contract (pure) ----------

def test_a_plan_line_is_read_and_each_refusal_says_why():
    text = "\n".join(["## Calls",
                      "- coingecko execute " + json.dumps({"intent": "a", "code": "x"}),
                      "- other execute {\"intent\": \"a\", \"code\": \"x\"}",
                      "- coingecko search_docs {\"query\": \"q\"}",
                      "- coingecko post {\"text\": \"t\"}",
                      "- coingecko execute [1, 2]",
                      "- coingecko execute {\"intent\": \"only\"}",
                      "- coingecko execute " + json.dumps({"intent": "a", "code": "z" * 4001}),
                      "not a line at all"])
    r = toolplan.read(text, SNAP, LIMITS)
    assert r.ok and not r.none
    got = [(p.connector, p.tool, p.state, p.why) for p in r.planned]
    assert got == [("coingecko", "execute", "allowed", None),
                   ("other", "execute", "refused", "other wasn't chosen for this task"),
                   ("coingecko", "search_docs", "refused", "search_docs isn't an allowed tool of coingecko"),
                   ("coingecko", "post", "refused", toolplan.WRITES_FROM_FORM),
                   ("coingecko", "execute", "refused", "its arguments aren't one JSON object"),
                   ("coingecko", "execute", "refused", "its arguments miss code"),
                   ("coingecko", "execute", "refused", "its code is 4,001 characters, past the 4,000 limit"),
                   ("?", "?", "refused", "not a call line: - <connector> <tool> <JSON object>")]


def test_past_five_allowed_calls_the_rest_are_left_out():
    line = "- coingecko execute " + json.dumps({"intent": "a", "code": "x"})
    r = toolplan.read("## Calls\n" + "\n".join([line] * 7), SNAP, LIMITS)
    assert [p.state for p in r.planned] == ["allowed"] * 5 + ["left_out"] * 2
    assert r.planned[-1].why == "past the 5-call limit"


@pytest.mark.parametrize("text, ok, none", [("## No calls", True, True), ("Some words.\n\n## No calls\n", True, True),
                                            ("I would call execute.", False, False), ("## Calls\n\nnothing", False, False),
                                            ("", False, False)])
def test_no_calls_and_an_unreadable_answer(text, ok, none):
    r = toolplan.read(text, SNAP, LIMITS)
    assert (r.ok, r.none) == (ok, none)


def test_the_prompt_holds_the_task_the_allowed_tools_and_the_rules_and_never_a_write_as_callable():
    p = toolplan.prompt(TASK, SNAP, LIMITS, lead="NOTES\n")
    assert p.startswith("NOTES\n" + toolplan.LEAD)
    assert f"===== TASK =====\n{TASK}\n===== end task =====" in p
    assert "### coingecko execute (read: you may plan it)\nDescription: Run code.\nInput schema: " in p
    assert "### coingecko post (a write: never plan it)" in p and "430,342" in p and "4,000 characters" in p
    assert p.endswith(toolplan.FORM)


# ---------- intake ----------

def test_the_plan_call_runs_first_then_the_build_and_the_snapshot_is_kept(conn, cg):
    worker = Scripted(PLAN, "the result")
    code, out, row = _route(conn, worker=worker)
    assert code == 0, out
    calls = log.calls_for(conn, row["task_id"])
    assert [(c["kind"], c["agent"]) for c in calls][:2] == [("tools", "claude"), ("do", "claude")]
    assert calls[0]["call_id"] == f"{row['task_id']}-tools"
    snap = log.connectors_of(row)
    assert list(snap) == ["coingecko"] and list(snap["coingecko"]["tools"]) == ["execute"]
    assert snap["coingecko"]["tools"]["execute"]["description"] == "Run code against the CoinGecko SDK."
    plan_prompt = worker.prompts[0]
    assert "===== CONNECTOR TOOLS" in plan_prompt and "search_docs" not in plan_prompt
    assert "memory" not in plan_prompt.lower() and "HANDOFF" not in plan_prompt and "SPEC.md" not in plan_prompt
    assert [r["state"] for r in log.connector_calls_for(conn, row["task_id"])][:1] in (["allowed"], ["done"], ["failed"])


def test_no_calls_planned_builds_with_nothing_fetched(conn, cg):
    code, out, row = _route(conn, worker=Scripted("## No calls", "the result"))
    assert code == 0, out
    assert log.connector_calls_for(conn, row["task_id"]) == [] and cg.calls == []


def test_a_missing_contract_gets_one_reask_then_the_task_comes_back_contract_miss(conn, cg):
    worker = Scripted("I'd call execute.", "Still no form.")
    code, out, row = _route(conn, worker=worker)
    calls = log.calls_for(conn, row["task_id"])
    assert [c["call_id"] for c in calls] == [f"{row['task_id']}-tools", f"{row['task_id']}-tr"]
    assert row["status"] == "returned" and row["reason_code"] == "contract_miss" and cg.calls == []
    assert len(worker.prompts) == 2 and "Answer again in the form above." in worker.prompts[1]


def test_a_stopped_plan_call_goes_to_chatgpt_once(conn, cg):
    chat = Chat(PLAN, "PASS")
    code, out, row = _route(conn, worker=Scripted(claude_limit(), "the result"), chatgpt=chat)
    calls = log.calls_for(conn, row["task_id"])
    assert [(c["kind"], c["agent"], c["status"]) for c in calls][:3] == [("tools", "claude", "failed"),
                                                                         ("tools", "chatgpt", "done"),
                                                                         ("do", "claude", "done")]
    assert calls[1]["call_id"].endswith("-takeover") and calls[1]["resume_of"] == calls[0]["call_id"]
    assert "===== CONNECTOR TOOLS" in chat.prompts[0]


@pytest.mark.parametrize("names, code, words", [
    (("coingecko", "coingecko"), "usage", "once"),
    (("nobody",), "bad_connector", "no connector named nobody"),
])
def test_intake_refuses_a_duplicate_or_unknown_connector_before_jev_with_nothing_written(conn, cg, names, code, words):
    from router import receipt
    out = receipt.Receipt()
    hook = Webhook()
    label = fake_label(WRITING)
    result = cli.cmd_route(TASK, conn=conn, config=CONFIG, roster=ROSTER, environ={}, settings_paths=[], label=label,
                           post=hook.post, worker=Scripted(), chatgpt=Chat(), codex_login=lambda: True, out=out,
                           connector_names=names)
    assert result == 2 and out.code == code and words in "\n".join(out.lines)
    assert log.recent_tasks(conn) == [] and label.calls == []


def test_intake_refuses_a_down_connector_and_one_with_no_tool_allowed(conn, cg, serve):
    cg.status = 500
    code, out, row = _route(conn)
    assert code == 2 and "connector_down" not in out and "coingecko" in out and "HTTP 500" in out and row is None
    cg.status = None
    connectors.set_tools("coingecko", [], ["execute"], env_path=cli.ENV_PATH, run_folder=cli.DB_PATH.parent / "run")
    code, out, row = _route(conn)
    assert code == 2 and "no tool allowed" in out and row is None


def test_a_mid_task_change_in_the_file_never_changes_the_running_tasks_snapshot(conn, cg):
    code, out, row = _route(conn, worker=Scripted("## No calls", "the result"))
    connectors.set_tools("coingecko", [], ["execute"], env_path=cli.ENV_PATH, run_folder=cli.DB_PATH.parent / "run")
    assert log.connectors_of(log.get_task(conn, row["task_id"]))["coingecko"]["tools"]["execute"]["kind"] == "read"


@pytest.mark.parametrize("argv", [["split", "x", "--connector", "coingecko"],
                                  ["plan", "--project", "garden", "--connector", "coingecko", "--", "x"],
                                  ["auto", "garden", "--on", "--connector", "coingecko"],
                                  ["route", "x", "--skill", "writing", "--answers", "1", "--connector", "coingecko"]])
def test_connector_is_refused_on_split_plan_auto_and_answers(argv, capsys):
    assert cli.main(argv, platform="darwin") == 2
    out = capsys.readouterr().out
    assert "--connector" in out and "Nothing was logged or sent" in out


def test_the_plan_call_carries_the_router_notes_first_and_no_memory_block(cg):
    notes_text = "## All agents\nBe brief.\n\n## Claude\n\n## ChatGPT\n\n## Grok\n\n## Cursor\n\n## Planner\n"
    notes.PATH.write_text(notes_text)
    conn = log.init_db(cli.DB_PATH)  # a log on disk keeps the task's copy of the notes
    worker = Scripted("## No calls", "the result")
    code, out, row = _route(conn, worker=worker, chat="tray")
    assert (cli.DB_PATH.parent / "tasks" / row["task_id"]).is_dir()
    assert code == 0, out
    assert worker.prompts[0].index("Be brief.") < worker.prompts[0].index(toolplan.LEAD)
    assert memory.MARK + " memory" not in worker.prompts[0]


def test_a_plan_call_whose_process_ended_is_made_again_by_resume_with_the_same_prompt(conn, cg):
    from tests.test_loop import Webhook as Hook
    worker = Scripted("## No calls", "the result")
    code, out, row = _route(conn, worker=Scripted(PLAN, "x"))
    # a second task whose plan call's process ended: its row as `sr check` leaves it
    lines = []
    log.add_task(conn, "sr-ended", TASK, "cli", {"status": "ok", "label": "writing", "confidence": 0.9, "tokens": 0},
                 connectors=log.connectors_of(row))
    log.set_route(conn, "sr-ended", agents=ROSTER.names, agent="claude", route_reason="best", skill="writing",
                  checker="chatgpt", check_state="pending")
    log.add_call(conn, "sr-ended-tools", "sr-ended", "tools", "claude", status="failed", text="the process ended",
                 reason_code="process_ended")
    log.set_failed(conn, "sr-ended", "the process ended")
    hook = Hook()
    got = cli.cmd_resume(["sr-ended"], conn=conn, config=CONFIG, roster=ROSTER, loaded=None, environ={}, settings_paths=[],
                         post=hook.post, worker=worker, chatgpt=Chat("PASS"), codex_login=lambda: True, out=lines.append)
    calls = log.calls_for(conn, "sr-ended")
    assert [(c["call_id"], c["status"]) for c in calls][:2] == [("sr-ended-tools", "failed"), ("sr-ended-tools-resume", "done")], "\n".join(lines)
    assert worker.prompts[0].startswith(toolplan.LEAD) and "===== CONNECTOR TOOLS" in worker.prompts[0]
    assert calls[2]["kind"] == "do" and got == 0


# ---------- relay ----------

def _relay(conn, preset, *, worker=None, chatgpt=None, names=("coingecko",)):
    from tests.test_collab import LOADED
    from tests.test_relay import RelayHook
    lines, clock, hook = [], Clock(), RelayHook()
    code = cli.cmd_relay(preset, TASK, conn=conn, config=CONFIG, roster=ROSTER, loaded=LOADED, environ={},
                         settings_paths=[], post=hook.post, worker=worker or Scripted(), chatgpt=chatgpt or Chat("PASS"),
                         codex_login=lambda: True, fetch=hook.fetch, close=hook.close, sleep=clock.sleep, clock=clock,
                         wait=False, out=lines.append, connector_names=tuple(names))
    rows = log.recent_tasks(conn)
    return code, "\n".join(lines), rows[0] if rows else None


def test_a_relay_with_a_grok_stage_is_refused_too_long_with_nothing_written(conn, cg):
    before = len(cg.requests)
    code, out, row = _relay(conn, "research-build")
    assert code == 2 and "Grok stage can't carry a connector's data block" in out and row is None
    assert len(cg.requests) == before  # refused before the connector's check


def test_a_collab_relay_makes_its_plan_call_before_stage_one(conn, cg):
    worker = Scripted("## No calls", "## Plan\n1. a step", "the build")
    code, out, row = _relay(conn, "collab", worker=worker, chatgpt=Chat("amended", "PASS"))
    calls = log.calls_for(conn, row["task_id"])
    assert calls[0]["kind"] == "tools" and calls[1]["kind"] == "stage" and calls[1]["stage"] == 1, out


def test_relays_connector_flag_is_intakes_never_a_slot():
    # lift brief 1, L6 (6 Nov): `sr relay research-build --research chatgpt --connector postiz` was refused slot_refused
    from router import __main__ as cli
    rest, found = cli._take_slot_flags(["relay", "research-build", "--research", "chatgpt", "--connector", "postiz", "task"])
    assert found == [("research", "chatgpt")] and rest == ["relay", "research-build", "--connector", "postiz", "task"]
    rest, found = cli._take_slot_flags(["relay", "research-build", "--connector=postiz", "task"])
    assert found == [] and "--connector=postiz" in rest
