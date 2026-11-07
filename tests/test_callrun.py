"""Lift brief 1, row 2: the call runner (router/callrun.py). Every Claude and Cursor call runs through it: its own process
group, the stream read line by line as it comes (no deadlock on a big one), stdin written then closed, the group stopped
at every end (the result, stuck, the ceiling, Ctrl+C, an error: SIGTERM, then SIGKILL after 10 s), then, for a call with
commands, the sweep of every process still working in its folders (Phase 0's P2: they outlive the group stop). Stuck: no
new stdout line for `stuck_minutes`. The ceiling: `call_ceiling_minutes`, raised as today's timeout. Only fake processes:
small Python scripts, `sleep` and `lsof`; no model."""
import os
import subprocess
import sys
import textwrap
import time

import pytest

from router import callrun, settings

REAL_POPEN = subprocess.Popen  # taken at import, before conftest's guard


@pytest.fixture(autouse=True)
def local_processes(monkeypatch):
    allowed = {"python", "python3", "sleep", "lsof", "ps", os.path.basename(sys.executable)}

    def popen(args, *a, **kw):
        name = os.path.basename(str(list(args)[0]))
        if name not in allowed:
            raise RuntimeError(f"a test tried to start a real {name}")
        return REAL_POPEN(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(callrun, "STOP_WAIT_S", 2)  # the 10 s SIGKILL wait, shortened for the suite


def script(body):
    return [sys.executable, "-c", textwrap.dedent(body)]


RESULT = '{"type": "result", "result": "ok"}'


def gone(pid, wait=3.0):
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not callrun.alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_a_silent_process_is_stuck_at_the_watchers_seconds(tmp_path):
    pidfile = tmp_path / "pid"
    argv = script(f"""
        import os, time
        open({str(pidfile)!r}, "w").write(str(os.getpid()))
        print('{{"type": "system", "subtype": "init"}}', flush=True)
        time.sleep(60)
    """)
    started = time.monotonic()
    with pytest.raises(callrun.Stuck) as e:
        callrun.run(argv, ceiling_s=60, stuck_s=1)
    assert 1 <= time.monotonic() - started < 10
    assert e.value.seconds == 1 and '"init"' in e.value.stdout
    assert gone(int(pidfile.read_text()))


def test_a_chatty_slow_process_stops_at_the_ceiling(tmp_path):
    argv = script("""
        import time
        while True:
            print('{"type": "assistant"}', flush=True)
            time.sleep(0.2)
    """)
    with pytest.raises(subprocess.TimeoutExpired) as e:
        callrun.run(argv, ceiling_s=1.5, stuck_s=1)
    assert e.value.timeout == 1.5 and '"assistant"' in e.value.output


def test_a_grandchild_in_the_group_is_stopped_at_the_result(tmp_path):
    pidfile = tmp_path / "child"
    argv = script(f"""
        import subprocess, time
        p = subprocess.Popen(["sleep", "60"])
        open({str(pidfile)!r}, "w").write(str(p.pid))
        print({RESULT!r}, flush=True)
        time.sleep(60)
    """)
    ran = callrun.run(argv, ceiling_s=60, stuck_s=30)
    assert ran.stopped_by == "result" and ran.returncode == 0 and '"result"' in ran.stdout
    assert gone(int(pidfile.read_text()))


def test_a_setsid_grandchild_is_swept_from_the_folder(tmp_path):
    pidfile = tmp_path / "child"
    argv = script(f"""
        import subprocess
        p = subprocess.Popen(["sleep", "60"], start_new_session=True, cwd={str(tmp_path)!r})
        open({str(pidfile)!r}, "w").write(str(p.pid))
        print({RESULT!r}, flush=True)
    """)
    ran = callrun.run(argv, ceiling_s=60, stuck_s=30, sweep_folders=[tmp_path])
    pid = int(pidfile.read_text())
    assert gone(pid) and pid in ran.swept and ran.survivors == []


def test_one_that_survives_the_sweep_is_recorded(tmp_path, monkeypatch):
    pidfile = tmp_path / "child"
    argv = script(f"""
        import subprocess
        p = subprocess.Popen(["sleep", "60"], start_new_session=True, cwd={str(tmp_path)!r})
        open({str(pidfile)!r}, "w").write(str(p.pid))
        print({RESULT!r}, flush=True)
    """)
    real_kill = os.kill
    monkeypatch.setattr(callrun, "_signal", lambda pid, sig: None)  # the sweep's signals don't land
    try:
        started = time.monotonic()
        ran = callrun.run(argv, ceiling_s=60, stuck_s=30, sweep_folders=[tmp_path])
        pid = int(pidfile.read_text())
        assert ran.survivors == [pid] and callrun.alive(pid)
        assert time.monotonic() - started < 30  # a survivor holding the pipe never holds the call
    finally:
        try:
            real_kill(int(pidfile.read_text()), 9)
        except ProcessLookupError:
            pass


def test_a_50_mb_stream_is_read_without_a_deadlock():
    argv = script(f"""
        import sys
        chunk = "x" * 1023 + "\\n"
        for _ in range(50 * 1024):
            sys.stdout.write(chunk)
        sys.stderr.write("e" * 2_000_000)
        print({RESULT!r}, flush=True)
    """)
    ran = callrun.run(argv, ceiling_s=60, stuck_s=30)
    assert len(ran.stdout) >= 50 * 1024 * 1024 and len(ran.stderr) == 2_000_000


def test_stdin_is_written_then_closed():
    argv = script("""
        import json, sys
        data = sys.stdin.read()
        print(json.dumps({"type": "result", "result": str(len(data))}), flush=True)
    """)
    ran = callrun.run(argv, input="y" * 300_000, ceiling_s=30, stuck_s=10)
    assert '"300000"' in ran.stdout


def test_ctrl_c_stops_the_group(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    argv = script(f"""
        import os, time
        open({str(pidfile)!r}, "w").write(str(os.getpid()))
        time.sleep(60)
    """)
    real_sleep, calls = time.sleep, {"n": 0}

    def sleep(s):
        calls["n"] += 1
        if calls["n"] > 10 and pidfile.exists():
            raise KeyboardInterrupt
        real_sleep(s)
    monkeypatch.setattr(callrun, "SLEEP", sleep)
    with pytest.raises(KeyboardInterrupt):
        callrun.run(argv, ceiling_s=60, stuck_s=30)
    monkeypatch.setattr(callrun, "SLEEP", real_sleep)
    assert gone(int(pidfile.read_text()))


def test_the_runner_has_subprocess_runs_shape_and_its_timeout_is_the_ceiling():
    run = callrun.runner(stuck_s=5)
    argv = script(f"print({RESULT!r}, flush=True)")
    proc = run(argv, input="", capture_output=True, text=True, timeout=30, env=dict(os.environ), cwd=None)
    assert isinstance(proc, subprocess.CompletedProcess) and proc.returncode == 0 and '"result"' in proc.stdout


def test_the_limits_come_from_settings():
    assert settings.limit_setting("stuck_minutes") == (10, settings.SOURCE)
    assert settings.limit_setting("call_ceiling_minutes") == (60, settings.SOURCE)
    assert callrun.stuck_seconds() == 600 and callrun.ceiling_seconds() == 3600
