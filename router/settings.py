"""Router settings that are neither agents nor skills, from config/settings.json (the owner's file: the router reads
it, never writes it). Brief 15 (rules v2.21, Relay): `grok_prompt_limit`, the longest prompt Grok Bot delivers
whole, measured once by Claude Code and written by the owner; until the owner does, the router uses 3,800.
Brief 21 (rules v2.30, Router for the interface; the owner's B1 amendment): `config/settings.local.json`, gitignored and
optional, overrides the tracked file key by key; it holds this Mac's own values, such as `report_path`, which never
goes in the tracked file (the repo goes public). `grok_timeout_minutes` (the Grok note's N), `memory` (auto or off,
shown; brief 22 acts on it) and `serve_port` (the port `sr serve` uses). Brief 26: `projects_root`."""
import json
import os
import re
import stat
import tempfile
from pathlib import Path

from router import safety

REPO_SETTINGS = safety.REPO_ROOT / "config" / "settings.json"
SETTINGS_PATH = REPO_SETTINGS                                       # tests point this elsewhere
LOCAL_PATH = safety.REPO_ROOT / "config" / "settings.local.json"    # gitignored; tests point this elsewhere too
DEFAULT_GROK_PROMPT_LIMIT = 3800
DEFAULT_SERVE_PORT = 8765  # the port `sr serve` used before brief 21 (router/page.py)
MEMORY_MODES = ("auto", "off")
SOURCE = "config/settings.json"
# Build brief 24 (decision 11): the repo Grok Bot's results land in is a setting, `owner/name`, never spelled in the code.
# GitHub's own characters: an owner of letters, digits and single dashes (no dash at either end, at most 39), a name of
# letters, digits, `.`, `_` and `-` (never `.` or `..`). It goes into gh's argument list and an API path, so its shape is
# checked before any reader uses it.
INBOX_KEY = "grok_inbox_repo"
INBOX_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}/(?!\.\.?$)[A-Za-z0-9._-]{1,100}")
# Build brief 25 (decision 5): the folders `sr project add` never registers, by path and by name. A list of absolute or
# `~` paths in the local file only (the owner's holds their own folder); the tracked file names none, so the code spells none.
NEVER_KEY = "never_register"


def _load(path):
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _read():
    """The tracked settings with the local file's keys over them (brief 21). An unreadable local file overrides nothing."""
    return {**_load(SETTINGS_PATH), **_load(LOCAL_PATH)}


def read():
    """Every setting, the local file's over the tracked file's."""
    return _read()


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def inbox_repo(doc=None):
    """(the inbox repo `owner/name`, None) from the settings (the local file's over the tracked one), or (None, why not)
    in words: unset, or not owner/name. `doc` is the settings already read (availability is pure); None reads them."""
    value = (_read() if doc is None else doc).get(INBOX_KEY)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "no inbox repo in settings"
    if not isinstance(value, str) or not INBOX_REPO.fullmatch(value.strip()):
        return None, f"{INBOX_KEY} in settings isn't owner/name"
    return value.strip(), None


def never_register(doc=None):
    """(the never_register folders, None) with `~` expanded; absent or [] is ([], None): nothing is refused. Anything but
    a list of absolute or `~` paths is (None, why), and the registry then refuses every add until it is fixed (a typo
    never quietly drops the protection). `doc` is the settings already read; None reads them."""
    value = (_read() if doc is None else doc).get(NEVER_KEY)
    if value is None:
        return [], None
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip()
                                              and (v.strip().startswith("~") or Path(v.strip()).is_absolute())
                                              for v in value):
        return None, f"{NEVER_KEY} in settings isn't a list of paths"
    return [Path(v.strip()).expanduser() for v in value], None


# Build brief 31 (decision 10): the parts of a `.env` name Run refuses, in this Mac's local file only (never a tracked
# file, so the code and the public copy name none). A missing key is an empty list; anything but a list of words refuses
# every Run until it is fixed (a typo never quietly drops the protection).
NEVER_RUN_KEY = "never_run_env"


def never_run_env():
    """(the name parts, None), or (None, why) when the setting isn't a list of words."""
    value = _load(LOCAL_PATH).get(NEVER_RUN_KEY)
    if value is None:
        return [], None
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        return None, f"{NEVER_RUN_KEY} in this Mac's local settings isn't a list of words"
    return [v.strip() for v in value], None


# The connector brief (row 4): the words `sr connectors add` refuses in a server's host or name, in this Mac's local file
# only (the owner sets it; the tracked file and the code name none). A missing key is an empty list; anything but a list of
# words refuses every Add until it is fixed.
NEVER_CONNECT_KEY = "never_connect"


def never_connect():
    """(the words, None), or (None, why) when the setting isn't a list of words."""
    value = _load(LOCAL_PATH).get(NEVER_CONNECT_KEY)
    if value is None:
        return [], None
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        return None, f"{NEVER_CONNECT_KEY} in this Mac's local settings isn't a list of words"
    return [v.strip() for v in value], None


# The connector brief (rules 2.57, Connectors): the limits on a task's connector calls, in config/settings.json.
CONNECTOR_DEFAULTS = {"connector_calls_max": 5, "connector_data_max": 50000, "connector_writes_max": 10,
                      "connector_code_max": 4000, "connector_check_minutes": 10}


def connector_setting(name):
    """(value, where it came from) for one of CONNECTOR_DEFAULTS. KeyError on any other name."""
    default = CONNECTOR_DEFAULTS[name]
    doc = _read()
    if name not in doc:
        return default, "default"
    if _positive_int(doc[name]):
        return doc[name], SOURCE
    return default, f"default; {name} in {SOURCE} is not a positive whole number"


# Lift brief 1, row 2 (rules 2.60, Limits): the stuck watcher and the per-call ceiling, in whole minutes
LIMIT_DEFAULTS = {"stuck_minutes": 10, "call_ceiling_minutes": 60}


def limit_setting(name):
    """(value, where it came from) for one of LIMIT_DEFAULTS. KeyError on any other name."""
    default = LIMIT_DEFAULTS[name]
    doc = _read()
    if name not in doc:
        return default, "default"
    if _positive_int(doc[name]):
        return doc[name], SOURCE
    return default, f"default; {name} in {SOURCE} is not a positive whole number"


# Build brief 26 (decision 8): where `sr project new` makes a project's folder. Optional; the default lives here, so the
# tracked settings file needs no key. A value that is not absolute once `~` is expanded refuses every `new`.
PROJECTS_ROOT_KEY = "projects_root"
DEFAULT_PROJECTS_ROOT = "~/Projects"


def projects_root_written(doc=None):
    """projects_root as written in the settings (shown in status), or the default when it is absent."""
    value = (_read() if doc is None else doc).get(PROJECTS_ROOT_KEY)
    return DEFAULT_PROJECTS_ROOT if value is None else value if isinstance(value, str) else json.dumps(value)


def projects_root(doc=None):
    """(the projects root with `~` expanded, None), or (None, why not) in words. Absent is the default, ~/Projects."""
    value = (_read() if doc is None else doc).get(PROJECTS_ROOT_KEY)
    if value is None:
        return Path(DEFAULT_PROJECTS_ROOT).expanduser(), None
    if not isinstance(value, str) or not value.strip() or not Path(value.strip()).expanduser().is_absolute():
        return None, f"{PROJECTS_ROOT_KEY} in settings isn't an absolute or ~ path"
    return Path(value.strip()).expanduser(), None


COPIES_ROOT_KEY = "copies_root"  # brief 29.1 (decision 6): in the local settings only; the default lives in router/copies.py


def copies_root(doc=None):
    """(the copies root with `~` expanded, None); (None, None) when the setting is absent (the default); (None, why) for a
    value that isn't an absolute or ~ path."""
    value = (_read() if doc is None else doc).get(COPIES_ROOT_KEY)
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip() or not Path(value.strip()).expanduser().is_absolute():
        return None, f"{COPIES_ROOT_KEY} in settings isn't an absolute or ~ path"
    return Path(value.strip()).expanduser(), None


def grok_timeout_minutes():
    """N for the Grok timeout note (decision 5; the owner, 15 Oct: 5): a whole number of minutes above 0, or None (no note)."""
    value = _read().get("grok_timeout_minutes")
    return value if _positive_int(value) else None


MEMORY_PROBLEM = "the memory setting isn't auto or off, so memory is off"


def memory_mode():
    """`auto` (the default) or `off` (rules v2.30, Memory, Down). Read and shown in brief 21; brief 22 acts on it. The
    memory brief (fix 1, rules 2.56): a missing key means `auto`; any value but `auto` or `off` reads as `off`, so a typo
    can never turn memory on (`memory_problem` says so)."""
    doc = _read()
    if "memory" not in doc:
        return "auto"
    value = doc["memory"]
    return value if value in MEMORY_MODES else "off"


def memory_problem():
    """The memory brief (fix 1): the line for a `memory` value that is neither `auto` nor `off`, never echoing the value;
    None when the setting is fine or missing."""
    doc = _read()
    return MEMORY_PROBLEM if "memory" in doc and doc["memory"] not in MEMORY_MODES else None


SUBAGENTS_KEY, SUBAGENTS_MAX_KEY = "subagents", "subagents_max"  # lift brief 3, row 4 (Q12, Q13): local settings only
SUBAGENTS_DEFAULT_MAX = 3  # the owner's answer 5
SUBAGENTS_PROBLEM = "the subagents setting isn't on or off, so sub-agents are off"
SUBAGENTS_MAX_PROBLEM = "subagents_max isn't a whole number from 1, so it reads 3"


def subagents():
    """(on, problem): `subagents` reads `on` or `off`; missing reads off; any other value reads off, with the line status
    says (never echoing the value)."""
    doc = _read()
    if SUBAGENTS_KEY not in doc:
        return False, None
    value = doc[SUBAGENTS_KEY]
    if value in ("on", "off"):
        return value == "on", None
    return False, SUBAGENTS_PROBLEM


def subagents_max():
    """(n, problem): `subagents_max`, any whole number from 1 (no ceiling); missing reads 3; a bad value reads 3, said."""
    doc = _read()
    if SUBAGENTS_MAX_KEY not in doc:
        return SUBAGENTS_DEFAULT_MAX, None
    value = doc[SUBAGENTS_MAX_KEY]
    return (value, None) if _positive_int(value) else (SUBAGENTS_DEFAULT_MAX, SUBAGENTS_MAX_PROBLEM)


class SettingsError(safety.SafeError):
    """Brief 27: the local settings file can't take the write (not a JSON object). Its bytes are left as they were."""


LOCAL_NAME = "config/settings.local.json"


def set_memory(mode):
    """Brief 27 (decision 2): `memory` in this Mac's local settings file, the one key `sr memory on|off` writes. Returns
    (the mode before, whether anything was written); already as asked writes nothing. A missing file is made holding the
    key alone, mode 0600; an existing one keeps every other key and value, in order, and its mode, rewritten through a
    temporary file beside it and `os.replace`, so it is never half-written. Not a JSON object: SettingsError, nothing
    written. The tracked file is never written."""
    if mode not in MEMORY_MODES:
        raise ValueError(f"memory is one of {', '.join(MEMORY_MODES)}")
    path = Path(LOCAL_PATH)
    try:
        raw = path.read_text()
    except FileNotFoundError:
        raw = None
    except OSError:
        raise SettingsError(f"{LOCAL_NAME} could not be read") from None
    if raw is None:
        doc, perms = {}, 0o600
    else:
        try:
            doc = json.loads(raw)
        except ValueError:
            raise SettingsError(f"{LOCAL_NAME} is not JSON") from None
        if not isinstance(doc, dict):
            raise SettingsError(f"{LOCAL_NAME} is not a JSON object")
        perms = stat.S_IMODE(os.stat(path).st_mode)
    was = memory_mode()
    if was == mode and memory_problem() is None:  # the memory brief (fix 1): a bad value is rewritten as asked
        return was, False
    doc["memory"] = mode
    fd, temp = tempfile.mkstemp(dir=str(path.parent), prefix=".settings.local.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc, indent=2) + "\n")
        os.chmod(temp, perms)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return was, True


def set_local_keys(keys):
    """Lift brief 1 (`sr commands domains`): these keys in this Mac's local settings file, every other key and its value
    kept in order, the file's mode kept (0600 when made), rewritten through a temporary file and `os.replace`. Not a JSON
    object: SettingsError, nothing written. The tracked file is never written."""
    path = Path(LOCAL_PATH)
    try:
        raw = path.read_text()
    except FileNotFoundError:
        raw = None
    except OSError:
        raise SettingsError(f"{LOCAL_NAME} could not be read") from None
    if raw is None:
        doc, perms = {}, 0o600
    else:
        try:
            doc = json.loads(raw)
        except ValueError:
            raise SettingsError(f"{LOCAL_NAME} is not JSON") from None
        if not isinstance(doc, dict):
            raise SettingsError(f"{LOCAL_NAME} is not a JSON object")
        perms = stat.S_IMODE(os.stat(path).st_mode)
    doc.update(keys)
    fd, temp = tempfile.mkstemp(dir=str(path.parent), prefix=".settings.local.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc, indent=2) + "\n")
        os.chmod(temp, perms)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def serve_port():
    """The port `sr serve` listens on, 127.0.0.1 only: a port number, else the default."""
    value = _read().get("serve_port")
    return value if _positive_int(value) and value <= 65535 else DEFAULT_SERVE_PORT


def report_path():
    """Where Claude Code's report is written (`~` expanded), or None when unset: then the page has no report button.
    The owner sets it in config/settings.local.json, never in the tracked file."""
    value = _read().get("report_path")
    return str(Path(value).expanduser()) if isinstance(value, str) and value.strip() else None


def grok_prompt_limit():
    """(the limit in characters, where it came from): the owner's number from config/settings.json, or the default
    with the reason. Read on every Grok send, so a number the owner writes counts from the next call."""
    doc = _read()
    if "grok_prompt_limit" not in doc:
        return DEFAULT_GROK_PROMPT_LIMIT, "default"
    value = doc["grok_prompt_limit"]
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value, SOURCE
    return DEFAULT_GROK_PROMPT_LIMIT, f"default; grok_prompt_limit in {SOURCE} is not a positive whole number"


# Brief 30 (decisions 7 and 12): the router notes' cap (the whole file) and a project's notes' cap, in characters. Phase 0
# proposed both from the log: 6,000 keeps a full file under half of a typical Claude prompt; 20,000 sits well above the
# largest project's notes today (2,308).
NOTES_DEFAULTS = {"notes_max": 6000, "project_notes_max": 20000, "spec_max": 20000,  # MCP brief 3, row 3
                  "notes_piece_max": 8000,  # lift brief 1, row 8: each router notes piece  # brief 33.2: the spec's cap
                  "plan_steps_max": 24}  # MCP brief 3, row 2 (A9): a plan's steps, at least 1, no ceiling in code


def notes_setting(name):
    """(value, where it came from) for `notes_max`, `project_notes_max`, `spec_max`, `notes_piece_max` or
    `plan_steps_max`. KeyError on any other name."""
    default = NOTES_DEFAULTS[name]
    doc = _read()
    if name not in doc:
        return default, "default"
    value = doc[name]
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value, SOURCE
    return default, f"default; {name} in {SOURCE} is not a positive whole number"


# MCP brief 3, row 10 (decision 20): how long a night run keeps the Mac awake after a stop a door may open, in minutes
NIGHT_DEFAULTS = {"night_awake_minutes": 60}


def night_setting(name):
    """(value, where it came from) for `night_awake_minutes`. KeyError on any other name."""
    default = NIGHT_DEFAULTS[name]
    doc = _read()
    if name not in doc:
        return default, "default"
    value = doc[name]
    if _positive_int(value):
        return value, SOURCE
    return default, f"default; {name} in {SOURCE} is not a positive whole number"


# Build brief 33 (decisions 9 and 14): the cut on a from-block (an earlier result a task builds from) and a project's cap
# on open ideas, in characters and ideas.
# Brief 33.4 (decisions 11 and 15): an idea's cap in the New project sheet; the ideas a suggest reads, in characters
NEXT_STEPS_DEFAULTS = {"from_max": 20000, "ideas_max": 50, "idea_max": 2000, "suggest_ideas_chars": 6000}


def next_steps_setting(name):
    """(value, where it came from) for `from_max`, `ideas_max`, `idea_max` or `suggest_ideas_chars`. KeyError on any other
    name."""
    default = NEXT_STEPS_DEFAULTS[name]
    doc = _read()
    if name not in doc:
        return default, "default"
    value = doc[name]
    if _positive_int(value):
        return value, SOURCE
    return default, f"default; {name} in {SOURCE} is not a positive whole number"


# Build brief 19 (rules v2.27, Memory, "Caps, in code"; decision 9): where the store is and the caps on the block.
# The owner's file is read on every use; a missing or bad key falls back to the default with the reason.
MEMORY_DEFAULTS = {
    "memory_url": "http://127.0.0.1:8888",
    "memory_bank": "super-router",
    "memory_newest": 3,   # brief 29.1 (decision 25): the tag's newest delivered tasks, first, never ranked
    "memory_matches": 5,  # ...then up to five search matches not among them (in place of memory_max_items 5)
    "memory_max_chars": 8000,  # the memory brief (step 6): at 2,000, 20 of the 39 stored tasks were cut
    "memory_query_chars": 1500,
    "memory_fetch_tokens": 2000,  # the memory brief (steps 4 and 5): the recall's token cap; 8,000 read 7 more Wrong
    # memories on the answer key, so the owner chose 2,000 (option A at stop 3, 5 Nov)
}


def memory_setting(name):
    """(value, where it came from) for one of the seven memory keys. KeyError on any other name."""
    default = MEMORY_DEFAULTS[name]
    doc = _read()
    if name not in doc:
        return default, "default"
    value = doc[name]
    if isinstance(default, int):
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value, SOURCE
        return default, f"default; {name} in {SOURCE} is not a positive whole number"
    if isinstance(value, str) and value.strip():
        return value.strip(), SOURCE
    return default, f"default; {name} in {SOURCE} is not a non-empty string"
