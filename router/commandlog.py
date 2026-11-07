"""A builder call's commands and page reads, read from Claude's stream only, never from what Claude says (rules 2.60,
Commands and Web search; lift brief 1, rows 4 and 6). The commands file `tasks/<id>/<NN>-commands-claude.txt` (owner-only,
redacted) holds each Bash call's command, its description, its exit (from the result's `Exit code N`, or the error
mark) and its output; past 200 lines a command keeps its first 20 and last 180 and says how many were cut. The call row
keeps `{ran, failed, file}`. The checker never gets the file: the router's own test run is the evidence. Page reads are
each WebFetch's address and the size of what came back."""
import json
import os
import re

from router import safety

HEAD, TAIL, MOST = 20, 180, 200
_EXIT = re.compile(r"^Exit code (-?\d+)\b", re.MULTILINE)


def _results(events):
    found = {}
    for e in events:
        if e.get("type") != "user":
            continue
        for b in (e.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                content = b.get("content")
                if isinstance(content, list):
                    content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                found[b.get("tool_use_id")] = (bool(b.get("is_error")), content if isinstance(content, str) else "")
    return found


def _uses(events, name, nested=False):
    """The tool_use blocks named `name`, in order: the main thread's, and with `nested` a helper's too (lift brief 3,
    row 4: forwarded with its `parent_tool_use_id`), each marked by `_helper`."""
    for e in events:
        if e.get("type") != "assistant" or (e.get("parent_tool_use_id") and not nested):
            continue
        for b in (e.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == name:
                yield {**b, "_helper": bool(e.get("parent_tool_use_id"))}


def commands_of(events):
    """Each Bash call: {command, description, error, exit, output}. `exit` from the result's first `Exit code N`, else 0
    on a result with no error mark, else None; `error` is the error mark (None: no result came back)."""
    results = _results(events)
    found = []
    for use in _uses(events, "Bash", nested=True):  # lift brief 3, row 4: a sub-agent's commands are the call's too
        args = use.get("input") or {}
        error, output = results.get(use.get("id"), (None, ""))
        m = _EXIT.search(output or "")
        code = int(m.group(1)) if m else (0 if error is False else None)
        found.append({"command": str(args.get("command") or ""), "description": args.get("description"),
                      "error": error, "exit": code, "output": output or "",
                      "escape": args.get("dangerouslyDisableSandbox") is True,
                      **({"helper": True} if use["_helper"] else {})})
    return found


def codex_commands_of(events):
    """Lift brief 2, row 4: each command ChatGPT ran, from Codex's `--json` stream (Phase 0's P23): every completed
    `command_execution` item, its `command`, `exit_code` and `aggregated_output`; a non-zero exit is the error mark."""
    found = []
    for e in events:
        item = e.get("item") if isinstance(e.get("item"), dict) else None
        if e.get("type") != "item.completed" or not item or item.get("type") != "command_execution":
            continue
        code = item.get("exit_code")
        found.append({"command": str(item.get("command") or ""), "description": None,
                      "error": None if code is None else code != 0, "exit": code,
                      "output": str(item.get("aggregated_output") or ""), "escape": False})
    return found


def page_reads_of(events):
    """Each WebFetch: {url, chars, error} (rules 2.60, Web search: Details lists each page read)."""
    results = _results(events)
    found = []
    for use in _uses(events, "WebFetch"):
        error, output = results.get(use.get("id"), (None, ""))
        found.append({"url": str((use.get("input") or {}).get("url") or ""), "chars": len(output or ""),
                      "error": error})
    return found


def _failed(c):
    return c["error"] is True or (c["exit"] not in (0, None))


def _cut(output):
    lines = output.splitlines()
    if len(lines) <= MOST:
        return "\n".join(lines)
    cut = len(lines) - HEAD - TAIL
    return "\n".join(lines[:HEAD] + [f"… {cut} lines cut …"] + lines[-TAIL:])


def render(commands, secrets=()):
    """The commands file's text: one block per command, redacted."""
    blocks = []
    for c in commands:
        exit_words = "no result" if c["error"] is None else (
            f"exit {c['exit']}" + (" (failed)" if _failed(c) else "") if c["exit"] is not None else "failed")
        lines = [f"$ {c['command']}", exit_words]
        if c.get("helper"):
            lines.append("# by a sub-agent")
        if c.get("description"):
            lines.append(f"# {c['description']}")
        if c["output"]:
            lines.append(_cut(c["output"]))
        blocks.append("\n".join(lines))
    return safety.redact("\n\n".join(blocks) + ("\n" if blocks else ""), [s for s in secrets if s])


def record(commands, file):
    return {"ran": len(commands), "failed": sum(1 for c in commands if _failed(c)), "file": file}


def name_for(order, agent="claude"):
    return f"{order:02d}-commands-{agent}.txt"


def write(log_folder, task_id, order, text, agent="claude"):
    """The file beside the task's round files, owner-only. Returns its path relative to the log's folder."""
    from router import rounds  # rounds reads checking; kept local
    target = log_folder / rounds.FOLDER / task_id
    for d in (target.parent, target):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    name = name_for(order, agent)
    temp = target / (name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)
    os.replace(temp, target / name)
    return f"{rounds.FOLDER}/{task_id}/{name}"


def events_of(stdout):
    found = []
    for line in (stdout or "").splitlines():
        s = line.strip()
        if s.startswith("{"):
            try:
                found.append(json.loads(s))
            except ValueError:
                continue
    return found
