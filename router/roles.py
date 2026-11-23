"""Roles and abilities (rules 2.60; lift brief 1, row 3): the one place that says which abilities a call's role turns
on, which an agent has proved on its installed version, and so what each call may do and why not. Pure: it reads the
task's facts, probe_state.json's contents and the installed versions it is handed; it runs nothing.

- **The roles.** A builder (a routed doer's do and fix, `research-build`'s build, `redteam`'s build and revise, `collab`'s
  build (`execute`), a `versus` Claude candidate, a split's join, and their fix rounds); a planner (a split's plan, a plan
  task's calls, `collab`'s plan and amend, a tool plan); a judge (checks, re-checks, reviews, attacks, `collab`'s edit);
  an answer (votes, research, and every doer call off a project).
- **The abilities.** A builder: files read and write in its own copy, commands in its own sandbox, search, page reads.
  A planner and a judge: files read only, search. An answer: search. A judge never writes.
- **The proof.** An ability is on for an agent only when that agent's probe passed on its installed version (Claude's
  `claude_files`, `claude_search`, `claude_commands`, `claude_pages`; ChatGPT's `codex_build` for writes and commands
  and `codex_readonly` for a judge's reads, lift brief 2); Cursor's builder abilities and search wait for a later brief.
- **The task.** File mode on, or nothing touches files, commands or pages; `--no-files` makes every call read only; a
  file call without `--web` has no search (Web search).
Each ability left off carries its why, and `less_line` is the one line `sr show` and the card give a call that ran
with less than its role allows."""
from router import search

ROLES = ("builder", "planner", "judge", "answer")
ABILITIES = {"builder": ("files_write", "commands", "search", "pages", "subagents"),  # subagents: lift brief 3, asked
             # only when the task's snapshot turned them on (`_asks`), so a call with them off reads as before
             "planner": ("files_read", "search"),
             "judge": ("files_read", "search"),
             "answer": ("search",)}
WORDS = {"files_write": "file writes", "files_read": "file reads", "commands": "commands", "search": "search",
         "pages": "page reads", "subagents": "sub-agents"}

BUILD_ROLES = ("build", "revise", "execute", "integrate")      # filecalls.BUILD_ROLES and a split's join
JUDGE_ROLES = ("attack", "review", "edit")                     # filecalls.JUDGE_ROLES and collab's edit (its check stage)
PLAN_ROLES = ("split_plan", "plan", "amend")
ANSWER_ROLES = ("vote", "research")
PLAN_TASK_ROLES = ("plan", "revise")                           # a plan task's Claude calls: read only (brief 33.1)
PLANNER_KINDS = ("tools", "questions")                         # the connector plan call; a plan's questions round

# The per-agent proof (2.60): each ability's probe key in probe_state.json, by agent. None: built, but no probe of its own.
CLAUDE_KEYS = {"files_write": "claude_files", "files_read": "claude_files", "search": "claude_search",
               "commands": "claude_commands", "pages": "claude_pages", "subagents": "claude_subagents"}
CLAUDE_WORDS = {"claude_files": "file check", "claude_search": "search check", "claude_commands": "commands check",
                "claude_pages": "page-read check", "claude_subagents": "sub-agent check"}
# Lift brief 3 (the owner's answer 4): ChatGPT's helpers (Codex's multi_agent) wait for a later brief; Cursor works in text.
CHATGPT_SUBAGENTS_WHY = "ChatGPT's sub-agents wait for a later brief"
CURSOR_SUBAGENTS_WHY = "Cursor works in text"
# Lift brief 2, row 2: ChatGPT's proof. Writes and commands share one check (Codex writes and runs through one profile);
# a judge's file reads go through its read-only shell's check; search stays as 2.59 runs it (its own safety check);
# no page reads of its own (its builders keep the live search Codex gives: the owner's approval of the brief, edit G10).
CODEX_KEYS = {"files_write": "codex_build", "commands": "codex_build"}
CODEX_JUDGE_KEY = "codex_readonly"
CODEX_WORDS = {"codex_build": "build check", "codex_readonly": "read-only check"}
CHATGPT_PAGES_WHY = "ChatGPT's builders keep the live search Codex gives"
# Cursor's builder abilities and search wait (Phase 0: its sandbox probe failed on both versions it ran on).
CURSOR_WHY = "a later brief (Cursor's own safety check failed on 2026.10.22 and 2026.11.05)"
CURSOR_OFF = ("files_write", "commands", "pages", "search")
RESERVED = ("codex_image", "cursor_build", "cursor_x", "cursor_imagine")  # named, never built
# Task rules (never "less than the role allows": the task chose them)
TASK_WHYS = ("a file call without --web has no search", "--no-files: read only", "file mode off", "not a project task")


def role_of(kind, role=None, *, mode="route", project=False):
    """The role of one call: builder, planner, judge or answer."""
    mode = mode or "route"
    stage_role = role if kind in ("stage", "reask") else None
    if kind in PLANNER_KINDS:
        return "planner"
    if kind in ("check", "recheck"):
        return "judge"
    if mode == "plan":
        if kind == "fix" or stage_role in PLAN_TASK_ROLES:
            return "planner"
        if stage_role in JUDGE_ROLES:
            return "judge"
    if stage_role in ANSWER_ROLES:
        return "answer"
    if stage_role in JUDGE_ROLES:
        return "judge"
    if stage_role in PLAN_ROLES:
        return "planner"
    if kind in ("do", "fix") or stage_role in BUILD_ROLES:
        return "builder" if project else "answer"
    return "answer"


def _version_words(agent, versions):
    name = {"claude": "Claude Code", "chatgpt": "Codex", "cursor": "Cursor's agent"}.get(agent, agent)
    return f"{name} {(versions or {}).get(agent) or 'unknown'}"


def _proof(agent, key, words, state, versions):
    installed = (versions or {}).get(agent)
    entry = (state or {}).get(key)
    if (installed and installed != "unknown" and isinstance(entry, dict) and entry.get("version") == installed
            and search.counts(key, entry)):  # MCP brief 0, row 3: a shell's pass counts only with its keychain check
        return True, None
    failure = (state or {}).get(f"{key}_failure")
    head = f"{_version_words(agent, versions)}'s {words}"
    if (isinstance(failure, dict) and failure.get("version") == installed and failure.get("kind") == "ran_failed"
            and search.same_root(key, failure)):
        return False, f"{head} failed"
    return False, f"{head} hasn't run yet"


def proven(agent, ability, state, versions, *, role=None):
    """(True, None) when `agent` proved `ability` on its installed version, else (False, why). `role` matters for one
    case: a ChatGPT judge's file reads go through its read-only shell (lift brief 2, row 2)."""
    state, versions = state or {}, versions or {}
    if agent == "claude":
        key = CLAUDE_KEYS[ability]
        return _proof("claude", key, CLAUDE_WORDS[key], state, versions)
    if ability == "subagents" and agent != "claude":
        return False, CHATGPT_SUBAGENTS_WHY if agent == "chatgpt" else CURSOR_SUBAGENTS_WHY
    if agent == "chatgpt":
        if ability in CODEX_KEYS:
            key = CODEX_KEYS[ability]
            return _proof("chatgpt", key, CODEX_WORDS[key], state, versions)
        if ability == "pages":
            return False, CHATGPT_PAGES_WHY
        if ability == "files_read" and role == "judge":
            return _proof("chatgpt", CODEX_JUDGE_KEY, CODEX_WORDS[CODEX_JUDGE_KEY], state, versions)
        return True, None  # a planner's reads (the change as text) and search stay as 2.59 runs them
    if agent == "cursor" and ability in CURSOR_OFF:
        return False, CURSOR_WHY
    return True, None  # read only stays as 2.59 runs it (Cursor's text calls)


def subagents_on(task):
    """Lift brief 3, row 4: whether the task's snapshot (`tasks.subagents`, {on, max, source}; True in a test) has
    helpers on. Older tasks read off."""
    found = (task or {}).get("subagents")
    return bool(found.get("on")) if isinstance(found, dict) else bool(found)


def _task_why(ability, role, task):
    """Why the task itself keeps an ability off, or None."""
    task = task or {}
    if ability in ("files_write", "commands", "pages", "files_read", "subagents") and not task.get("project"):
        return "not a project task"
    if task.get("no_files") and ability in ("files_write", "commands", "pages", "subagents"):
        return "--no-files: read only"
    if ability in ("files_write", "commands", "pages", "files_read", "subagents") and not task.get("file_mode"):
        return "file mode off"
    if ability == "search" and task.get("file_mode") and not task.get("web") and role in ("builder", "planner", "judge"):
        return "a file call without --web has no search"
    return None


def abilities_for(agent, kind, role=None, *, mode="route", task=None, state=None, versions=None):
    """{role, asked, on, off}: the role's abilities (`asked`), those on, and {ability: why} for each left off."""
    found = role_of(kind, role, mode=mode, project=bool((task or {}).get("project")))
    asked = [a for a in ABILITIES[found] if a != "subagents" or subagents_on(task)]
    on, off = [], {}
    for ability in asked:
        why = _task_why(ability, found, task)
        if why is None:
            ok, why = proven(agent, ability, state, versions, role=found)
            if ok:
                on.append(ability)
                continue
        off[ability] = why
    return {"role": found, "asked": asked, "on": on, "off": off}


def agent_view(agent, state, versions):
    """Status's line for one agent (2.60, Status and JSON): each builder ability with whether its proof holds on the
    installed version, and why not: {ability: {"on": bool, "why": str or None}}."""
    found = {}
    for ability in ABILITIES["builder"]:
        ok, why = proven(agent, ability, state, versions)
        found[ability] = {"on": ok, "why": why}
    ok, why = proven(agent, "files_read", state, versions, role="judge")  # lift brief 2, row 11: a judge's reads in its
    found["judge_reads"] = {"on": ok, "why": why}  # copy (ChatGPT's read-only shell)
    return found


def less_line(record):
    """`Ran without commands: <why>; without page reads: <why>` for a call that ran with less than its role allows
    because its agent hadn't proved an ability; None when nothing was held back by a proof (a task rule never counts)."""
    if not record:
        return None
    held = [(a, why) for a, why in (record.get("off") or {}).items() if why not in TASK_WHYS]
    if not held:
        return None
    parts = [f"without {WORDS.get(a, a)}: {why}" for a, why in held]
    return "Ran " + "; ".join(parts)
