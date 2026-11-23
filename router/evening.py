"""MCP brief 3, row 4 (the owner's answer 3): the evening check, on the dry run of a night (`sr auto … --on --dry-run
--evening`), and again at `--on` with the night flags. It refuses what is certain to stop the night and warns on the
rest: refused when the test command can't run, the next step's key or test command isn't set, or a keychain check can't
run; warned for a step naming a tier-4 path, a failing test run at the head, the plan's accounts and decisions, a
builder's command check not yet passed on the installed version (the router runs it before the first build), and the
Mac on battery (row 10). No model is called; the tests run in the router's sandbox, as `sr project test` runs them.
MCP cleanup, row 4 (C9): it also warns when the user's Claude Code settings don't connect Remote Control at start."""
import json
import os
from pathlib import Path

from router import tiers

CANT_RUN = "cant_run"
CANT_RUN_MARKS = ("command not found", "no such file", "could not start", "operation not permitted",
                  "sandbox-exec", "not permitted by the sandbox")
SECURITY = Path("/usr/bin/security")
# Each builder agent's command check, the one that holds the keychain check (search.KEYCHAIN_KEYS)
KEYCHAIN_KEY = {"claude": "claude_commands", "chatgpt": "codex_build"}
ROUTE_BUILDERS = ("claude",)  # [my call] a Route step's builder on a project in file mode: Claude, the code skill's best
BUILD_ROLES = ("build", "revise", "execute", "integrate")
REMOTE_WARNING = ("Remote Control isn't set to connect at start: the morning push will reach only the Mac (`/config` → "
                  "Enable Remote Control for all sessions).")
SETTINGS = None  # the user's Claude Code settings file; None: settings_path() (the suite points it at a temp file)


def settings_path(environ=None):
    """The user's Claude Code settings: `$CLAUDE_CONFIG_DIR/settings.json`, else `~/.claude/settings.json`."""
    base = (os.environ if environ is None else environ).get("CLAUDE_CONFIG_DIR")
    return Path(base) / "settings.json" if base else Path.home() / ".claude" / "settings.json"


def remote_control(path=None):
    """Row 4 (C9): None when the user's settings hold `"remoteControlAtStartup": true`, else the one warning (false, a
    missing key, a missing file or one that can't be read). Read only; one key. A project's settings can't turn it on
    (Claude Code ignores a `true` there), so only the user's file is read."""
    path = Path(path) if path is not None else (Path(SETTINGS) if SETTINGS is not None else settings_path())
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return REMOTE_WARNING
    return None if isinstance(found, dict) and found.get("remoteControlAtStartup") is True else REMOTE_WARNING


def tests_outcome(record, output_tail="", refused=None):
    """`cant_run`, `failed` or `passed` for a Test at the head (`record` as projtest keeps it, or None with `refused`
    the reason no Test could run), and its words."""
    if refused is not None or record is None:
        return {"outcome": CANT_RUN, "exit": None, "words": f"the tests can't run: {refused or 'no test command'}"}
    text = " ".join([str(record.get("summary") or ""), str(output_tail or "")]).lower()
    code = record.get("exit")
    if record.get("outcome") == "timed_out" or code in (126, 127) or any(m in text for m in CANT_RUN_MARKS):
        why = ("timed out" if record.get("outcome") == "timed_out" else
               f"exit {code}" if code in (126, 127) else next(m for m in CANT_RUN_MARKS if m in text))
        return {"outcome": CANT_RUN, "exit": code, "words": f"the test command can't run ({why}): {record.get('summary')}"}
    if record.get("outcome") == "passed":
        return {"outcome": "passed", "exit": code, "words": "the tests pass at the head"}
    return {"outcome": "failed", "exit": code, "words": f"the tests fail at the head: {record.get('summary')}"}


def builders(teams, presets_by_name):
    """The builder agents the plan's teams use: Route's, and each preset's build and revise stages' agents."""
    found = []
    for team in teams:
        agents = ROUTE_BUILDERS if team in (None, "", "route") else tuple(
            s.agent for s in getattr(presets_by_name.get(team), "stages", ()) if s.role in BUILD_ROLES)
        for agent in agents:
            if agent not in found:
                found.append(agent)
    return found


def journal_writable(path):
    path = Path(path)
    if path.exists():
        return os.access(path, os.W_OK)
    return path.parent.is_dir() and os.access(path.parent, os.W_OK)


def keychain(agents, *, passed, versions, journal, security=SECURITY):
    """For each builder agent with a command check: `state` passed (on the installed version, with the keychain check),
    `not_yet` (the router runs it before the first build) or `cant_run` (no `security`, or the journal can't be
    written)."""
    found = []
    can = Path(security).exists() and journal_writable(journal)
    for agent in agents:
        key = KEYCHAIN_KEY.get(agent)
        if key is None:
            continue
        version = (versions or {}).get(agent) or "unknown"
        state = ("cant_run" if not can else "passed" if passed(key, version) else "not_yet")
        found.append({"agent": agent, "key": key, "version": version, "state": state})
    return found


def check(*, tests, steps, needs, unmet, keychain_rows, battery=False, remote=None):
    """The evening's document: `tests` (tests_outcome), `steps` (each covered open step's tier-4 paths named), `needs`
    (the next step's unmet need, the accounts and decisions), `keychain`, then `refusals` [{code, words}] and `warnings`
    [words], by answer 3."""
    refusals, warnings = [], []
    if tests["outcome"] == CANT_RUN:
        refusals.append({"code": "cant_run", "words": tests["words"]})
    elif tests["outcome"] == "failed":
        warnings.append(tests["words"])
    if unmet is not None:
        refusals.append({"code": "need", "words": unmet["words"]})
    for row in keychain_rows:
        if row["state"] == "cant_run":
            refusals.append({"code": "keychain", "words": f"{row['agent']}'s keychain check can't run (no "
                                                          "/usr/bin/security, or its journal can't be written)"})
        elif row["state"] == "not_yet":
            warnings.append(f"{row['agent']}'s command check hasn't passed on {row['version']}: the router runs it "
                            "before the first build (a call or two)")
    named = []
    for k, text, done_when in steps:
        paths = tiers.tier4_named(text) + [p for p in tiers.tier4_named(done_when) if p not in tiers.tier4_named(text)]
        if paths:
            named.append({"k": k, "paths": paths})
            warnings.append(f"step {k} names {', '.join(paths)}: a fix there is tier 4 and closes the night")
    for need in needs:
        if need.get("kind") in ("account", "decision"):
            warnings.append(f"step {need.get('step') or '?'} needs {'an account' if need['kind'] == 'account' else 'a decision'}: "
                            f"{need.get('what')}")
    if battery:
        warnings.append("on battery: the Mac may sleep (plug it in and leave the lid open)")
    if remote:  # row 4 (C9): a warning, never a refusal
        warnings.append(remote)
    return {"tests": tests, "steps": named, "needs": {"unmet": unmet, "listed": [n for n in needs if n.get("kind") in
                                                                               ("account", "decision")]},
            "keychain": keychain_rows, "refusals": refusals, "warnings": warnings}
