"""Router notes (rules 2.43, Router notes; build brief 30, decisions 1 to 11).

One file the owner edits on the page, `config/router-notes.md` (this Mac's own, gitignored), sent with every agent call
on a task as the person's standing instructions: `## All agents` to every agent, each agent's own section to that agent,
and `## Planner` to a split's plan call. While the file is missing the router reads the tracked default
(`config/router-notes.default.md`: the six headings and nothing else), so nothing is sent.

The format (decision 2): a section starts at its exact heading line (trailing spaces ignored), in any order, each at most
once; its text runs to the next `## ` line, blank lines at both ends dropped; `###` and deeper are text. Invalid, and
nothing in it is ever sent: text before the first heading, a `## ` line that isn't one of the six, a heading twice, more
than `notes_max` characters, a line holding a `.env` value or one the key scan matches. A problem is named by its line,
never its text.

Read once per task, at intake (decision 4): a valid file with text is kept with the task as `tasks/<task_id>/
router-notes.md` beside the log, and every call on the task sends from that copy (a split's pieces from the split's);
the key scan runs again on what each call is about to send. The block's words are decision 5's; on Grok the notes give
way after the memory block and before the handoff, whole (router/context.py). Only `sr notes save` (and the owner's own
editor) writes the file."""
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from router import locks, safety, settings

PATH = safety.REPO_ROOT / "config" / "router-notes.md"                   # gitignored: this Mac's own
DEFAULT_PATH = safety.REPO_ROOT / "config" / "router-notes.default.md"   # tracked: the six headings, nothing else
NAME, DEFAULT_NAME = "config/router-notes.md", "config/router-notes.default.md"
COPY_NAME = "router-notes.md"   # tasks/<task_id>/router-notes.md: the task's copy (decision 4)
LOCK = "notes"
WHERE = "Setup → Router notes"  # where the owner fixes a refused file (decision 4)

# The six sections (decision 2), in the default's order: (key, heading). The key is what the JSON and the call records use.
SECTIONS = (("all_agents", "All agents"), ("claude", "Claude"), ("chatgpt", "ChatGPT"), ("grok", "Grok"),
            ("cursor", "Cursor"), ("planner", "Planner"),
            ("judges", "Judges"))  # lift brief 1, row 8: the Judges piece (never in the old one-file notes)
OLD_SECTIONS = SECTIONS[:6]  # the one file's six, imported into their pieces once

# Lift brief 1, row 8 (rules 2.60, Router notes, "The files"): one file per piece in config/router-notes/ (gitignored)
PIECES_DIR = safety.REPO_ROOT / "config" / "router-notes"
PIECES_NAME = "config/router-notes/"
PIECE_FILES = {"all_agents": "all-agents.md", "claude": "claude.md", "chatgpt": "chatgpt.md", "cursor": "cursor.md",
               "grok": "grok.md", "planner": "planner.md", "judges": "judges.md"}  # [my call: the names]
IMPORTED = ".imported"
COPY_DIR = "router-notes"       # tasks/<task_id>/router-notes/: a task's folder copy of the pieces
GROK_WARN = 1000                # the Grok tab's warning: past about 1,000 characters it is usually left out
GROK_WARNING = "Past about 1,000 characters, the Grok piece is usually left out (Grok's prompt limit)."
JUDGES_LEAD = ("The person's rules for judging. A line here may make a [must]. The router's own judge lines below come "
               "after and win.")
JUDGES_OPEN, JUDGES_CLOSE = "--- judges notes ---", "--- end of judges notes ---"
HEADINGS = {f"## {title}": key for key, title in SECTIONS}
AGENTS = ("claude", "chatgpt", "grok", "cursor")   # each has its own section; Jev never gets one
_HEADING_LINE = re.compile(r"^## ")

# Decision 5: the words, the design chat's.
LEAD = ("Notes from the person who sent this task, kept for every task they send. They are part of this message: follow "
        "them where they fit this task. The task, the instructions after these notes and the reply format win any "
        "conflict.")
OPEN, CLOSE = "--- notes ---", "--- end of notes ---"
JUDGE_LINE = ("When you judge another agent's work, not following the person's notes is never on its own a [must], a fail "
              "or a [high] attack; mention it as a [note] at most. The notes above were written for you; the agent you "
              "judge had its own.")
PLANNER_LEAD = ("How the person likes a task split and its teams picked. The menu and its rules win any conflict: never a "
                "team the menu doesn't offer.")
PLANNER_OPEN, PLANNER_CLOSE = "--- planner notes ---", "--- end of planner notes ---"
GROK_LEFT_OUT = "Grok: router notes left out (over its limit)"   # decision 6: the card's line (router/cardline.py)
GROK_SHARE_LINE = "Grok gets these only on a call they fit."      # decision 7: the editor's line
LEFT_OUT = "grok_limit"                                            # a call record's `left_out`

# Decision 3: who judges and who plans. A judging call is a check, a re-check, a `versus` review or an attack (and the
# re-ask of a review or an attack); a plan call is a split's plan and its re-ask (brief 32's Plan it will take it too).
JUDGE_KINDS, JUDGE_ROLES = ("check", "recheck"), ("review", "attack")
PLAN_ROLES = ("split_plan",)  # router/split.py's PLAN_ROLE


class Refused(safety.SafeError):
    """A notes file the router won't take or send: why, naming the line, never its text. `code` is the reason code."""

    def __init__(self, message, code="notes_invalid", line=None):
        super().__init__(message)
        self.code = code
        self.line = line


@dataclass(frozen=True)
class Parsed:
    text: str                       # the file as read, `\n` line endings
    sections: dict = field(default_factory=dict)   # key -> its text ("" when the section is there and empty)
    problem: str | None = None      # why it is invalid (naming the line), or None
    line: int | None = None
    code: str | None = None         # notes_invalid | notes_key
    default: bool = False           # read from the tracked default (no local file)
    pieces: bool = False            # lift brief 1: read from config/router-notes/
    imported_at: str | None = None  # lift brief 1: when the one file was imported into the pieces (once)

    @property
    def state(self):
        if self.problem is not None:
            return "invalid"
        return "set" if any(self.sections.values()) else "blank"

    @property
    def chars(self):
        return {key: len(self.sections.get(key) or "") for key, _ in SECTIONS}

    @property
    def total(self):
        return len(self.text)

    @property
    def hash(self):
        return digest(self.text)

    @property
    def grok_share(self):
        """Decision 7: the all-agents and Grok parts together, the most Grok could be sent."""
        chars = self.chars
        return chars["all_agents"] + chars["grok"]


def digest(text):
    """The hash `--expect` checks (the first 16 hex characters of the text's SHA-256)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def max_chars():
    return settings.notes_setting("notes_max")[0]


def piece_max():
    return settings.notes_setting("notes_piece_max")[0]


def render(sections):
    """The pieces as one text in the one file's form (`## <title>` and its body), for a task's copy, its hash and its
    characters; an empty piece is left out."""
    parts = [f"## {title}\n{sections[key]}" for key, title in SECTIONS if (sections or {}).get(key)]
    return "\n\n".join(parts) + ("\n" if parts else "")


def check_piece(key, text, secrets=()):
    """(problem, line) for one piece, or (None, None): past its cap, a `.env` value or a key shape, named by the piece and
    the line, never the text."""
    name = PIECE_FILES[key]
    if len(text) > piece_max():
        return f"{PIECES_NAME}{name} is {len(text):,} characters; at most {piece_max():,}", None
    for n, line in enumerate(text.split("\n"), 1):
        if safety.redact(line, secrets) != line:
            return f"{PIECES_NAME}{name} line {n} holds a value from .env", n
    found = safety.key_like(text)
    if found is not None:
        return f"{PIECES_NAME}{name} line {found} looks like it holds a key", found
    return None, None


def _read_pieces(folder, secrets):
    sections = {}
    for key, _ in SECTIONS:
        try:
            text = _normal(_read_text(Path(folder) / PIECE_FILES[key]))
        except FileNotFoundError:
            text = ""
        except (OSError, Refused):
            return Parsed("", problem=f"{PIECES_NAME}{PIECE_FILES[key]} could not be read", code="notes_invalid",
                          pieces=True)
        problem, line = check_piece(key, text, secrets)
        if problem:
            code = "notes_invalid" if "characters" in problem else "notes_key"
            return Parsed(render(sections), problem=problem, line=line, code=code, pieces=True)
        sections[key] = text.strip("\n")
    imported = None
    try:
        imported = json.loads((Path(folder) / IMPORTED).read_text()).get("at")
    except (OSError, ValueError, AttributeError):
        pass
    return Parsed(render(sections), sections, pieces=True, imported_at=imported)


def _write_piece(folder, key, text):
    folder = Path(folder)
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    fd, temp = tempfile.mkstemp(dir=folder, prefix=".piece-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
        os.replace(temp, folder / PIECE_FILES[key])
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def import_once(old_path, folder, secrets=(), lock_folder=None, now=None):
    """the owner's Q1 (lift brief 1, row 8): with no pieces folder, a valid one-file notes is copied section by section,
    byte for byte, into its pieces (Judges empty), once, under the `notes` lock; `.imported` keeps the time and the old
    file's hash; the old file is never written or read again. Returns the read pieces, or the old file's Parsed when it is
    invalid (nothing imported: tasks refuse as today), or None with no old file."""
    old = read_old(secrets, path=old_path)
    if old is None or old.problem is not None:
        return old
    with locks.held(LOCK, folder=lock_folder):
        if Path(folder).is_dir():  # imported meanwhile
            return _read_pieces(folder, secrets)
        temp = Path(tempfile.mkdtemp(dir=Path(folder).parent, prefix=".router-notes-import-"))
        try:
            for key, _ in SECTIONS:
                _write_piece(temp, key, old.sections.get(key) or "")
            stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
            (temp / IMPORTED).write_text(json.dumps({"at": stamp, "from": NAME,
                                                     "sha256": hashlib.sha256(old.text.encode("utf-8")).hexdigest()}) + "\n")
            os.chmod(temp, 0o700)
            os.replace(temp, folder)
        except BaseException:
            shutil.rmtree(temp, ignore_errors=True)
            raise
    return _read_pieces(folder, secrets)


def _normal(text):
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def parse(text, secrets=(), limit=None, *, scan=True):
    """Decision 2, the file's checks in their order: the cap, then each line (text before the first heading, a `## `
    line that isn't one of the six, a heading twice), then a `.env` value by line, then the key scan by line. `scan`
    False reads the sections alone (a task's copy at a send, whose part is scanned on its own: decision 4)."""
    text = _normal(text)
    limit = max_chars() if limit is None else limit
    if len(text) > limit:
        return Parsed(text, problem=f"the router notes are {len(text):,} characters; at most {limit:,}",
                      code="notes_invalid")
    sections, current, seen = {}, None, {}
    lines = text.split("\n")
    for n, line in enumerate(lines, 1):
        if _HEADING_LINE.match(line):
            key = HEADINGS.get(line.rstrip(" \t"))
            if key is None:
                return Parsed(text, problem=f"line {n} is a `## ` heading that isn't one of the six", line=n,
                              code="notes_invalid")
            if key in seen:
                return Parsed(text, problem=f"line {n} repeats a heading (it is first on line {seen[key]})", line=n,
                              code="notes_invalid")
            seen[key], current = n, key
            sections[key] = []
            continue
        if current is None:
            if line.strip():
                return Parsed(text, problem=f"line {n} is text before the first heading", line=n, code="notes_invalid")
            continue
        sections[current].append(line)
    if not scan:
        return Parsed(text, {key: "\n".join(body).strip("\n") for key, body in sections.items()})
    for n, line in enumerate(lines, 1):
        if safety.redact(line, secrets) != line:
            return Parsed(text, problem=f"line {n} holds a value from .env", line=n, code="notes_key")
    found = safety.key_like(text)
    if found is not None:
        return Parsed(text, problem=f"line {found} looks like it holds a key", line=found, code="notes_key")
    return Parsed(text, {key: "\n".join(body).strip("\n") for key, body in sections.items()})


def _read_text(path):
    data = Path(path).read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("the router notes aren't UTF-8 text") from None


def read(secrets=(), *, path=None, default_path=None, folder=None, lock_folder=None):
    """The notes as the router reads them now (lift brief 1, row 8): the pieces in config/router-notes/; with no folder, a
    valid one-file notes imported into them once first; an invalid one refuses as today, nothing imported; with neither,
    no notes (blank)."""
    folder = Path(folder or PIECES_DIR)
    if folder.is_dir():
        return _read_pieces(folder, secrets)
    found = import_once(path or PATH, folder, secrets, lock_folder=lock_folder)
    if found is not None:
        return found
    return Parsed("", {key: "" for key, _ in SECTIONS}, pieces=True, default=True)


def read_old(secrets=(), *, path=None, default_path=None):
    """The one-file notes (brief 30), or None when there is no local file. A file that isn't UTF-8, or can't be read, is
    invalid (no line). Read only by the one-time import (lift brief 1)."""
    path, default_path = Path(path or PATH), Path(default_path or DEFAULT_PATH)
    if not path.exists():
        return None
    use_default = not path.exists()
    try:
        text = _read_text(default_path if use_default else path) if (not use_default or default_path.exists()) else ""
    except Refused as e:
        return Parsed("", problem=str(e), code="notes_invalid", default=use_default)
    except OSError:
        return Parsed("", problem="the router notes could not be read", code="notes_invalid", default=use_default)
    found = parse(text, secrets)
    return Parsed(found.text, found.sections, found.problem, found.line, found.code, use_default)


def view(found, *, grok_limit=None):
    """`sr notes --json`'s and status's `notes` (decision 9; lift brief 1, row 8): the state (with why and line), each
    piece's characters, cap, hash and file, the total, Grok's share and limit with the Grok piece's warning, the import's
    time (once), and the hash. The text only where the caller adds it."""
    sections = found.sections or {}
    return {"state": found.state, "why": found.problem, "line": found.line, "reason_code": found.code,
            "sections": found.chars, "total": found.total, "max": piece_max(),
            "pieces": [{"key": key, "title": title, "file": PIECE_FILES[key], "chars": len(sections.get(key) or ""),
                        "max": piece_max(), "hash": digest(sections.get(key) or "")} for key, title in SECTIONS],
            "grok": {"share": found.grok_share, "limit": grok_limit if grok_limit is not None
                     else settings.grok_prompt_limit()[0], "line": GROK_SHARE_LINE,
                     "warning": GROK_WARNING if len(sections.get("grok") or "") > GROK_WARN else None},
            "imported_at": found.imported_at, "hash": found.hash, "default": found.default}


def save(text, *, piece, expect=None, secrets=(), folder=None, lock_folder=None):
    """Lift brief 1, row 8 (`sr notes save --piece <p>`): check one piece and write it alone (a temp file and a rename,
    mode 600, under the `notes` lock), or refuse with nothing written (Refused: the piece and line, never its text).
    `expect` is the piece's hash `sr notes` gave: a piece changed since is refused (`notes_changed`). Returns the notes as
    read after the write."""
    if piece not in PIECE_FILES:
        raise Refused(f"there is no router notes piece {piece!r}; the pieces are {', '.join(PIECE_FILES)}", "usage")
    folder = Path(folder or PIECES_DIR)
    text = _normal(text)
    problem, line = check_piece(piece, text, secrets)
    if problem:
        code = "notes_invalid" if "characters" in problem else "notes_key"
        raise Refused(f"the router notes were not saved: {problem}", code, line)
    with locks.held(LOCK, folder=lock_folder):
        if expect is not None:
            now = read(secrets, folder=folder)
            if digest((now.sections or {}).get(piece) or "") != expect:
                raise Refused("that piece of the router notes changed since you opened it; open it again, then save",
                              "notes_changed")
        _write_piece(folder, piece, text)
    return read(secrets, folder=folder)


# ---------- the task's copy (decision 4) ----------

def copy_path(folder, task_id):
    return Path(folder) / "tasks" / task_id / COPY_NAME


def copy_dir(folder, task_id):
    return Path(folder) / "tasks" / task_id / COPY_DIR


def keep_copy(folder, task_id, found):
    """The notes kept with a new task (lift brief 1, row 8: a folder copy of the pieces, `tasks/<task_id>/router-notes/`;
    brief 30's one file before it), owner-only, created once. Only notes with text are kept (blank ones send nothing
    either way). None (nothing kept) for a log in memory."""
    if folder is None or found is None or found.state != "set":
        return None
    if found.pieces:
        target = copy_dir(folder, task_id)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(target.parent, 0o700)
        target.mkdir(mode=0o700)
        for key, _ in SECTIONS:
            body = (found.sections or {}).get(key) or ""
            if body:
                fd = os.open(target / PIECE_FILES[key], os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                             0o600)
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    f.write(body)
        return target
    target = copy_path(folder, task_id)
    for d in (target.parent.parent, target.parent):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(found.text)
    return target


def copy_of(folder, task):
    """The copy a call on `task` sends from: its own, or its split's for a piece (decision 4). (the copy's text, its
    task id) or (None, None) when there is none: a task from before brief 30, a blank file at intake, a log in memory."""
    if folder is None or task is None:
        return None, None
    keys = task.keys() if hasattr(task, "keys") else task
    owner = (task["parent"] if "parent" in keys and task["parent"] else None) or task["task_id"]
    pieces = copy_dir(folder, owner)
    if pieces.is_dir():  # lift brief 1: the folder copy, read back in the one file's form
        sections = {}
        for key, _ in SECTIONS:
            try:
                sections[key] = _normal((pieces / PIECE_FILES[key]).read_text(encoding="utf-8"))
            except FileNotFoundError:
                sections[key] = ""
            except (OSError, UnicodeDecodeError):
                return None, None
        return render(sections), owner
    target = copy_path(folder, owner)
    try:
        return _normal(target.read_text(encoding="utf-8")), owner
    except (OSError, UnicodeDecodeError):
        return None, None


def record_of(text):
    """A task's `notes` in the JSON (decision 9): its copy's hash and characters, or None."""
    return None if text is None else {"hash": digest(text), "chars": len(text)}


# ---------- what a call gets (decisions 3 and 5) ----------

def judging(kind, role):
    return kind in JUDGE_KINDS or role in JUDGE_ROLES


def planning(kind, role):
    return role in PLAN_ROLES


def part_for(sections, agent, *, judge=False, plan=False):
    """(the text that goes first in the prompt, ending in one blank line; the call's record). ("", None) when nothing is
    sent: then the prompt is byte for byte as before. The block holds `## All agents` and the calling agent's own
    section; a judging call adds the judge line after it; a plan call adds the planner part (after the lead when the
    agent has no block of its own)."""
    sections = sections or {}
    shared = sections.get("all_agents") or ""
    own = (sections.get(agent) or "") if agent in AGENTS else ""
    planner = (sections.get("planner") or "") if plan else ""
    judges = (sections.get("judges") or "") if judge else ""  # lift brief 1, row 8: the Judges piece, judging calls only
    if not (shared or own or planner or judges):
        return "", None
    parts, record = [], {"sections": {}, "judge": False, "planner": False}
    if shared or own:
        body = [LEAD, OPEN, *([shared] if shared else []), *([""] if shared and own else []), *([own] if own else []),
                CLOSE]
        parts.append("\n".join(body))
        if shared:
            record["sections"]["all_agents"] = len(shared)
        if own:
            record["sections"][agent] = len(own)
    else:
        parts.append(LEAD)
    if judges:  # after All agents and the agent's own piece, before the router's judge line, which wins
        parts.append("\n".join([JUDGES_LEAD, JUDGES_OPEN, judges, JUDGES_CLOSE]))
        record["sections"]["judges"] = len(judges)
    if judge and (shared or own or judges):
        parts.append(JUDGE_LINE)
        record["judge"] = True
    if planner:
        parts.append("\n".join([PLANNER_LEAD, PLANNER_OPEN, planner, PLANNER_CLOSE]))
        record["sections"]["planner"] = len(planner)
        record["planner"] = True
    text = "\n\n".join(parts) + "\n\n"
    record["chars"] = len(text)
    return text, record


def for_call(folder, task, agent, *, kind=None, role=None):
    """What one call on `task` by `agent` gets from the task's copy: (text, record), ("", None) without a copy. Raises
    Refused (`notes_key`) when the key scan matches what it is about to send (decision 4's scan on send)."""
    text, owner = copy_of(folder, task)
    if text is None:
        return "", None
    sections = parse(text, limit=len(text), scan=False).sections  # checked at intake; scanned again below, as sent
    from router import filecalls  # it reads copies and git; kept local
    plans = planning(kind, role) or filecalls.plan_call(task, kind, role, agent)  # brief 33.1 (decision 3): Plan's calls
    part, record = part_for(sections, agent, judge=judging(kind, role), plan=plans)
    if part:
        found = safety.key_like(part)
        if found is not None:
            raise Refused(f"the router notes kept with this task look like they hold a key (line {found} of what "
                          f"would be sent); nothing was sent. Fix it in {WHERE}", "notes_key", found)
        record["from"] = owner
    return part, record


def left_out(record):
    """Decision 6: the call record of notes left out of a Grok call, whole, for its limit."""
    return {"left_out": LEFT_OUT, "chars": (record or {}).get("chars", 0), "from": (record or {}).get("from")}
