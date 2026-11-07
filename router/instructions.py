"""A project's own CLAUDE.md and AGENTS.md (rules 2.60, Project instructions; lift brief 1, row 9).

- **At intake** of a `--project` task, the top-level `CLAUDE.md` and `AGENTS.md` (exact names [my call]): in a git project
  read from the head commit, which the task's copy is made from a moment later [my call], so they match the copy; else
  from the folder. Never `~/.claude/CLAUDE.md` or a subfolder's file, and an `@path` line is text, never followed. A key
  shape or a `.env` value refuses the task (`instructions_refused`), naming the file and line, never quoting it.
- **Kept** in `tasks/<id>/instructions/`, so every call sends from that copy; `tasks.instructions` records each file's
  characters and hash.
- **What a call gets.** A call that can read its copy (Claude's file-mode calls of every role, `--no-files` too) gets one
  line per file pointing at it: Claude Code's `--safe-mode` keeps it from loading the file by itself. A call with no
  copy (ChatGPT, Cursor, Grok, a project task off file mode) gets each file inline as a labeled block, up to
  `instructions_max` (20,000 a file [my call]); past it the file is left out, with the card's line. The task and SPEC.md
  win, and the line says so. A judge gets the note line.
- **Only the owner writes them**: a build's change to either is put back before the check (as SPEC.md's), and Land
  refuses one still there. The router never makes one."""
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from router import gitops, safety, settings

NAMES = ("CLAUDE.md", "AGENTS.md")
REFUSED = "instructions_refused"
COPY_DIR = "instructions"
DEFAULT_MAX = 20_000
WIN_LINE = "The task and SPEC.md win over the project's own instructions."
JUDGE_LINE = "Not following the project's CLAUDE.md or AGENTS.md is a [note], never a [must]."
PUT_BACK_LINE = "CLAUDE.md or AGENTS.md was changed by the build; the router put it back (it is yours)."


class Refused(safety.SafeError):
    def __init__(self, message, code=REFUSED):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class File:
    name: str
    text: str


def digest(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def max_chars():
    value = settings.read().get("instructions_max")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else DEFAULT_MAX


def _check(name, text, secrets):
    for n, line in enumerate(text.split("\n"), 1):
        if safety.redact(line, secrets) != line:
            raise Refused(f"{name} line {n} holds a value from .env")
    found = safety.key_like(text)
    if found is not None:
        raise Refused(f"{name} line {found} looks like it holds a key")


def _from_head(folder, name):
    found = gitops.run(["-C", str(folder), "show", f"HEAD:{name}"], check=False)
    if found.returncode != 0:
        return None
    return found.stdout.decode("utf-8", "replace") if isinstance(found.stdout, bytes) else found.stdout


def read_for_task(folder, *, git_mode, secrets=()):
    """[File] for the project's top-level files, in NAMES' order; [] with neither. Refused for a key or a `.env` value."""
    found = []
    for name in NAMES:
        if git_mode:
            text = _from_head(folder, name)
        else:
            path = Path(folder) / name
            text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() and not path.is_symlink() else None
        if text is None:
            continue
        _check(name, text, secrets)
        found.append(File(name, text))
    return found


def copy_dir(log_folder, task_id):
    return Path(log_folder) / "tasks" / task_id / COPY_DIR


def keep_copy(log_folder, task_id, found):
    """The files kept with the new task (owner-only); returns the task's record ([{file, chars, sha256}]), None for none."""
    if not found:
        return None
    if log_folder is not None:
        target = copy_dir(log_folder, task_id)
        for d in (target.parent.parent, target.parent, target):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(d, 0o700)
        for f in found:
            fd = os.open(target / f.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as out:
                out.write(f.text)
    return [{"file": f.name, "chars": len(f.text), "sha256": digest(f.text)} for f in found]


def copy_of(log_folder, task):
    """The files a call on `task` sends from: its own copy, or its split's (a piece) or run's (a step); [] for none."""
    if log_folder is None or task is None:
        return []
    keys = task.keys() if hasattr(task, "keys") else task
    owner = (task["parent"] if "parent" in keys and task["parent"] else None) or task["task_id"]
    for candidate in (task["task_id"], owner):
        folder = copy_dir(log_folder, candidate)
        if folder.is_dir():
            return [File(name, (folder / name).read_text(encoding="utf-8")) for name in NAMES if (folder / name).is_file()]
    return []


def left_out_line(name, chars):
    return f"{name} left out: {chars:,} characters, past {max_chars():,}"


def block_for(found, *, in_copy, judge):
    """(the block a call gets, {file: pointer|inline|left_out}), or ("", None) with no file."""
    if not found:
        return "", None
    lines, sent = [], {}
    if in_copy:
        for f in found:
            lines.append(f"This project has {f.name} ({len(f.text):,} characters) in your folder. Read it before you start.")
            sent[f.name] = "pointer"
        text = "\n".join(lines) + "\n" + WIN_LINE
    else:
        parts = []
        for f in found:
            if len(f.text) > max_chars():
                parts.append(left_out_line(f.name, len(f.text)))
                sent[f.name] = "left_out"
                continue
            parts.append(f"===== {f.name} (the project's) =====\n{f.text.rstrip(chr(10))}\n===== end {f.name} =====")
            sent[f.name] = "inline"
        text = "\n\n".join(parts) + "\n\n" + WIN_LINE
    if judge:
        text = f"{text}\n{JUDGE_LINE}"
    return text, sent
