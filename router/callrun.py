"""The call runner (lift brief 1, row 2; rules 2.60, Limits and Commands). Every Claude call and every Cursor call runs
through it, and so does every ChatGPT builder or judge call in a copy (lift brief 2, row 3: `chatgpt_worker.run_in_copy`);
ChatGPT's text calls stay on `subprocess.run` and their fixed clock (Phase 0's P27: under `--json` Codex names no model).

- The call is its own process group (`start_new_session`), so the router can stop it whole.
- The prompt is written to stdin by a thread, then stdin is closed; stdout and stderr are read line by line as they come
  by a thread each, every stdout line kept with its arrival time, so a big stream never deadlocks.
- **Stuck:** no new stdout line for `stuck_s` (`stuck_minutes`, 10): the group is stopped and `Stuck` raised.
- **The ceiling:** past `ceiling_s` (`call_ceiling_minutes`, 60) the group is stopped and `subprocess.TimeoutExpired`
  raised, today's timeout, so the workers' own handling of it holds.
- **The result:** Claude Code's `-p` stays open after its result while a background command runs (P3), so once a
  `result` event has come the runner waits `RESULT_GRACE_S` for the process to end by itself and then stops it; the
  call's answer is that result, so its exit code reads 0.
- **The stop, at every end** (a result, stuck, the ceiling, Ctrl+C, an error): SIGTERM to the group, then SIGKILL after
  `STOP_WAIT_S` (10), as `sr project stop`. Then, for a call with commands (`sweep_folders`), **the sweep** (the owner's
  Q2; Phase 0's P2 found it needed: a `&` child, a setsid child and a double fork all outlived the group stop): every
  process whose working folder or an open file is inside those folders (`lsof`, P2's flags) is stopped the same way, and
  one still alive is recorded (`survivors`), for the next call's gate.

`runner()` gives a function with `subprocess.run`'s shape, so the workers keep their `run=` seam and every test that
hands them a fake keeps working."""
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from router import settings

STOP_WAIT_S = 10          # SIGTERM, then SIGKILL after this many seconds (Commands; as `sr project stop`)
RESULT_GRACE_S = 2.0      # after the result event, how long the process may take to end by itself
POLL_S = 0.2
JOIN_S = 5
RESULT_TYPE = "result"    # Claude Code's and Cursor's stream-json both end with a `result` event
# The one process and the one wait this module makes: None reads subprocess.Popen and time.sleep at each call (so the
# suite's own guard, which swaps subprocess.Popen per test, still holds); a test may set either (test_subprocess_rules.py)
POPEN = None
SLEEP = None


def _sleep(seconds):
    (SLEEP or time.sleep)(seconds)
LSOF_ARGV = ("/usr/sbin/lsof", "-n", "-P", "-w", "-F", "pn")  # Phase 0's P2: every process, its pid and file names


STUCK = "stuck"  # the call row's reason code (log.REASON_CODES): never taken over, resumed once by the same agent


def stuck_words(seconds):
    """`stuck: no output for 10 minutes`, from the watcher's seconds (rules 2.60, Limits)."""
    minutes = max(1, round((seconds or 0) / 60))
    return f"stuck: no output for {minutes} minute{'' if minutes == 1 else 's'}"


class Stuck(subprocess.SubprocessError):
    """No new line on stdout for `seconds`: the call was stopped. Carries what it had said so far."""

    def __init__(self, cmd, seconds, stdout="", stderr="", pid=None):
        super().__init__(f"no output for {seconds} s")
        self.cmd, self.seconds, self.stdout, self.stderr, self.pid = cmd, seconds, stdout, stderr, pid


class SubagentLimit(subprocess.SubprocessError):
    """Lift brief 3, row 4 (Q13): a sub-agent past the call's limit started, so the call was stopped (its group, as a
    stuck call's). `used` is how many started within the limit; carries what the call had said so far."""

    def __init__(self, used, most, stdout="", stderr="", pid=None):
        super().__init__(f"sub-agent {used + 1} started, the limit is {most}")
        self.used, self.max, self.stdout, self.stderr, self.pid = used, most, stdout, stderr, pid


class Ran(subprocess.CompletedProcess):
    """A finished call: `subprocess.CompletedProcess` plus `events` ((seconds since the start, line) for each stdout line),
    `stopped_by` (exit or result), `swept` and `survivors` (pids), and the call's `pid`."""

    def __init__(self, args, returncode, stdout, stderr, *, events=(), stopped_by="exit", swept=(), survivors=(),
                 pid=None):
        super().__init__(args, returncode, stdout, stderr)
        self.events, self.stopped_by = list(events), stopped_by
        self.swept, self.survivors, self.pid = list(swept), list(survivors), pid


def stuck_seconds():
    return settings.limit_setting("stuck_minutes")[0] * 60


def ceiling_seconds():
    return settings.limit_setting("call_ceiling_minutes")[0] * 60


def alive(pid):
    """Whether `pid` is a live process (a zombie counts as gone)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        out = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True  # can't tell: never read as gone
    stat = out.stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def _signal(pid, sig):
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def stop_group(proc, wait=None):
    """SIGTERM to the call's group, SIGKILL after `wait` seconds; the leader reaped."""
    wait = STOP_WAIT_S if wait is None else wait
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and proc.poll() is None:
        _sleep(0.1)
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # the leader and anything left in its group
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=JOIN_S)
    except subprocess.TimeoutExpired:
        pass


def holders(folders):
    """Pids (never this process) whose working folder or an open file is inside one of `folders` (P2's `lsof`)."""
    roots = sorted({str(Path(f)) for f in folders} | {str(Path(f).resolve()) for f in folders})
    try:
        proc = subprocess.run(list(LSOF_ARGV), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return []
    found, pid = set(), None
    for line in proc.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:]) if line[1:].isdigit() else None
        elif line.startswith("n") and pid and pid != os.getpid():
            name = line[1:]
            if any(name == r or name.startswith(r.rstrip("/") + "/") for r in roots):
                found.add(pid)
    return sorted(found)


def sweep(folders, wait=None):
    """(swept, survivors): every process still working in `folders`, stopped as the group is."""
    wait = STOP_WAIT_S if wait is None else wait
    found = holders(folders)
    for pid in found:
        _signal(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and any(alive(p) for p in found):
        _sleep(0.2)
    for pid in found:
        if alive(pid):
            _signal(pid, signal.SIGKILL)
    if found:
        _sleep(0.3)
    return found, [p for p in found if alive(p)]


def _is_result(line):
    s = line.strip()
    return s.startswith("{") and f'"type": "{RESULT_TYPE}"' in s.replace('":"', '": "')


def run(argv, *, input=None, cwd=None, env=None, ceiling_s=None, stuck_s=None, sweep_folders=(), watch=None):
    """Run one call (see the module's text). Returns a `Ran`; raises `Stuck`, `subprocess.TimeoutExpired` (the ceiling)
    or `KeyboardInterrupt`, each after the group is stopped and swept. Lift brief 3, row 4: `watch`, when given, gets
    each stdout line; a `SubagentLimit` it returns stops the group and is raised with what was said so far, and while
    its `pending()` counts a started helper that hasn't reported, a result event doesn't end the call."""
    started = time.monotonic()
    proc = (POPEN or subprocess.Popen)(list(argv), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, text=True,
                            start_new_session=True)
    out_lines, err_parts, events = [], [], []
    last = {"at": started}
    result = {"at": None}
    watched = {"stop": None}
    pending = getattr(watch, "pending", None)

    def read_out():
        for line in proc.stdout:
            now = time.monotonic()
            out_lines.append(line)
            events.append((round(now - started, 3), line.rstrip("\n")))
            last["at"] = now
            if result["at"] is None and _is_result(line):
                result["at"] = now
            if watch is not None and watched["stop"] is None:
                watched["stop"] = watch(line)

    def read_err():
        for chunk in iter(lambda: proc.stderr.read(65536), ""):
            err_parts.append(chunk)

    def write_in():
        try:
            proc.stdin.write(input)
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    threads = [threading.Thread(target=read_out, daemon=True), threading.Thread(target=read_err, daemon=True)]
    if input is not None:
        threads.append(threading.Thread(target=write_in, daemon=True))
    for t in threads:
        t.start()
    stopped_by = None
    try:
        while True:
            if proc.poll() is not None:
                stopped_by = "exit"
                break
            now = time.monotonic()
            if watched["stop"] is not None:
                stopped_by = "watch"
                break
            if (result["at"] is not None and now - result["at"] >= RESULT_GRACE_S
                    and not (pending is not None and pending())):
                stopped_by = "result"
                break
            if ceiling_s and now - started > ceiling_s:
                stopped_by = "ceiling"
                break
            if stuck_s and now - last["at"] > stuck_s:
                stopped_by = "stuck"
                break
            _sleep(POLL_S)
    except BaseException:
        _finish(proc, threads, sweep_folders)
        raise
    swept, survivors = _finish(proc, threads, sweep_folders)
    stdout, stderr = "".join(out_lines), "".join(err_parts)
    if stopped_by == "watch":
        stop = watched["stop"]
        stop.stdout, stop.stderr, stop.pid = stdout, stderr, proc.pid
        raise stop
    if stopped_by == "stuck":
        raise Stuck(list(argv), stuck_s, stdout, stderr, pid=proc.pid)
    if stopped_by == "ceiling":
        raise subprocess.TimeoutExpired(list(argv), ceiling_s, output=stdout, stderr=stderr)
    code = 0 if stopped_by == "result" else proc.returncode
    return Ran(list(argv), code, stdout, stderr, events=events, stopped_by=stopped_by, swept=swept,
               survivors=survivors, pid=proc.pid)


def _finish(proc, threads, sweep_folders):
    stop_group(proc)
    swept, survivors = sweep(sweep_folders) if sweep_folders else ([], [])
    for t in threads:
        t.join(timeout=JOIN_S)
    if not any(t.is_alive() for t in threads):  # a reader still blocked means a process outside the group holds the
        for stream in (proc.stdout, proc.stderr):  # pipe: closing it would wait on that reader, so it is left to end
            try:                                   # with the holder (the readers are daemon threads)
                stream.close()
            except (OSError, AttributeError):
                pass
    return swept, survivors


def runner(*, stuck_s=None, sweep_folders=()):
    """A function with `subprocess.run`'s shape that runs through `run`: its `timeout` is the call's ceiling, and the
    stuck watcher reads `stuck_minutes` at each call unless `stuck_s` is given."""
    def run_like(argv, input=None, capture_output=True, text=True, timeout=None, env=None, cwd=None, watch=None, **_):
        return run(argv, input=input, cwd=cwd, env=env, ceiling_s=timeout,
                   stuck_s=stuck_s if stuck_s is not None else stuck_seconds(), sweep_folders=sweep_folders,
                   watch=watch)
    run_like.callrun = True
    return run_like
