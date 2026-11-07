"""The router's own probes (rules v2.31, Web search and Cursor; build brief 22, decision 7; the owner's amendment to choice 6):
when a task is about to make a Claude call that may search and the installed Claude Code has no pass, the router runs
Claude's two probes itself; when a Cursor slot is coming and the installed `agent` has no sandbox pass, it runs the two
canaries itself. The probes are the existing ones (`claude_probe`, `web_files_probe`, `cursor_probe`), called, never
rewritten: they run and record a pass or clear it, as `sr probe` does. One probe per tool at a time, by a lock
(router/locks.py); a second task waits on it (`waiting_on: probe`) and goes on with what the first recorded.

A probe that ran and failed a check stays failed for that version until the tool moves (Cursor stays off; Claude runs
without search); `sr probe` in Terminal stays the override. A probe that could not run (a timeout, a process error, no
answer) is tried again by the next task that needs it, at most once an hour per tool and version; meanwhile the task runs
as a failed probe would. Which of the two is recorded beside the pass in `probe_state.json` (`<key>_failure`).

Build brief 24 (decision 10): ChatGPT's safety check runs itself too. A Codex probe pass is kept per Codex version
(`codex_sandbox`), as Cursor's is; before ChatGPT's first call in a command, on a Codex version with no pass, the router
runs the existing `codex_probe` once (one ChatGPT call, one probe at a time by its lock) and goes on only after a pass.
A failure makes ChatGPT unavailable on that version (router/availability.py), and the call that needed it is a failed
call, which the takeover covers. `sr probe` stays the manual override and records what it finds the same way."""
import json
import time
from datetime import datetime, timedelta, timezone

from router import cursor_probe, cursor_worker, locks, runs, search

RETRY = timedelta(hours=1)
RAN_FAILED, COULD_NOT_RUN = "ran_failed", "could_not_run"
CLAUDE_KEYS = (search.SEARCH_KEY, search.WEB_FILES)
CODEX_KEY = "codex_sandbox"  # brief 24 (decision 10): ChatGPT's Codex probe pass, per Codex version
WORDS = {search.SEARCH_KEY: "claude search", search.WEB_FILES: "claude --web files",
         cursor_worker.SANDBOX_KEY: "Cursor's safety check", CODEX_KEY: "ChatGPT's safety check"}
RAN_TO_THE_END = "ran to the end"   # the probes' first check: false when the tool could not run


def _now(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _read(path):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# The design chat's fix of 29 Oct (brief 32's D): the rules canary's marker check, judged by a rule since replaced (the
# canary checks the per-call guard now). A Cursor failure on record for it reads as no record, as a pass from before the
# third canary reads as no pass; a failure of any other check stands.
OLD_RULES_CHECK = "rules canary: the marker is nowhere in the stream"


def _old_rule(key, found):
    return key == cursor_worker.SANDBOX_KEY and str(found.get("reason") or "").startswith(OLD_RULES_CHECK)


def failure(path, key):
    """The failure on record for probe `key` ({version, kind, at, reason}), or None."""
    found = _read(path).get(f"{key}_failure")
    return found if isinstance(found, dict) and not _old_rule(key, found) else None


def record_failure(path, key, version, kind, reason, now=None, found=None):
    """`found` (brief 30, A2): what a failed file check found, names only, kept beside its line."""
    data = _read(path)
    data[f"{key}_failure"] = {"version": version, "kind": kind, "reason": reason,
                              "at": _now(now).isoformat(timespec="seconds"),
                              **({"found": found} if found is not None else {})}
    if key in search.ROOTED_KEYS:  # lift brief 3, row 1: a copy check's failure keeps the root it ran in
        data[f"{key}_failure"]["root"] = search.copies_root_now()
    path.write_text(json.dumps(data, indent=2) + "\n")


def clear_failure(path, key):
    data = _read(path)
    if f"{key}_failure" in data:
        del data[f"{key}_failure"]
        path.write_text(json.dumps(data, indent=2) + "\n")


def held_back(path, key, version, now=None):
    """Why probe `key` must not run now on `version` (its failure on record), or None when it may."""
    return held_back_in(_read(path), key, version, now)


def held_back_in(data, key, version, now=None):
    """`held_back` on probe_state.json's contents already read (build brief 24: availability is pure)."""
    found = (data or {}).get(f"{key}_failure")
    if not isinstance(found, dict) or found.get("version") != version or _old_rule(key, found):
        return None
    if not search.same_root(key, found):  # lift brief 3, row 1: a failure at another copies root holds nothing back
        return None
    if found.get("kind") == RAN_FAILED:
        return found
    try:
        at = datetime.fromisoformat(found.get("at"))
    except (TypeError, ValueError):
        return None
    return found if _now(now) - at < RETRY else None


def could_not_run(result):
    """A probe result whose tool did not run to the end (a timeout, a process error, no answer)."""
    first = result.first_failure
    return first is not None and first.name.endswith(RAN_TO_THE_END)


def _reason(result):
    first = result.first_failure
    if first is None:
        return "no check ran"
    return f"{first.name}" + (f": {first.detail}" if first.detail else "")


def retry_at(found):
    """When a probe that could not run is tried again, in words: `after 14:05` (local time)."""
    return _retry_at(found)


def _retry_at(found):
    try:
        at = datetime.fromisoformat(found["at"]) + RETRY
    except (KeyError, TypeError, ValueError):
        return "in an hour"
    return f"after {at.astimezone():%H:%M}"


# ---------- Claude: the gate before a call that may search ----------

def claude_gate(state_path, *, folder, out, checks, version=search.claude_version, now=None, sleep=time.sleep):
    """What a command hands its Claude calls as `claude_ready` (asked at most once per command and mode by
    `_ready_once`): True when the probe named by `mode` (search, or the --web file mode) passed on the installed Claude
    Code version. With no pass on that version, and none held back by a failure on record, the router runs that probe
    first, under the lock (decision 7). Brief 29.1 (issue 3): only the probe this call needs, never the `--web` file check
    for a call without `--web`. `checks` maps each key to a function that makes that probe's `command_check` (main builds
    them with the config)."""
    def check(mode=None):
        key = mode or search.SEARCH_KEY
        installed = version()
        if installed == "unknown":
            return False
        if search.ready(state_path, installed, key):
            return True
        if held_back(state_path, key, installed, now):
            return False
        with locks.held("probe-claude", folder=folder, task_id=runs.current(), on="probe", sleep=sleep):
            if not (search.ready(state_path, installed, key) or held_back(state_path, key, installed, now)):
                out(f"probe: {WORDS[key]} has no pass on Claude Code {installed}; probing (one call)")  # passed or held
                result = checks[key]()()  # back meanwhile (another task probed): nothing to run
                out(_claude_line(state_path, key, result, now))
        return search.ready(state_path, installed, key)
    return check


def _claude_line(state_path, key, result, now):
    version = result.claude_version
    if result.passed:
        clear_failure(state_path, key)
        return f"probe: {WORDS[key]} passed on Claude Code {version}"
    kind = COULD_NOT_RUN if could_not_run(result) else RAN_FAILED
    if version != "unknown":  # the design chat's fix of 29 Oct: the other tools by name, those that ran and those refused
        tools = getattr(result, "tools", None)
        record_failure(state_path, key, version, kind, _reason(result), now, found=dict(tools) if tools else None)
    what = ("search stays off" if key == search.SEARCH_KEY else "its --web file mode stays off")
    if kind == COULD_NOT_RUN:
        return (f"probe: {WORDS[key]} could not run on Claude Code {version} ({_reason(result)}); {what} for now and "
                f"it is tried again {_retry_at(failure(state_path, key) or {})}")
    return f"probe: {WORDS[key]} FAILED on Claude Code {version} ({_reason(result)}); {what} on this version"


# ---------- Cursor: the readiness check ----------

def cursor_ready(state_path, *, model, folder, out, ready=cursor_worker.ready, check=None,
                 installed=cursor_worker.installed_version, now=None, sleep=time.sleep):
    """What a command asks before any row of a task with a Cursor slot or `@cursor`, and before the first Cursor call in
    a command (decision 7): a Readiness. When the only thing missing is the sandbox pass on the installed `agent`, the
    canaries (three since brief 32, R0) run first, one probe at a time by the lock: a pass records the version and the task goes on; a failure
    refuses with `probe_failed` in plain words (never "run sr probe"). Signed out stays `signed_out`."""
    found = ready(state_path)
    if found[0] or getattr(found, "code", None) == "signed_out":
        return found
    version = installed()
    if version == "unknown":
        return cursor_worker.Readiness((False, "Cursor's command line gave no version (is it installed?)"), "probe_failed")
    refused = _cursor_held_back(state_path, version, now)
    if refused:
        return refused
    with locks.held("probe-cursor", folder=folder, task_id=runs.current(), on="probe", sleep=sleep):
        found = ready(state_path)
        if found[0] or getattr(found, "code", None) == "signed_out":
            return found
        refused = _cursor_held_back(state_path, version, now)
        if refused:
            return refused
        out(f"probe: Cursor's safety check has no pass on agent {version}; running its three canaries (three pool calls)")
        result = (check or cursor_probe.command_check(state_path, model=model))()
        if result.standing or result.passed:
            clear_failure(state_path, cursor_worker.SANDBOX_KEY)
            out(f"probe: Cursor's safety check passed on agent {result.agent_version}")
            return ready(state_path)
        if result.skipped:
            code = "signed_out" if "signed in" in result.skipped else "probe_failed"
            return cursor_worker.Readiness((False, f"cursor: {result.skipped}"), code)
        kind = COULD_NOT_RUN if could_not_run(result) else RAN_FAILED
        read = getattr(result, "rules_from_above", None)  # the design chat's fix of 29 Oct: what Cursor read from above
        record_failure(state_path, cursor_worker.SANDBOX_KEY, result.agent_version, kind, _reason(result), now,
                       found={"rules_from_above": list(read)} if read else None)
        refused = _cursor_held_back(state_path, result.agent_version, now)
        out(f"probe: {refused[1]}")
        return refused


def _cursor_held_back(state_path, version, now):
    found = held_back(state_path, cursor_worker.SANDBOX_KEY, version, now)
    if found is None:
        return None
    if found.get("kind") == RAN_FAILED:
        why = (f"Cursor's safety check failed on agent {version} ({found.get('reason')}); Cursor stays off on this "
               "version")
    else:
        why = (f"Cursor's safety check could not run on agent {version} ({found.get('reason')}); it is tried again "
               f"{_retry_at(found)}")
    return cursor_worker.Readiness((False, why), "probe_failed")


# ---------- ChatGPT: the Codex probe before its first call (build brief 24, decision 10) ----------

def _codex_first_failure(result):
    return next((c for c in result.checks if not c.ok), None)


def record_codex(state_path, result, now=None):
    """What a Codex probe found, kept per Codex version: a pass (any failure cleared), or the failure with its kind
    (`could_not_run` when codex did not run to the end, else `ran_failed`). `sr probe` and the gate both record this way.
    Returns the kind, or None on a pass."""
    version = result.codex_version
    if result.passed:
        search.record_pass(state_path, version, now, key=CODEX_KEY)
        clear_failure(state_path, CODEX_KEY)
        return None
    first = _codex_first_failure(result)
    kind = COULD_NOT_RUN if first is not None and first.name.endswith(RAN_TO_THE_END) else RAN_FAILED
    if version != "unknown":
        reason = "no check ran" if first is None else first.name + (f": {first.detail}" if first.detail else "")
        record_failure(state_path, CODEX_KEY, version, kind, reason, now)
    return kind


def _codex_held(state_path, version, now):
    found = held_back(state_path, CODEX_KEY, version, now)
    if found is None:
        return None
    if found.get("kind") == RAN_FAILED:
        return f"ChatGPT's safety check failed on codex {version} ({found.get('reason')}); ChatGPT stays off on this version"
    return (f"ChatGPT's safety check could not run on codex {version} ({found.get('reason')}); it is tried again "
            f"{_retry_at(found)}")


def chatgpt_gate(state_path, *, folder, out, check, version, now=None, sleep=time.sleep):
    """What a command hands its ChatGPT calls as `chatgpt_ready` (asked once per command, before the first ChatGPT call):
    (True, None) when the Codex probe passed on the installed Codex version. With no pass on it and no failure holding it
    back, the existing probe runs first (`check`, one ChatGPT call), one at a time by the `probe-codex` lock, and the
    answer is what it found. Otherwise (False, why) in plain words, never "run sr probe"."""
    def ready():
        installed = version()
        if installed == "unknown":
            return False, "ChatGPT's command line gave no version (is codex installed?)"
        if search.ready(state_path, installed, CODEX_KEY):
            return True, None
        why = _codex_held(state_path, installed, now)
        if why:
            return False, why
        with locks.held("probe-codex", folder=folder, task_id=runs.current(), on="probe", sleep=sleep):
            if search.ready(state_path, installed, CODEX_KEY):
                return True, None  # passed meanwhile: another task probed
            why = _codex_held(state_path, installed, now)
            if why:
                return False, why
            out(f"probe: ChatGPT's safety check has no pass on codex {installed}; probing (one ChatGPT call)")
            result = check()
            if record_codex(state_path, result, now) is None:
                out(f"probe: ChatGPT's safety check passed on codex {result.codex_version}")
                return True, None
            why = _codex_held(state_path, result.codex_version, now) or (
                f"ChatGPT's safety check failed on codex {result.codex_version}")
            out(f"probe: {why}")
            return False, why
    return ready


# ---------- Claude's file check (build brief 28, decision 6) ----------

FILES_WORDS = "Claude's file check"


def record_files(state_path, result, now=None):
    """What a file check found, kept per Claude Code version: a pass (any failure cleared), or the failure with its kind.
    `sr probe` and the intake gate both record this way. Returns the kind, or None on a pass."""
    from router import files_probe
    version = result.claude_version
    if result.passed:
        search.record_pass(state_path, version, now, key=files_probe.KEY)
        clear_failure(state_path, files_probe.KEY)
        return None
    search.clear(state_path, key=files_probe.KEY)
    kind = COULD_NOT_RUN if could_not_run(result) else RAN_FAILED
    if version != "unknown":  # brief 30 (A2): a check that ran and failed keeps what it found; one that could not run, nothing
        found = result.found() if kind == RAN_FAILED and hasattr(result, "found") else None
        record_failure(state_path, files_probe.KEY, version, kind, _reason(result), now, found=found)
    return kind


def files_why(state_path, version, now=None):
    """Why file mode is off on Claude Code `version` for its file check, in the card's words, or None when it passed.
    Pure on the state file: nothing runs (status and the page read this)."""
    from router import files_probe
    if version in (None, "unknown"):
        return "Claude Code gave no version, so its file check can't be read"
    if search.ready(state_path, version, files_probe.KEY):
        return None
    found = held_back(state_path, files_probe.KEY, version, now)
    if found is not None and found.get("kind") == RAN_FAILED:
        return f"{FILES_WORDS} failed on Claude Code {version} ({found.get('reason')}); file mode is off on this version"
    if found is not None:
        return (f"{FILES_WORDS} could not run on Claude Code {version} ({found.get('reason')}); it is tried again "
                f"{_retry_at(found)}")
    return f"{FILES_WORDS} hasn't passed on Claude Code {version}"


def files_view_why(state_path, version, now=None):
    """What status and the page read (D, 27 Oct: the owner's go; decision 6, a fail turns file mode off): None, file mode
    on, while the check simply hasn't run on `version`, since intake runs it before the task; else `files_why`, for what
    intake refuses without running it (an unknown version, or a failure on record holding the check back). Pure on the
    state file: nothing runs."""
    from router import files_probe
    if version in (None, "unknown") or held_back(state_path, files_probe.KEY, version, now) is not None:
        return files_why(state_path, version, now)
    return None


def files_gate(state_path, *, folder, out, check, version=search.claude_version, now=None, sleep=time.sleep):
    """What intake asks before a file-mode task (decision 6): (True, None) when the file check passed on the installed
    Claude Code. With no pass and no failure holding it back, the probe runs first (`check`, one Claude call), one Claude
    probe at a time by the `probe-claude` lock (a second task waits, `waiting_on: probe`), and the answer is what it
    found. Otherwise (False, why) in the card's words, never "run sr probe"."""
    from router import files_probe

    def ready():
        installed = version()
        if installed == "unknown":
            return False, files_why(state_path, installed, now)
        if search.ready(state_path, installed, files_probe.KEY):
            return True, None
        if held_back(state_path, files_probe.KEY, installed, now):
            return False, files_why(state_path, installed, now)
        with locks.held("probe-claude", folder=folder, task_id=runs.current(), on="probe", sleep=sleep):
            if search.ready(state_path, installed, files_probe.KEY):
                return True, None  # passed meanwhile: another task probed
            if held_back(state_path, files_probe.KEY, installed, now):
                return False, files_why(state_path, installed, now)
            out(f"probe: {FILES_WORDS} has no pass on Claude Code {installed}; probing (one Claude call)")
            result = check()
            if record_files(state_path, result, now) is None:
                out(f"probe: {FILES_WORDS} passed on Claude Code {result.claude_version}")
                return True, None
            why = files_why(state_path, result.claude_version, now)
            out(f"probe: {why}")
            return False, why
    return ready


# ---------- lift brief 1 (rows 4 and 6) and lift brief 2 (row 2): a check per agent, kept per installed version ----------

TOOL_NAMES = {"claude": "Claude Code", "chatgpt": "Codex", "cursor": "Cursor's agent"}


def agent_version(agent):
    """The installed version's reader by agent (lift brief 2, row 2): never a model call."""
    if agent == "chatgpt":
        from router import codex_probe  # kept local: it reads the worker
        return codex_probe.codex_version()
    if agent == "cursor":
        return cursor_worker.installed_version()
    return search.claude_version()


def _result_version(result):
    return getattr(result, "version", None) or getattr(result, "claude_version", None) or "unknown"


def record_key(state_path, key, result, now=None):
    """What a check named `key` found, kept per installed version (the result's `version`, or Claude's
    `claude_version`): a pass (any failure cleared), or the failure with its kind (could not run, or ran and failed).
    Returns the kind, or None on a pass."""
    version = _result_version(result)
    if result.passed:
        search.record_pass(state_path, version, now, key=key)
        clear_failure(state_path, key)
        return None
    search.clear(state_path, key=key)
    kind = COULD_NOT_RUN if could_not_run(result) else RAN_FAILED
    if version != "unknown":
        record_failure(state_path, key, version, kind, _reason(result), now)
    return kind


def key_why(state_path, key, words, version, now=None, *, agent="claude"):
    """Why the check `key` (named `words`) is off on the agent's `version`, or None when it passed. Pure."""
    tool = TOOL_NAMES.get(agent, agent)
    if version in (None, "unknown"):
        return f"{tool} gave no version, so its {words} can't be read"
    if search.ready(state_path, version, key):
        return None
    found = held_back(state_path, key, version, now)
    if found is not None and found.get("kind") == RAN_FAILED:
        return f"{tool} {version}'s {words} failed ({found.get('reason')})"
    if found is not None:
        return f"{tool} {version}'s {words} could not run ({found.get('reason')}); it is tried again {_retry_at(found)}"
    return f"{tool} {version}'s {words} hasn't run yet"


def key_gate(state_path, key, words, *, folder, out, check, agent="claude", version=None, now=None, sleep=time.sleep):
    """The gate a call asks (rules 2.60: probes run themselves): (True, None) when the check `key` passed on the agent's
    installed version; with no pass and no failure holding it back, the check runs first (`check`, one call of that
    agent), one probe of that agent at a time by its lock (`probe-claude`, `probe-chatgpt`); else (False, why)."""
    read_version = version or (lambda: agent_version(agent))
    tool = TOOL_NAMES.get(agent, agent)
    noun = {"claude": "Claude", "chatgpt": "ChatGPT", "cursor": "Cursor"}.get(agent, agent)

    def why(installed):
        return key_why(state_path, key, words, installed, now, agent=agent)

    def ready():
        try:
            installed = read_version()
        except Exception:  # noqa: BLE001 (a version that can't be read reads "unknown": the ability stays off)
            installed = "unknown"
        if installed == "unknown":
            return False, why(installed)
        if search.ready(state_path, installed, key):
            return True, None
        if held_back(state_path, key, installed, now):
            return False, why(installed)
        with locks.held(f"probe-{agent}", folder=folder, task_id=runs.current(), on="probe", sleep=sleep):
            if search.ready(state_path, installed, key):
                return True, None
            if held_back(state_path, key, installed, now):
                return False, why(installed)
            out(f"probe: {words} has no pass on {tool} {installed}; probing (one {noun} call)")
            result = check()
            if record_key(state_path, key, result, now) is None:
                out(f"probe: {words} passed on {tool} {_result_version(result)}")
                return True, None
            found = why(_result_version(result))
            out(f"probe: {found}")
            return False, found
    return ready


def record_survivor(state_path, version, now=None):
    """Lift brief 1, row 2 (the owner's Q2): a process that outlived a commands call's sweep turns commands off on that
    Claude Code version, as a failed commands check does."""
    from router import commands_probe  # it reads callrun and the workers; kept local
    record_failure(state_path, commands_probe.KEY, version, RAN_FAILED, "a process outlived the call's sweep", now)
    search.clear(state_path, key=commands_probe.KEY)
