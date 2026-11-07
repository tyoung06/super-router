"""Playbooks (rules 2.60, Playbooks; lift brief 1, row 10): the owner's own skills, added one by name. Named "playbooks"
because the router's "skill" already means Jev's twelve task types.

- **Add** (`sr playbooks add <name>`): `~/.claude/skills/<name>/SKILL.md`'s text alone, never a link, snapshotted into
  `config/playbooks/<name>.md` (gitignored, mode 600) with its record (`added_at`, hash, characters, the folder's other
  files left out by name); a re-add updates it.
- **Never money**: Add refuses every `gmgn-*`; a name or text holding, as whole words in any case, buy, buying, sell,
  selling, swap, swapping, wallet, wallets or "private key" [my call: the word list]; any word in `never_skill` (local
  settings; a bad value refuses every Add); past `playbook_max` (30,000); a key shape or a `.env` value.
- **Its command**, `/<name>` by default, never clashing with the page's own words (`PAGE_SLASHES` in static/app.js), a
  team's name, `/model` or another playbook's.
- **A project's defaults** in `config/playbooks/projects.json` [my call]; they ride every task of the project.
- **Per task**: `--playbook <name>` (repeatable) on route, relay, split and plan, joined with the project's defaults
  (once each), `none` dropping the defaults, at most 3 (`usage`), all together at most `playbook_call_max` (60,000);
  checked at intake before Jev and copied into `tasks/<id>/playbooks/`, so an edit mid-task never changes a running task.
- **Who gets what**: every doer and planner call `PLAYBOOK: <name>` and its text right after the task (every doer counts
  as a builder here, on a project or off it [my call]); a judge the same with the note line; a vote none; never Grok or
  Jev; never memory or `--from` (both read only the result)."""
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from router import safety, settings

SKILLS_DIR = Path.home() / ".claude" / "skills"
DIR = safety.REPO_ROOT / "config" / "playbooks"
INDEX = "index.json"
PROJECTS = "projects.json"
COPY_DIR = "playbooks"
REFUSED = "playbook_refused"
DEFAULT_MAX, DEFAULT_CALL_MAX, MOST = 30_000, 60_000, 3
NAME = re.compile(r"[a-z0-9-]+")
COMMAND = re.compile(r"/[a-z0-9-]+")
MONEY_WORDS = ("buy", "buying", "sell", "selling", "swap", "swapping", "wallet", "wallets")
MONEY_PHRASES = ("private key",)
JUDGE_LINE = "The person asked the builder to follow this playbook; a breach is a [note], never a [must]."
EXTRA_SLASHES = ("model",)
APP_JS = safety.REPO_ROOT / "static" / "app.js"


class Refused(safety.SafeError):
    def __init__(self, message, code=REFUSED):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Playbook:
    name: str
    text: str


def digest(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _setting(name, default):
    value = settings.read().get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else default


def max_chars():
    return _setting("playbook_max", DEFAULT_MAX)


def call_max():
    return _setting("playbook_call_max", DEFAULT_CALL_MAX)


def _read_json(path, empty):
    try:
        found = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return empty
    return found if isinstance(found, type(empty)) else empty


def _write_json(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".playbooks-")
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def index():
    return _read_json(Path(DIR) / INDEX, {})


def listing():
    """Each playbook: name, command, characters, hash, when added, and the files left out."""
    return [{"name": name, **record} for name, record in sorted(index().items())]


def _never_words():
    value = settings.read().get("never_skill")
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(w, str) and w.strip() for w in value):
        raise Refused("never_skill in config/settings.local.json isn't a list of words, so no playbook is added until "
                      "it is fixed")
    return [w.strip().lower() for w in value]


ANYWHERE_WORDS = ("wallet", "wallets")  # lift brief 1, L4 (the owner's option A): these and MONEY_PHRASES in the whole text


def _money(text, words=MONEY_WORDS):
    lowered = (text or "").lower()
    for word in words:
        if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", lowered):
            return True
    return any(phrase in lowered for phrase in MONEY_PHRASES)


def description(text):
    """A SKILL.md's own description: the front matter's `description:` value, with its continuation lines, up to the
    next top-level key. The whole text when there is no front matter or no description (never looser than before)."""
    lines = (text or "").split("\n")
    if not lines or lines[0].strip() != "---":
        return text
    found, inside = [], False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if re.match(r"[A-Za-z_][\w-]*:", line):
            inside = line.lower().startswith("description:")
            if inside:
                found.append(line.split(":", 1)[1])
        elif inside:
            found.append(line)
    return "\n".join(found) if found else text


def _money_skill(name, text):
    """Lift brief 1, L4 (the owner's option A, 6 Nov): every gmgn-*; buy, sell, swap or wallet in the name or the skill's
    description; wallet or "private key" anywhere. The brief's first rule read the money words in the whole text and
    refused break-ui ("swap the fixture") and six more of the owner's skills."""
    return (name.startswith("gmgn-") or _money(name) or _money(description(text))
            or _money(text, ANYWHERE_WORDS))


def _check(name, text, secrets):
    if not NAME.fullmatch(name or ""):
        raise Refused("a name is lower-case letters, digits and dashes")
    if _money_skill(name, text):
        raise Refused(f"{name} is a money skill (it trades, buys, sells or holds keys); a playbook never is")
    for word in _never_words():
        if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", f"{name}\n{text}".lower()):
            raise Refused(f"{name} holds a word from never_skill")
    if len(text) > max_chars():
        raise Refused(f"{name}'s SKILL.md is {len(text):,} characters; at most {max_chars():,}")
    for n, line in enumerate(text.split("\n"), 1):
        if safety.redact(line, secrets) != line:
            raise Refused(f"{name}'s SKILL.md line {n} holds a value from .env")
    found = safety.key_like(text)
    if found is not None:
        raise Refused(f"{name}'s SKILL.md line {found} looks like it holds a key")


def add(name, *, secrets=(), now=None):
    """Snapshot one skill's SKILL.md (never a link). Returns its record. Refused with nothing written."""
    if not NAME.fullmatch(name or ""):
        raise Refused("a name is lower-case letters, digits and dashes")
    if name.startswith("gmgn-") or _money(name):
        raise Refused(f"{name} is a money skill (it trades, buys, sells or holds keys); a playbook never is")
    folder = Path(SKILLS_DIR) / name
    source = folder / "SKILL.md"
    if folder.is_symlink() or source.is_symlink():
        raise Refused(f"{name}'s SKILL.md is a link; a playbook is read from the file alone")
    if not source.is_file():
        raise Refused(f"there is no skill {name} (no ~/.claude/skills/{name}/SKILL.md)")
    text = source.read_text(encoding="utf-8", errors="replace")
    _check(name, text, secrets)
    left_out = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                      if p != source and (p.is_file() or p.is_symlink()))
    found = index()
    command = (found.get(name) or {}).get("command") or f"/{name}"
    record = {"command": command, "chars": len(text), "sha256": digest(text), "left_out": left_out,
              "added_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")}
    target = Path(DIR)
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target, prefix=".snapshot-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
        os.replace(temp, target / f"{name}.md")
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    found[name] = record
    _write_json(target / INDEX, found)
    return record


def remove(name):
    found = index()
    if name not in found:
        raise Refused(f"there is no playbook named {name}")
    del found[name]
    (Path(DIR) / f"{name}.md").unlink(missing_ok=True)
    _write_json(Path(DIR) / INDEX, found)


def page_slashes():
    """The page's own slash words, read from static/app.js's PAGE_SLASHES (one list, never a copy)."""
    try:
        source = APP_JS.read_text()
    except OSError:
        return list(EXTRA_SLASHES)
    m = re.search(r"PAGE_SLASHES\s*=\s*\[([^\]]*)\]", source)
    return sorted(set(re.findall(r'"([a-z0-9-]+)"', m.group(1)) if m else []) | set(EXTRA_SLASHES))


def _team_names():
    try:
        doc = json.loads((safety.REPO_ROOT / "config" / "presets.json").read_text())
    except (OSError, ValueError):
        return []
    found = doc.get("presets")
    return list(found.keys()) if isinstance(found, dict) else [p.get("name") for p in found or [] if isinstance(p, dict)]


def set_command(name, command):
    found = index()
    if name not in found:
        raise Refused(f"there is no playbook named {name}")
    if not isinstance(command, str) or not command.startswith("/"):
        raise Refused("a command starts with /")
    if not COMMAND.fullmatch(command):
        raise Refused("a command is / then lower-case letters, digits and dashes")
    word = command[1:]
    if word in page_slashes():
        raise Refused(f"{command} is the page's own command")
    if word in _team_names():
        raise Refused(f"{command} is a team's name")
    for other, record in found.items():
        if other != name and record.get("command") == command:
            raise Refused(f"{command} is {other}'s command")
    found[name]["command"] = command
    _write_json(Path(DIR) / INDEX, found)


def projects():
    return _read_json(Path(DIR) / PROJECTS, {})


def set_project(project, names):
    found = index()
    for n in names:
        if n not in found:
            raise Refused(f"there is no playbook named {n}")
    if len(names) > MOST:
        raise Refused(f"a project's defaults are at most {MOST}", "usage")
    doc = projects()
    if names:
        doc[project] = list(dict.fromkeys(names))
    else:
        doc.pop(project, None)
    _write_json(Path(DIR) / PROJECTS, doc)


def for_task(flags, *, project=None):
    """The task's playbooks ([Playbook]): its `--playbook` names joined with the project's defaults (`none` drops them),
    once each, at most 3, all together at most `playbook_call_max`. Refused (nothing written) otherwise."""
    flags = list(flags or [])
    drop = "none" in flags
    names = [] if drop or project is None else list(projects().get(project) or [])
    for n in flags:
        if n != "none" and n not in names:
            names.append(n)
    if len(names) > MOST:
        raise Refused(f"a task takes at most {MOST} playbooks ({len(names)} with the project's defaults)", "usage")
    found = index()
    loaded = []
    for n in names:
        if n not in found:
            raise Refused(f"there is no playbook named {n} (sr playbooks lists them)")
        try:
            loaded.append(Playbook(n, (Path(DIR) / f"{n}.md").read_text(encoding="utf-8")))
        except OSError:
            raise Refused(f"playbook {n}'s snapshot can't be read; add it again") from None
    total = sum(len(p.text) for p in loaded)
    if total > call_max():
        raise Refused(f"the task's playbooks are {total:,} characters together; at most {call_max():,}")
    return loaded


def copy_dir(log_folder, task_id):
    return Path(log_folder) / "tasks" / task_id / COPY_DIR


def keep_copy(log_folder, task_id, found):
    """The playbooks kept with the new task; returns the task's record ([{name, command, chars, sha256}]), None for
    none (the command since lift brief 2, row 1)."""
    if not found:
        return None
    if log_folder is not None:
        target = copy_dir(log_folder, task_id)
        for d in (target.parent.parent, target.parent, target):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(d, 0o700)
        for p in found:
            fd = os.open(target / f"{p.name}.md", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(p.text)
    commands = index()
    return [{"name": p.name, "command": (commands.get(p.name) or {}).get("command") or f"/{p.name}",
             "chars": len(p.text), "sha256": digest(p.text)} for p in found]


def copy_of(log_folder, task, names=None):
    """The playbooks a call on `task` sends from: its own copy, or its split's or run's; [] for none."""
    if log_folder is None or task is None:
        return []
    keys = task.keys() if hasattr(task, "keys") else task
    owner = (task["parent"] if "parent" in keys and task["parent"] else None) or task["task_id"]
    for candidate in (task["task_id"], owner):
        folder = copy_dir(log_folder, candidate)
        if folder.is_dir():
            files = sorted(folder.glob("*.md")) if names is None else [folder / f"{n}.md" for n in names]
            return [Playbook(f.stem, f.read_text(encoding="utf-8")) for f in files if f.is_file()]
    return []


def block_for(found, *, agent, kind, role):
    """The playbook block a call gets right after the task: the doer's and the planner's whole, a judge's with the note
    line, nothing for a vote, Grok or Jev."""
    from router import notes  # notes reads settings and locks; kept local
    if not found or agent in ("grok", "jev") or role == "vote":
        return ""
    blocks = "\n\n".join(f"PLAYBOOK: {p.name}\n{p.text.rstrip(chr(10))}" for p in found)
    if notes.judging(kind, role) or role == "edit":
        return f"{blocks}\n{JUDGE_LINE}"
    return blocks
