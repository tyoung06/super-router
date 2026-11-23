"""MCP brief 3, row 10 (decision 20): the Mac kept awake while a run works, and on a night run for a while after a stop
a door may open, so the main agent can fix while the owner sleeps. Nothing else holds the Mac awake [DOCS: Claude Code
has no such setting; Phase 0's N5 found a working session holds only its own `caffeinate -i -t 300`, idle sleep only].

`/usr/bin/caffeinate -i -s` holds both idle and system sleep off; `-s` holds only on AC power (its man page: "valid only
when system is running on AC power"), and a closed lid sleeps a MacBook whatever is held. Two holds:
- **working:** `-w <pid>` against the run's own process, so it ends by itself when the process ends; released at the
  run's end all the same.
- **after a stop:** `-t <seconds>` (`night_awake_minutes`), detached, its pid and start time kept in a file under the run
  folder (`run/awake/<run id>.json`), released by any door or `--on` that starts the run, a land, a discard, or a night
  that closes.
A hold is released only when the pid's `ps` start time is the one kept (the run model's rule, `runs.alive`): a pid that
is gone or reused is never signalled. A hold that can't start never stops a run. No model is called."""
import json
import os
import signal
import subprocess
from pathlib import Path

from router import runs

CAFFEINATE = "/usr/bin/caffeinate"
FOLDER_NAME = "awake"  # under the run folder beside the log
START = None   # how caffeinate is started (tests hand a fake); None: subprocess.Popen, looked up at the call
KILL = None    # how a hold is signalled (tests hand a fake); None: os.kill
_PROCS = {}    # pid -> Popen of the holds this process started, so an ended one is reaped


def argv(*, pid=None, seconds=None):
    """The command, as an argument list: exactly one of `pid` (-w) and `seconds` (-t)."""
    if (pid is None) == (seconds is None):
        raise ValueError("one of pid and seconds")
    tail = ["-w", str(int(pid))] if pid is not None else ["-t", str(max(1, int(seconds)))]
    return [CAFFEINATE, "-i", "-s", *tail]


def hold(pid=None, minutes=None):
    """Start one hold: `pid` for a working run (-w), else `minutes` (-t). Returns {pid, started, argv} or None when it
    could not start (said by the caller, never a stop)."""
    command = argv(pid=pid) if pid is not None else argv(seconds=float(minutes) * 60)
    start = START or subprocess.Popen
    try:
        proc = start(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    _PROCS[proc.pid] = proc
    started = runs.READ(proc.pid)
    return {"pid": proc.pid, "started": started if isinstance(started, str) else None, "argv": command}


def release(held):
    """Signal the hold only when its pid still has the start time kept; True when it was signalled."""
    if not held or held.get("pid") is None:
        return False
    if runs.alive(held["pid"], held.get("started")) is not True:
        _reap(held["pid"])
        return False
    try:
        (KILL or os.kill)(int(held["pid"]), signal.SIGTERM)
    except (OSError, ValueError):
        return False
    _reap(held["pid"])
    return True


def _reap(pid):
    proc = _PROCS.pop(pid, None)
    if proc is not None:
        try:
            proc.wait(timeout=2)
        except (subprocess.SubprocessError, OSError, AttributeError):
            pass


# ---------- the after-stop hold, kept beside the log ----------

def _file(run_id):
    if runs.FOLDER is None:
        return None
    return Path(runs.FOLDER) / FOLDER_NAME / f"{run_id}.json"


def kept(run_id):
    """The after-stop hold kept for the run, or None."""
    path = _file(run_id)
    if path is None or not path.is_file():
        return None
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def hold_after_stop(run_id, minutes):
    """Release any earlier one, then hold for `minutes` and keep it. Returns the hold, or None."""
    drop(run_id)
    path = _file(run_id)
    held = hold(minutes=minutes)
    if held is None or path is None:
        if held is not None and path is None:  # nowhere to keep it, so nothing could release it: don't leave it
            release(held)
        return None
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**held, "minutes": minutes}))
    os.replace(tmp, path)
    return held


def drop(run_id):
    """Release the run's after-stop hold, if one is kept, and forget it. True when one was signalled."""
    held = kept(run_id)
    path = _file(run_id)
    done = release(held) if held else False
    if path is not None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    return done


# ---------- the evening check's battery line ----------

PMSET = ("/usr/bin/pmset", "-g", "batt")
BATT = None  # how `pmset -g batt` is read (tests hand a fake); None: subprocess.run


def on_battery():
    """True only when `pmset -g batt` says the Mac draws from its battery ("Now drawing from 'Battery Power'"); False on
    AC power, on a Mac with no battery, or when pmset can't answer (the warning is a warning, never a guess)."""
    try:
        proc = (BATT or subprocess.run)(list(PMSET), capture_output=True, text=True, timeout=5,
                                        stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    first = ((proc.stdout or "").splitlines() or [""])[0]
    return proc.returncode == 0 and "'Battery Power'" in first
