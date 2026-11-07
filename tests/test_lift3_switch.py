"""Lift brief 3, row 4 (Q12, Q13; rules 2.62's Sub-agents): the switch (`subagents`, `subagents_max`), `sr subagents`,
`--subagents on|off` and the task's snapshot (`tasks.subagents`, log version 24), which calls get helpers, the argv and
prompt line, the watcher that counts helpers in the stream and stops the call at max+1 (`subagent_limit`, "Stopped: 4
sub-agents, your limit is 3"), never taken over, resumed once by Claude, and Auto's stop. Every value is fake."""
import io
import json
import os
import stat
import subprocess
import sys

import pytest

from router import __main__ as cli
from router import callrun, checking, claude_worker, log, receipt, resume, roles, settings, state, takeover

LIMIT = "subagent_limit"
REAL_POPEN = subprocess.Popen


# ---------- the settings ----------

@pytest.fixture
def local(tmp_path, monkeypatch):
    path = tmp_path / "lift3-settings.local.json"
    monkeypatch.setattr(settings, "LOCAL_PATH", path)
    return path


def test_missing_reads_off_and_three(local):
    assert settings.subagents() == (False, None) and settings.subagents_max() == (3, None)


@pytest.mark.parametrize("value", ["yes", True, 1, None, "ON"])
def test_any_value_but_on_or_off_reads_off_and_says_so(local, value):
    local.write_text(json.dumps({"subagents": value}))
    on, problem = settings.subagents()
    assert on is False and problem == settings.SUBAGENTS_PROBLEM and str(value) not in problem


@pytest.mark.parametrize("value", [0, -2, "3", 2.5, True])
def test_a_bad_max_reads_three_and_says_so(local, value):
    local.write_text(json.dumps({"subagents_max": value}))
    assert settings.subagents_max() == (3, settings.SUBAGENTS_MAX_PROBLEM)


def test_a_good_setting_reads_back(local):
    local.write_text(json.dumps({"subagents": "on", "subagents_max": 9999}))
    assert settings.subagents() == (True, None) and settings.subagents_max() == (9999, None)


# ---------- sr subagents ----------

def _sr_subagents(words, max_value=None):
    out = receipt.Receipt()
    code = cli.cmd_subagents(words, max_value=max_value, out=out)
    return code, out, cli._envelope(out, code)


def test_sr_subagents_on_writes_one_key_keeping_the_rest(local):
    local.write_text(json.dumps({"memory_bank": "x", "serve_port": 8786}, indent=2))
    os.chmod(local, 0o644)
    code, _out, env = _sr_subagents(["on"])
    assert code == 0
    doc = json.loads(local.read_text())
    assert list(doc) == ["memory_bank", "serve_port", "subagents"] and doc["subagents"] == "on"
    assert stat.S_IMODE(local.stat().st_mode) == 0o644
    assert env["subagents"]["setting"] == "on" and env["subagents"]["max"] == 3
    assert set(env) >= {"task_id", "n", "status", "waiting_on", "outcome", "reason_code", "exit", "message"}


def test_a_missing_file_is_made_owner_only_and_max_is_written(local):
    code, _out, env = _sr_subagents([], max_value="5")
    assert code == 0 and json.loads(local.read_text()) == {"subagents_max": 5}
    assert stat.S_IMODE(local.stat().st_mode) == 0o600 and env["subagents"]["max"] == 5


@pytest.mark.parametrize("bad", ["0", "-1", "three", "2.5"])
def test_a_bad_max_is_refused_with_nothing_written(local, bad):
    code, _out, env = _sr_subagents(["on"], max_value=bad)
    assert code == 2 and env["reason_code"] == "usage" and not local.exists()


def test_a_bad_word_is_refused(local):
    code, _out, env = _sr_subagents(["maybe"])
    assert code == 2 and env["reason_code"] == "usage"


def test_with_no_word_it_reads(local):
    code, _out, env = _sr_subagents([])
    assert code == 0 and env["subagents"]["setting"] == "off" and not local.exists()


# ---------- the flag and the snapshot ----------

def test_the_snapshot_reads_the_flag_over_the_setting(local, monkeypatch):
    local.write_text(json.dumps({"subagents": "off", "subagents_max": 4}))
    monkeypatch.setattr(cli, "SUBAGENTS_FLAG", None)
    assert cli._subagents_snapshot() == {"on": False, "max": 4, "source": "setting"}
    monkeypatch.setattr(cli, "SUBAGENTS_FLAG", "on")
    assert cli._subagents_snapshot() == {"on": True, "max": 4, "source": "task"}


@pytest.mark.parametrize("command", ["plan", "auto"])
def test_the_flag_is_refused_on_plan_and_auto(command, capsys):
    words = (["plan", "--project", "garden", "--subagents", "on", "--json", "--", "x"] if command == "plan"
             else ["auto", "garden", "--on", "--subagents", "on", "--json"])
    code = cli.main(words)
    assert code == 2
    env = json.loads(capsys.readouterr().err)
    assert env["reason_code"] == "flag_refused"


def test_older_tasks_read_off():
    assert roles.subagents_on({"subagents": None}) is False and roles.subagents_on({}) is False
    assert roles.subagents_on({"subagents": {"on": True, "max": 3, "source": "task"}}) is True


# ---------- the argv, the prompt line ----------

def test_the_prompt_line_names_the_limit():
    assert checking.subagents_line(3) == ("You may start up to 3 sub-agents with the Agent tool to work on parts of this "
                                          "side by side. Never more: the router stops this call when a sub-agent past "
                                          "3 starts, and the work is lost.")


# ---------- the watcher ----------

def _line(event):
    return json.dumps(event) + "\n"


def _agent(tid, parent=None):
    return _line({"type": "assistant", "parent_tool_use_id": parent, "message": {"content": [
        {"type": "tool_use", "id": tid, "name": "Agent", "input": {"prompt": "…"}}]}})


def test_the_watcher_lets_three_of_three_go_and_stops_the_fourth():
    w = claude_worker.SubagentWatcher(3)
    assert [w(_agent(f"t{k}")) for k in range(3)] == [None, None, None] and w.used == 3
    stop = w(_agent("t3"))
    assert isinstance(stop, callrun.SubagentLimit) and (stop.used, stop.max) == (3, 3)


def test_a_forwarded_nested_start_counts():
    w = claude_worker.SubagentWatcher(1)
    assert w(_agent("t0")) is None
    assert isinstance(w(_agent("n1", parent="t0")), callrun.SubagentLimit)


def test_a_started_helper_holds_the_result_until_its_notice():
    w = claude_worker.SubagentWatcher(3)
    w(_agent("t0"))
    w(_line({"type": "system", "subtype": "task_started", "tool_use_id": "t0", "is_backgrounded": True}))
    assert w.pending() == 1
    w(_line({"type": "system", "subtype": "task_notification", "tool_use_id": "t0", "status": "completed"}))
    assert w.pending() == 0


def test_the_stop_words_and_code():
    e = claude_worker.limit_error(callrun.SubagentLimit(3, 3, stdout=""))
    assert e.code == LIMIT and str(e) == "Stopped: 4 sub-agents, your limit is 3"


def test_the_runner_stops_the_group_at_the_limit(tmp_path, monkeypatch):
    """A real child process printing four Agent starts: the watcher stops it at the fourth, before it ends by itself."""
    def popen(args, *a, **kw):
        if os.path.basename(str(list(args)[0])) not in (os.path.basename(sys.executable), "python", "python3"):
            raise RuntimeError("a test tried to start a real program")
        return REAL_POPEN(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(callrun, "STOP_WAIT_S", 1)
    script = ("import json, sys, time\n"
              "for k in range(4):\n"
              "    print(json.dumps({'type': 'assistant', 'parent_tool_use_id': None, 'message': {'content': ["
              "{'type': 'tool_use', 'id': 't%d' % k, 'name': 'Agent', 'input': {}}]}}), flush=True)\n"
              "    time.sleep(0.2)\n"
              "time.sleep(30)\n")
    with pytest.raises(callrun.SubagentLimit) as e:
        callrun.run([sys.executable, "-c", script], input="", watch=claude_worker.SubagentWatcher(3), ceiling_s=60)
    assert e.value.used == 3 and e.value.max == 3 and '"t3"' in e.value.stdout


# ---------- after the stop ----------

def test_the_limit_is_a_reason_code_and_an_outcome_and_never_covered():
    assert LIMIT in log.REASON_CODES and LIMIT in state.OUTCOMES and LIMIT not in takeover.COVERED
    assert LIMIT in resume.SAME_AGENT_STOPS and LIMIT in cli.auto.STOPS


def test_the_limit_stop_is_the_tasks_outcome():
    c = log.init_db(":memory:")
    log.add_task(c, "sr-1", "t", "cli", {"status": "ok", "label": "code", "confidence": 0.9, "tokens": 0})
    log.add_call(c, "sr-1", "sr-1", "do", "claude", status="failed", text="Stopped: 4 sub-agents, your limit is 3",
                 reason_code=LIMIT)
    log.set_failed(c, "sr-1", "Stopped: 4 sub-agents, your limit is 3")
    found = state.of(log.get_task(c, "sr-1"), log.calls_for(c, "sr-1"))
    assert found.outcome == LIMIT
    c.close()


def test_auto_stops_on_it_with_its_words():
    assert cli._auto_limit_words(2, 14, "Stopped: 4 sub-agents, your limit is 3") == (
        "step 2 (#14) stopped: 4 sub-agents, your limit is 3")


# ---------- the flow: a routed task on a file-mode project ----------

from router import filecalls  # noqa: E402
from tests.test_filemode_flow import BUILD, CopyWorker, project, route, runner  # noqa: E402,F401 (fixtures)


def _flow(monkeypatch, tmp_path, *, flag, ready=True):
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "SUBAGENTS_FLAG", flag)
    monkeypatch.setattr(cli, "SUBAGENTS_READY", lambda: (ready, None if ready else "the sub-agent check failed (x)"))
    monkeypatch.setattr(roles, "proven", _proven(ready))


def _proven(ready):
    real = roles.proven

    def proven(agent, ability, state, versions, *, role=None):
        if agent == "claude" and ability == "subagents":
            return (True, None) if ready else (False, "Claude Code 2.1.319's sub-agent check failed")
        if agent == "claude" and ability in ("files_write", "files_read"):
            return True, None
        return real(agent, ability, state, versions, role=role)
    return proven


def test_helpers_on_reach_the_builder_and_never_the_checker(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="on")
    worker = CopyWorker(BUILD, ("PASS", {}))
    code, out, row = route(conn, worker=worker)
    assert code == 0, out
    assert log.subagents_of(row) == {"on": True, "max": 3, "source": "task"}
    build = worker.calls[0]
    assert build["copy"].subagents == 3 and build["prompt"].endswith(checking.subagents_line(3))
    do, check = log.calls_for(conn, row["task_id"])[:2]
    assert "subagents" in log.call_abilities_of(do)["on"]
    assert check["kind"] == "check" and "subagents" not in (log.call_abilities_of(check) or {}).get("asked", [])
    conn.close()


def test_helpers_off_change_nothing(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="off")
    worker = CopyWorker(BUILD, ("PASS", {}))
    code, out, row = route(conn, worker=worker)
    assert code == 0, out
    assert log.subagents_of(row)["on"] is False and worker.calls[0]["copy"].subagents is None
    assert "sub-agents" not in worker.calls[0]["prompt"]
    do = log.calls_for(conn, row["task_id"])[0]
    assert "subagents" not in (log.call_abilities_of(do) or {}).get("asked", [])
    conn.close()


def test_a_failed_check_means_the_builder_runs_without_and_says_why(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="on", ready=False)
    worker = CopyWorker(BUILD, ("PASS", {}))
    code, out, row = route(conn, worker=worker)
    assert code == 0, out
    assert worker.calls[0]["copy"].subagents is None
    do = log.calls_for(conn, row["task_id"])[0]
    assert "sub-agent check failed" in log.call_abilities_of(do)["off"]["subagents"]
    conn.close()


def test_a_limit_stop_is_never_taken_over_and_keeps_its_copy_for_one_resume(project, runner, tmp_path, monkeypatch):
    from router import jsonview
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="on")
    stop = claude_worker.limit_error(callrun.SubagentLimit(3, 3, stdout=""))
    code, out, row = route(conn, worker=CopyWorker(stop))
    calls = log.calls_for(conn, row["task_id"])
    assert [(c["kind"], c["reason_code"]) for c in calls] == [("do", LIMIT)]
    assert not any(c["call_id"].endswith("-takeover") for c in calls)
    assert "Stopped: 4 sub-agents, your limit is 3 on claude. Run: sr resume" in out
    view = jsonview.task_view(conn, log.get_task(conn, row["task_id"]))
    assert view["outcome"] == LIMIT and view["resume"]["ok"] is True
    assert cli.copies.exists(row["task_id"])
    conn.close()


def test_a_sub_agents_commands_go_in_the_calls_commands_file():
    from router import commandlog
    events = [json.loads(_agent("t0")),
              {"type": "assistant", "parent_tool_use_id": "t0", "message": {"content": [
                  {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
              {"type": "user", "parent_tool_use_id": "t0", "message": {"content": [
                  {"type": "tool_result", "tool_use_id": "b1", "is_error": False, "content": "3 passed"}]}}]
    found = commandlog.commands_of(events)
    assert found == [{"command": "pytest -q", "description": None, "error": False, "exit": 0, "output": "3 passed",
                      "escape": False, "helper": True}]
    assert "# by a sub-agent" in commandlog.render(found)
