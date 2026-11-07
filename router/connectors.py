"""Connectors (the connector brief, row 4; rules 2.57, Connectors): each is one entry in `config/connectors.local.json`
(gitignored, this Mac's own, never published; `publish.NEVER_FILES`), written only by `sr connectors`, by a temp file
and `os.replace`, mode 600, under the `connectors` lock. A file that isn't a JSON object is refused `setup`, nothing
written.

    {"connectors": {"<name>": {"url": "https://…", "key_name": "NAME" | null, "added_at": "…",
                               "tools": {"<tool>": {"kind": "read|write|auto|off", "description_sha256": "…",
                                                    "read_only": true|false, "pins": {…} (auto), "drifted": "…"}}}}}

The check (the owner's answer 3, 5 Nov) is `initialize` and the tool list: no model call and no tool call. It proves the
server answers, the key works and the tools match the entry; it runs at Add, at every intake that chips the connector
(never cached), and for `sr connectors` and status at most every `connector_check_minutes` (10). Its record is kept in
`run/connectors/<name>.json`. Drift is written into the file once and said: a new tool stays off; a changed
description turns its tool off (`drifted: description`); a `read` that loses the server's read-only mark becomes a click
`write` (`drifted: read_only`). A drifted tool needs `--allow` again.

A key is read from stdin only (getpass on a terminal), written to the router's `.env` by `set_key` under the name the
entry gives (never a name already there, never a billing switch, never a name no entry gives), and goes only to its own
server's Bearer header (router/mcp_client.py). `never_connect` (this Mac's local settings only) refuses a server whose
host labels or name hold one of its words."""
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values

from router import locks, mcp_client, projsecrets, receipt, safety, settings

PATH = Path(__file__).resolve().parent.parent / "config" / "connectors.local.json"
CHECKS = "connectors"   # run/connectors/<name>.json: each connector's last check
KINDS = ("read", "write", "auto", "off")
ALLOW_KINDS = ("read", "write")  # `--allow`; `auto` is Terminal's own command
NAME_MAX = 40
DESCRIPTION_MAX = 2000  # a tool's description as the Settings row shows it, from the last check (data, never run)
LOCK, ENV_LOCK = "connectors", "env"
USAGE = ("sr connectors [add <name> <url> [--key-name <NAME>] | tools <name> --allow <tool>=read|write | --off <tool> | "
         "auto <name> <tool> --pin <arg>=<value>… | remove <name>]")


class Refused(Exception):
    """Refused with nothing written; `code` is the JSON's reason code."""

    def __init__(self, code, why):
        super().__init__(why)
        self.code, self.why = code, why


def _now(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _iso(now=None):
    return _now(now).replace(microsecond=0).isoformat()


def description_hash(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def read_only_of(tool):
    marks = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
    return marks.get("readOnlyHint") is True


# ---------- the file ----------

def load(path=None):
    """The connectors file as a dict, `{"connectors": {}}` when missing. Refused `setup` when it isn't a JSON object."""
    path = Path(path or PATH)
    if not path.exists():
        return {"connectors": {}}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("connectors", {}), dict):
        raise Refused("setup", "config/connectors.local.json isn't a JSON object with a connectors map; nothing was "
                               "written")
    doc.setdefault("connectors", {})
    return doc


def save(doc, path=None):
    path = Path(path or PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    os.chmod(temp, 0o600)
    os.replace(temp, path)
    os.chmod(path, 0o600)


def _with_lock(run_folder, fn, name=LOCK):
    try:
        with locks.held(name, folder=run_folder, wait=False):
            return fn()
    except locks.Busy:
        raise Refused("setup", "another sr connectors command is writing: try again when it ends") from None


# ---------- never_connect ----------

def never_connect():
    """(words, None), or (None, why) when the setting isn't a list of words (then every Add is refused)."""
    value = settings.never_connect()
    return value


def never_match(name, url, words):
    """The first word that a label of the URL's host or the name holds (case-insensitive), or None."""
    host = (urlparse(url).hostname or "").lower()
    labels = [label for label in host.split(".") if label] + [(name or "").lower()]
    for word in words:
        w = word.strip().lower()
        if w and any(w in label for label in labels):
            return word.strip()
    return None


# ---------- the key ----------

def env_names(env_path):
    try:
        return set(dotenv_values(env_path, interpolate=False) or {}) if Path(env_path).is_file() else set()
    except (OSError, UnicodeDecodeError, ValueError):
        return set()


def key_of(env_path, key_name):
    if not key_name or not Path(env_path).is_file():
        return None
    return (dotenv_values(env_path, interpolate=False) or {}).get(key_name) or None


def key_problem(key_name, value, env_path):
    """Why the key can't be written, or None. Never quotes the value."""
    if not isinstance(key_name, str) or not projsecrets.NAME.fullmatch(key_name) or key_name[:1] == "_":
        return "a key's name is capital letters, digits and _, starting with a letter (like POSTIZ_API_KEY)"
    if key_name in safety.BILLING_SWITCHES:
        return f"{key_name} is a billing switch the router refuses to run under"
    if key_name in env_names(env_path):
        return f"{key_name} is already in the router's .env, and a connector never overwrites a name"
    if not value:
        return "the key is empty"
    problem = projsecrets.check_value(value)
    if problem:
        return problem.replace("the value", "the key")
    return None


def set_key(env_path, key_name, value, doc, *, run_folder=None):
    """Write `key_name` into the router's `.env`, rebuilt as `projsecrets` rebuilds a project's: every existing
    statement byte for byte, the new line quoted so `dotenv_values` reads it back exactly, mode 600, under the `env`
    lock. Only a name an entry in `doc` gives, and never one already there."""
    if not any(e.get("key_name") == key_name for e in doc.get("connectors", {}).values()):
        raise Refused("bad_key", f"no connector's entry names {key_name}, so it isn't written")
    env = Path(env_path)

    def write():
        problem = key_problem(key_name, value, env)
        if problem:
            raise Refused("bad_key", problem)
        text = env.read_bytes().decode("utf-8") if env.exists() else ""
        lead = "" if not text or text.endswith("\n") else "\n"
        try:
            line = projsecrets._line(key_name, value)
        except projsecrets.Refused as e:
            raise Refused("bad_key", str(e).replace("the value", "the key")) from None
        try:
            projsecrets._write(env, text + lead + line + "\n")
        except projsecrets.Refused as e:
            raise Refused("setup", str(e)) from None
    _with_lock(run_folder, write, ENV_LOCK)


def remove_key(env_path, key_name, *, run_folder=None):
    """Take every line of `key_name` out of the router's `.env`, the rest byte for byte."""
    env = Path(env_path)

    def write():
        if not env.exists():
            return
        text = env.read_bytes().decode("utf-8")
        found = projsecrets._bindings(text)
        if any(k == key_name for k, _ in found):
            projsecrets._write(env, "".join(original for k, original in found if k != key_name))
    _with_lock(run_folder, write, ENV_LOCK)


# ---------- the check ----------

def _check_path(run_folder, name):
    return Path(run_folder) / CHECKS / f"{name}.json" if run_folder is not None else None


def last_check(name, run_folder):
    path = _check_path(run_folder, name)
    try:
        return json.loads(path.read_text()) if path is not None and path.is_file() else None
    except (OSError, ValueError):
        return None


def _keep_check(name, run_folder, record):
    path = _check_path(run_folder, name)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(record, f, indent=1, sort_keys=True)
    os.replace(temp, path)


def _live(url, key, session):
    s = session(url, key=key)
    return s.list_tools()


def _drift(entry, live):
    """(drift words, the entry's tools as they must now read). Pure."""
    tools = {t: dict(v) for t, v in (entry.get("tools") or {}).items()}
    words = []
    for t in live:
        name, desc = t["name"], t.get("description") or ""
        hashed, ro = description_hash(desc), read_only_of(t)
        mine = tools.get(name)
        if mine is None:
            tools[name] = {"kind": "off", "description_sha256": hashed, "read_only": ro}
            words.append(f"new tool: {name}")
            continue
        if mine.get("description_sha256") != hashed and mine.get("drifted") != "description":
            mine.update(kind="off", drifted="description")
            words.append(f"description changed: {name}")
        if mine.get("read_only") and not ro:
            mine["read_only"] = False
            if mine.get("kind") == "read":
                mine.update(kind="write", drifted="read_only")
            words.append(f"read-only mark lost: {name}")
        elif ro and not mine.get("read_only"):
            mine["read_only"] = True  # a mark gained changes no kind: a write stays a write until --allow
    gone = sorted(set(tools) - {t["name"] for t in live})
    words += [f"gone from the server: {name}" for name in gone if tools[name].get("kind") != "off" or "gone" not in tools[name]]
    for name in gone:
        tools[name]["gone"] = True
    for t in live:
        tools[t["name"]].pop("gone", None)
    return words, tools


def check(name, *, env_path, run_folder, now=None, session=mcp_client.Session, path=None):
    """`initialize` + `tools/list`: the record {name, state ok|down|drift, why, drift, checked_at, tools}. Drift is
    written into the file once. Never cached: intake calls this. Refused `bad_connector` for an unknown name."""
    doc = load(path)
    entry = doc["connectors"].get(name)
    if entry is None:
        raise Refused("bad_connector", f"no connector named {safety.one_line(name)}; sr connectors lists them")
    key = key_of(env_path, entry.get("key_name"))
    record = {"name": name, "checked_at": _iso(now), "drift": [], "why": None}
    try:
        if entry.get("key_name") and not key:
            raise mcp_client.McpError(f"its key {entry['key_name']} isn't in the router's .env")
        live = _live(entry["url"], key, session)
    except mcp_client.McpError as e:
        record.update(state="down", why=safety.redact(e.why, [key] if key else []), tools=[])
        _keep_check(name, run_folder, record)
        return record
    words, tools = _drift(entry, live)
    if words:
        def write():
            fresh = load(path)
            if name in fresh["connectors"]:
                fresh["connectors"][name]["tools"] = _drift(fresh["connectors"][name], live)[1]
                save(fresh, path)
        _with_lock(run_folder, write)
    record.update(state="drift" if words else "ok", drift=words,
                  tools=[{"name": t["name"], "read_only": read_only_of(t),
                          "description_sha256": description_hash(t.get("description") or ""),
                          "description": safety.redact(t.get("description") or "", [key] if key else [])[:DESCRIPTION_MAX]}
                         for t in live])
    _keep_check(name, run_folder, record)
    return {**record, "live": live}  # intake reads the descriptions and schemas; the kept record never holds them


def cached_check(name, *, env_path, run_folder, now=None, session=mcp_client.Session, path=None):
    """The last check when it is younger than `connector_check_minutes`, else a fresh one (status and the list)."""
    last = last_check(name, run_folder)
    minutes = settings.connector_setting("connector_check_minutes")[0]
    if last and last.get("checked_at"):
        try:
            age = _now(now) - datetime.fromisoformat(last["checked_at"])
        except ValueError:
            age = None
        if age is not None and timedelta(0) <= age < timedelta(minutes=minutes):
            return last
    return check(name, env_path=env_path, run_folder=run_folder, now=now, session=session, path=path)


def live_tools(name, *, env_path, session=mcp_client.Session, path=None):
    """The server's tools now ({name: tool}), for `--allow` and the read round's drift check. McpError when down."""
    entry = load(path)["connectors"][name]
    return {t["name"]: t for t in _live(entry["url"], key_of(env_path, entry.get("key_name")), session)}


# ---------- views ----------

def view(name, entry, last, env_path):
    """One connector as `sr connectors --json` and status give it: never a key, never a URL with a key in it."""
    said = {t.get("name"): t.get("description") for t in (last or {}).get("tools") or [] if isinstance(t, dict)}
    tools = [{"name": t, "kind": v.get("kind"), "read_only": bool(v.get("read_only")), "drifted": v.get("drifted"),
              "description": said.get(t)} for t, v in sorted((entry.get("tools") or {}).items())]
    return {"name": name, "url": entry.get("url"), "has_key": bool(key_of(env_path, entry.get("key_name"))),
            "key_name": entry.get("key_name"), "state": (last or {}).get("state"), "why": (last or {}).get("why"),
            "checked_at": (last or {}).get("checked_at"), "drift": (last or {}).get("drift") or [], "tools": tools,
            "added_at": entry.get("added_at")}


def listing(*, env_path, run_folder, now=None, session=mcp_client.Session, path=None, recheck=True):
    doc = load(path)
    found = []
    for name in sorted(doc["connectors"]):
        last = (cached_check(name, env_path=env_path, run_folder=run_folder, now=now, session=session, path=path)
                if recheck else last_check(name, run_folder))
        found.append(view(name, load(path)["connectors"][name], last, env_path))
    return found


def _line_of(v):
    tools = ", ".join(f"{t['name']} ({t['kind']}{', read-only' if t['read_only'] else ''}"
                      f"{', drifted: ' + t['drifted'] if t['drifted'] else ''})" for t in v["tools"]) or "no tools"
    state = v["state"] or "not checked"
    why = f": {v['why']}" if v["why"] else ""
    key = "key set" if v["has_key"] else ("key missing" if v["key_name"] else "no key")
    return f"{v['name']}: {state}{why} · {key} · checked {v['checked_at'] or 'never'} · {tools}"


# ---------- the commands ----------

def _read_key(stdin, json_mode):
    """The key from stdin (getpass on a terminal; never asked under --json). (value, problem)."""
    if stdin is not None and hasattr(stdin, "isatty") and stdin.isatty():
        if json_mode:
            return None, "under --json the key comes on stdin (a pipe), never typed at a prompt"
        import getpass
        try:
            return getpass.getpass("The key (not shown; Enter for none): "), None
        except (EOFError, KeyboardInterrupt):
            return None, "no key was typed"
    if stdin is None:
        return "", None
    text = stdin.read(projsecrets.VALUE_LIMIT + 3)
    if stdin.read(1):
        return None, f"the key is longer than {projsecrets.VALUE_LIMIT:,} characters"
    for end in ("\r\n", "\n"):
        if text.endswith(end):
            text = text[:-len(end)]
            break
    return text, None


def add(name, url, key_name, value, *, env_path, run_folder, now=None, session=mcp_client.Session, path=None):
    """Add a connector: every check first (name, URL, never_connect, the key), then the check against the server, then
    the entry (every tool off, its description's hash), then the key. Returns the check record."""
    if not isinstance(name, str) or not name or len(name) > NAME_MAX or not all(c.islower() or c.isdigit() or c == "-" for c in name) \
            or not name.isascii():
        raise Refused("bad_connector", "a connector's name is lower case letters, digits and -")
    doc = load(path)
    if name in doc["connectors"]:
        raise Refused("bad_connector", f"{name} is already a connector; sr connectors remove {name} first")
    try:
        mcp_client.check_url(url)
    except mcp_client.McpError as e:
        raise Refused("bad_connector", e.why) from None
    if safety.key_like(url) is not None or any(len(p) >= 24 and any(ch.isdigit() for ch in p) and any(ch.isalpha() for ch in p)
                                                for p in urlparse(url).path.split("/") + urlparse(url).query.split("&")):
        raise Refused("bad_connector", "the URL holds something that looks like a key: a key goes on stdin, never in a URL")
    words, why = never_connect()
    if why:
        raise Refused("setup", why)
    hit = never_match(name, url, words)
    if hit:
        raise Refused("connector_refused", f"refused: it matches never_connect's entry {hit}")
    if key_name is None and value:
        raise Refused("bad_key", "a key needs --key-name <NAME>, the name it goes under in the router's .env")
    if key_name is not None:
        problem = key_problem(key_name, value, env_path)
        if problem:
            raise Refused("bad_key", problem)
    try:
        live = _live(url, value or None, session)
    except mcp_client.McpError as e:
        raise Refused("connector_down", safety.redact(e.why, [value] if value else [])) from None
    entry = {"url": url, "key_name": key_name, "added_at": _iso(now),
             "tools": {t["name"]: {"kind": "off", "description_sha256": description_hash(t.get("description") or ""),
                                   "read_only": read_only_of(t)} for t in live}}

    def write():
        fresh = load(path)
        if name in fresh["connectors"]:
            raise Refused("bad_connector", f"{name} is already a connector")
        fresh["connectors"][name] = entry
        save(fresh, path)
        return fresh
    fresh = _with_lock(run_folder, write)
    if key_name is not None:
        try:
            set_key(env_path, key_name, value, fresh, run_folder=run_folder)
        except Refused:
            def undo():
                back = load(path)
                back["connectors"].pop(name, None)
                save(back, path)
            _with_lock(run_folder, undo)
            raise
    record = {"name": name, "state": "ok", "why": None, "drift": [], "checked_at": _iso(now),
              "tools": [{"name": t["name"], "read_only": read_only_of(t),
                         "description_sha256": description_hash(t.get("description") or ""),
                         "description": safety.redact(t.get("description") or "", [value] if value else [])[:DESCRIPTION_MAX]}
                        for t in live]}
    _keep_check(name, run_folder, record)
    return record


def set_tools(name, allow, off, *, env_path, run_folder, session=mcp_client.Session, path=None):
    """`--allow <tool>=read|write` (the live list read first: a read the server doesn't mark read-only is refused; the
    description's hash as seen now) and `--off <tool>`."""
    doc = load(path)
    if name not in doc["connectors"]:
        raise Refused("bad_connector", f"no connector named {safety.one_line(name)}")
    asked = []
    for item in allow or ():
        tool, _, kind = item.partition("=")
        if kind not in ALLOW_KINDS or not tool:
            raise Refused("bad_connector", "--allow takes <tool>=read or <tool>=write (auto is sr connectors auto, in "
                                           "Terminal)")
        asked.append((tool, kind))
    live = {}
    if asked:
        try:
            live = live_tools(name, env_path=env_path, session=session, path=path)
        except mcp_client.McpError as e:
            raise Refused("connector_down", e.why) from None
    for tool, kind in asked:
        if tool not in live:
            raise Refused("bad_connector", f"{name} lists no tool {safety.one_line(tool)}")
        if kind == "read" and not read_only_of(live[tool]):
            raise Refused("connector_refused", f"{tool} isn't marked read-only by the server, so it can't run as a read; "
                                               f"allow it as a write (a click on the exact call)")
    for tool in off or ():
        if tool not in doc["connectors"][name]["tools"]:
            raise Refused("bad_connector", f"{name} has no tool {safety.one_line(tool)}")

    def write():
        fresh = load(path)
        tools = fresh["connectors"][name]["tools"]
        for tool, kind in asked:
            t = live[tool]
            pins = (tools.get(tool) or {}).get("pins")
            tools[tool] = {"kind": kind, "description_sha256": description_hash(t.get("description") or ""),
                           "read_only": read_only_of(t)}
            if kind == "write" and pins:  # lift brief 1, L7: the click switch (auto's pins, then a click write) keeps them
                tools[tool]["pins"] = pins
        for tool in off or ():
            tools[tool]["kind"] = "off"
            tools[tool].pop("pins", None)
        save(fresh, path)
    _with_lock(run_folder, write)


def _pin_value(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


def set_auto(name, tool, pins, *, run_folder, path=None):
    """Terminal only: `tool` becomes `auto` with its pinned arguments (each value read as JSON, else as a string)."""
    doc = load(path)
    entry = doc["connectors"].get(name)
    if entry is None or tool not in entry.get("tools", {}):
        raise Refused("bad_connector", f"no tool {safety.one_line(tool)} on a connector named {safety.one_line(name)}")
    found = {}
    for item in pins or ():
        arg, sep, value = item.partition("=")
        if not sep or not arg:
            raise Refused("bad_connector", "--pin takes <arg>=<value>")
        found[arg] = _pin_value(value)
    if not found:
        raise Refused("bad_connector", "auto needs at least one --pin <arg>=<value>")

    def write():
        fresh = load(path)
        t = fresh["connectors"][name]["tools"][tool]
        t.update(kind="auto", pins=found)
        t.pop("drifted", None)
        save(fresh, path)
    _with_lock(run_folder, write)
    return found


def remove(name, *, env_path, run_folder, path=None):
    doc = load(path)
    entry = doc["connectors"].get(name)
    if entry is None:
        raise Refused("bad_connector", f"no connector named {safety.one_line(name)}")

    def write():
        fresh = load(path)
        fresh["connectors"].pop(name, None)
        save(fresh, path)
    _with_lock(run_folder, write)
    if entry.get("key_name") and not any(e.get("key_name") == entry["key_name"] for e in load(path)["connectors"].values()):
        remove_key(env_path, entry["key_name"], run_folder=run_folder)
    check_file = _check_path(run_folder, name)
    if check_file is not None:
        check_file.unlink(missing_ok=True)


def command(words, *, key_name=None, allow=(), off=(), pin=(), source="cli", json_mode=False, stdin=None, out=print,
            env_path, run_folder, now=None, session=mcp_client.Session, path=None):
    """`sr connectors …`: exit 0, or 2 refused with nothing written. Every answer attaches `connectors`, the list."""
    verb, rest = (words[0], list(words[1:])) if words else (None, [])

    def finish(code=0):
        try:
            receipt.attach(out, always=True, connectors=listing(env_path=env_path, run_folder=run_folder, now=now,
                                                                session=session, path=path, recheck=False))
        except Refused:
            pass
        return code
    try:
        if verb is None:
            found = listing(env_path=env_path, run_folder=run_folder, now=now, session=session, path=path)
            receipt.attach(out, always=True, connectors=found)
            if not found:
                out("No connectors. sr connectors add <name> <url> [--key-name <NAME>] adds one, the key on stdin.")
            for v in found:
                out(_line_of(v))
            return 0
        if verb == "add":
            if len(rest) != 2:
                raise Refused("usage", "sr connectors add <name> <url> [--key-name <NAME>] (the key on stdin)")
            value, problem = _read_key(stdin, json_mode)
            if problem:
                raise Refused("bad_key", problem)
            record = add(rest[0], rest[1], key_name, value, env_path=env_path, run_folder=run_folder, now=now,
                         session=session, path=path)
            value = None  # nothing below holds it
            out(f"Added {rest[0]}: the server answered; {len(record['tools'])} tool(s), every one off until you allow it.")
            for v in listing(env_path=env_path, run_folder=run_folder, now=now, session=session, path=path,
                             recheck=False):
                if v["name"] == rest[0]:
                    out(_line_of(v))
            return finish()
        if verb == "tools":
            if len(rest) != 1 or not (allow or off):
                raise Refused("usage", "sr connectors tools <name> --allow <tool>=read|write | --off <tool>")
            set_tools(rest[0], allow, off, env_path=env_path, run_folder=run_folder, session=session, path=path)
            out(f"{rest[0]}: " + "; ".join([f"{a.replace('=', ' allowed as ')}" for a in allow or ()] +
                                          [f"{t} off" for t in off or ()]) + ".")
            return finish()
        if verb == "auto":
            if source == "ui":
                raise Refused("flag_refused", "auto is set in Terminal only: the page never sets it")
            if len(rest) != 2:
                raise Refused("usage", "sr connectors auto <name> <tool> --pin <arg>=<value>…")
            pins = set_auto(rest[0], rest[1], pin, run_folder=run_folder, path=path)
            out(f"{rest[0]}: {rest[1]} runs as auto, with " + ", ".join(f"{k}={json.dumps(v)}" for k, v in pins.items())
                + " pinned.")
            return finish()
        if verb == "remove":
            if len(rest) != 1:
                raise Refused("usage", "sr connectors remove <name>")
            remove(rest[0], env_path=env_path, run_folder=run_folder, path=path)
            out(f"Removed {rest[0]}.")
            return finish()
        raise Refused("usage", USAGE)
    except Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e.why)}. Nothing was written.")
        return finish(2) if e.code != "setup" else 2
