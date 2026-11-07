"""Lift brief 2, row 3: ChatGPT's builder and judge calls run through the call runner with `--json`
(`chatgpt_worker.run_in_copy`): its own process group, the stuck watcher, the ceiling (`call_ceiling_minutes`, recorded as
the call's time limit; `config/models.json`'s ChatGPT limit unread), the stop and the sweep at the end; the answer still
from `--output-last-message`. Phase 0's P27: under `--json` Codex names no served model, so the record keeps what was
asked, served unknown; ChatGPT's text calls stay on `subprocess.run` (not here). Only fake processes (small Python
scripts standing in for `codex`); no model. Streams are shaped as P23's and P27's were."""
import json
import os
import subprocess
import sys
import textwrap

import pytest

from router import callrun, chatgpt_worker, models, plan_limit, settings

REAL_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def local_processes(monkeypatch):
    allowed = {"python", "python3", "lsof", "ps", os.path.basename(sys.executable)}

    def popen(args, *a, **kw):
        name = os.path.basename(str(list(args)[0]))
        if name not in allowed:
            raise RuntimeError(f"a test tried to start a real {name}")
        return REAL_POPEN(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(callrun, "STOP_WAIT_S", 2)


def fake_codex(body):
    """An argv_for(out_file) whose process is a small Python script; `OUT` in the body is the answer file's path."""
    def argv_for(out_file):
        return [sys.executable, "-c", textwrap.dedent(body).replace("OUT", repr(str(out_file)))]
    return argv_for


CHOICE = models.Choice("chatgpt", "gpt-6.1-sol", timeout=600, file="config/agents.json")
STREAM = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
          {"type": "item.completed", "item": {"id": "item_0", "type": "command_execution",
                                              "command": "/bin/zsh -lc 'echo test > inside.txt'", "exit_code": 0,
                                              "aggregated_output": "", "status": "completed"}},
          {"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "Done."}},
          {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}]


def _lines(events):
    return "\n".join(f"print({json.dumps(json.dumps(e))}, flush=True)" for e in events)


def test_a_builder_call_runs_on_the_runner_and_reads_its_answer_from_the_output_file(tmp_path):
    argv_for = fake_codex(f"""
        {_lines(STREAM).replace(chr(10), chr(10) + '        ')}
        open(OUT, "w").write("Built it.")
    """)
    answer = chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert answer == "Built it."
    assert answer.ran.stopped_by == "exit" and len(answer.ran.events) == len(STREAM)
    assert answer.served["model"] is None and answer.served["asked"] == "gpt-6.1-sol"  # P27: no model in the stream
    assert answer.served["time_limit"] == callrun.ceiling_seconds()  # the ceiling, not models.json's 600


def test_a_silent_codex_is_stuck_at_the_watchers_seconds(tmp_path):
    argv_for = fake_codex("""
        import time
        print('{"type": "thread.started"}', flush=True)
        time.sleep(60)
    """)
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE, stuck_s=1)
    assert e.value.code == callrun.STUCK and "stuck: no output" in str(e.value)


def test_the_ceiling_stops_it_as_a_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(callrun, "ceiling_seconds", lambda: 1)
    argv_for = fake_codex("""
        import time
        for _ in range(40):
            print('{"type": "turn.started"}', flush=True)
            time.sleep(0.1)
    """)
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert "timed out after 1 s" in str(e.value) and e.value.code is None


def test_a_plan_limit_is_read_from_an_event(tmp_path):
    event = {"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again at 3:05 PM."}}
    argv_for = fake_codex(f"""
        import sys
        print({json.dumps(json.dumps(event))}, flush=True)
        sys.exit(1)
    """)
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert e.value.code == plan_limit.CODE and str(e.value) == (
        "plan limit on chatgpt: You've hit your usage limit. Try again at 3:05 PM.")


def test_a_plan_limit_is_read_from_stderr(tmp_path):
    argv_for = fake_codex("""
        import sys
        sys.stderr.write("ERROR: You've hit your usage limit. Try again later.\\n")
        sys.exit(1)
    """)
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert e.value.code == plan_limit.CODE


def test_a_task_about_usage_limits_isnt_a_limit_in_an_event(tmp_path):
    prompt = "Explain what You've hit your usage limit means."
    event = {"type": "error", "message": prompt}
    argv_for = fake_codex(f"""
        import sys
        print({json.dumps(json.dumps(event))}, flush=True)
        sys.exit(1)
    """)
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy(prompt, argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert e.value.code is None


def test_a_50_mb_stream_never_deadlocks(tmp_path):
    argv_for = fake_codex("""
        import json, sys
        chunk = json.dumps({"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": "x" * 1000}})
        for _ in range(50 * 1024):
            sys.stdout.write(chunk + "\\n")
        sys.stdout.flush()
        open(OUT, "w").write("ok")
    """)
    answer = chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert answer == "ok" and len(answer.ran.events) == 50 * 1024


def test_an_empty_answer_fails_and_a_bad_exit_names_its_error_lines(tmp_path):
    argv_for = fake_codex("""
        import sys
        sys.stderr.write("Build it.\\nERROR: stream disconnected\\n")
        sys.exit(1)
    """)
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy("Build it.", argv_for, cwd=tmp_path, env={}, choice=CHOICE)
    assert str(e.value) == "codex exited 1: ERROR: stream disconnected"
    with pytest.raises(chatgpt_worker.WorkerError) as e:
        chatgpt_worker.run_in_copy("Build it.", fake_codex("pass"), cwd=tmp_path, env={}, choice=CHOICE)
    assert "empty answer" in str(e.value)


def test_a_billing_switch_refuses_before_any_process(tmp_path):
    with pytest.raises(chatgpt_worker.WorkerError):
        chatgpt_worker.run_in_copy("Build it.", fake_codex("pass"), cwd=tmp_path, env={}, choice=CHOICE,
                                   environ={"OPENAI_API_KEY": "x"})


def test_text_calls_stay_on_subprocess_run():
    """P27 failed its served-model line, so row 3's fallback: `run` (every text call) is untouched."""
    import inspect
    assert "callrun" not in inspect.getsource(chatgpt_worker.run)
    assert settings.limit_setting("call_ceiling_minutes")[0] == 60
