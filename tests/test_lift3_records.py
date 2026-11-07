"""Lift brief 3, row 5 (Q14, Q17): each call's `subagents {used, max, refused}` beside its `subagents` ability in
`calls.abilities`; every Claude call's `tokens` ({input, output, cache_read, cache_creation, total}, summed over the result's
`modelUsage`) and `turns` (`num_turns`) in its served record; status's `subagents {setting, max, ready, why}`; a call's
`subagents` and `tokens` in `sr show --json` alone, never `sr log --json`. Every value is fake."""
import json

from router import __main__ as cli
from router import claude_worker, jsonview, log, models, status
from tests.test_lift3_switch import _flow
from tests.test_filemode_flow import BUILD, CopyWorker, project, route, runner  # noqa: F401 (fixtures)

RESULT = {"type": "result", "subtype": "success", "result": "done", "num_turns": 2,
          "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 12, "outputTokens": 1643, "cacheReadInputTokens": 35937,
                                               "cacheCreationInputTokens": 25084, "costUSD": 0.1},
                         "claude-haiku-5-5": {"inputTokens": 10, "outputTokens": 5, "cacheReadInputTokens": 0,
                                              "cacheCreationInputTokens": 0}}}


def test_a_claude_calls_served_record_has_its_tokens_and_turns():
    choice = models.Choice("claude", "claude-sonnet-5-5")
    second = {**RESULT, "num_turns": 1}  # Phase 0's P33: a backgrounded helper adds a turn and a second result
    served = models.claude_served([{"type": "system", "subtype": "init", "model": "claude-sonnet-5-5"}, RESULT, second],
                                  choice)
    assert served["tokens"] == {"input": 22, "output": 1648, "cache_read": 35937, "cache_creation": 25084,
                                "total": 22 + 1648 + 35937 + 25084}
    assert served["turns"] == 2


def test_no_result_means_no_tokens():
    served = models.claude_served([], models.Choice("claude", "sonnet"))
    assert served["tokens"] is None and served["turns"] is None


def test_the_calls_record_and_the_json(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="on")

    class Helped(CopyWorker):
        def __call__(self, prompt, copy=None, **kw):
            answer = super().__call__(prompt, copy=copy, **kw)
            if copy is not None and copy.subagents:
                answer = claude_worker.SearchAnswer(str(answer), [], served={"asked": "sonnet", "model": "sonnet",
                                                                             "tokens": {"total": 9}, "turns": 3})
                answer.subagents = {"used": 2, "max": 3, "refused": 0}
            return answer
    code, out, row = route(conn, worker=Helped(BUILD, ("PASS", {})))
    assert code == 0, out
    do = log.calls_for(conn, row["task_id"])[0]
    assert log.call_abilities_of(do)["subagents"] == {"used": 2, "max": 3, "refused": 0}
    show = jsonview.show_view(conn, log.get_task(conn, row["task_id"]))
    first = show["calls"][0]
    assert first["subagents"] == {"used": 2, "max": 3, "refused": 0} and first["tokens"] == {"total": 9}
    assert first["turns"] == 3
    page = jsonview.task_view(conn, log.get_task(conn, row["task_id"]))
    text = json.dumps(page)  # sr log --json carries neither (Jev's own `tokens` count is the task's, as before)
    assert '"cache_read"' not in text and '"refused"' not in text and '"turns"' not in text
    conn.close()


def test_a_limit_stop_keeps_its_record(project, runner, tmp_path, monkeypatch):
    from router import callrun
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="on")
    stop = claude_worker.limit_error(callrun.SubagentLimit(1, 1, stdout=""))
    route(conn, worker=CopyWorker(stop))
    task_id = log.recent_tasks(conn)[0]["task_id"]
    do = log.calls_for(conn, task_id)[0]
    assert log.call_abilities_of(do)["subagents"] == {"used": 1, "max": 1, "refused": 1}
    conn.close()


def test_a_call_without_the_ability_has_none(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    _flow(monkeypatch, tmp_path, flag="off")
    route(conn, worker=CopyWorker(BUILD, ("PASS", {})))
    row = log.recent_tasks(conn)[0]
    show = jsonview.show_view(conn, row)
    assert all(c["subagents"] is None for c in show["calls"])
    conn.close()


def test_status_says_the_setting_the_max_and_whether_it_is_ready(tmp_path, monkeypatch):
    from router import settings
    local = tmp_path / "x.local.json"
    monkeypatch.setattr(settings, "LOCAL_PATH", local)
    local.write_text(json.dumps({"subagents": "on", "subagents_max": 5}))
    view = status.subagents_view(tmp_path / "probe_state.json", {"claude": "2.1.319"})
    assert view == {"setting": "on", "max": 5, "ready": False,
                    "why": "Claude Code 2.1.319's sub-agent check hasn't run yet"}
    local.write_text(json.dumps({"subagents": "maybe"}))
    assert status.subagents_view(tmp_path / "p.json", {"claude": "2.1.319"})["why"] == settings.SUBAGENTS_PROBLEM


# ---------- row 6: the page's one new action ----------

import pytest  # noqa: E402

from router import page, page_commands as pc  # noqa: E402


@pytest.mark.parametrize("request_, argv", [
    ({"action": "subagents_switch", "to": "on"}, ["subagents", "on", "--json"]),
    ({"action": "subagents_switch", "to": "off"}, ["subagents", "off", "--json"]),
    ({"action": "subagents_switch", "max": 5}, ["subagents", "--max", "5", "--json"]),
    ({"action": "subagents_switch", "to": "on", "max": 9999}, ["subagents", "on", "--max", "9999", "--json"]),
])
def test_the_subagents_switch_builds_its_argv(request_, argv):
    command = pc.build(request_, {})
    assert list(command.args) == argv
    assert [a for i, a in enumerate(argv) if i in command.added] == ["--json"]


@pytest.mark.parametrize("request_", [{"action": "subagents_switch"}, {"action": "subagents_switch", "to": "maybe"},
                                      {"action": "subagents_switch", "max": 0}, {"action": "subagents_switch", "max": -1},
                                      {"action": "subagents_switch", "max": "3"}, {"action": "subagents_switch", "max": True},
                                      {"action": "subagents_switch", "max": 2.5}])
def test_a_bad_switch_request_runs_nothing(request_):
    with pytest.raises(pc.Refused):
        pc.build(request_, {})


def test_a_switch_that_ran_drops_the_kept_status():
    assert "subagents_switch" in page.DROPS_STATUS and "subagents_switch" in pc.ACTIONS
