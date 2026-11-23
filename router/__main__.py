"""Command line: python -m router route|relay|split|resume|check|log|show|cancel|serve|migrate|probe|project|memory

Exit codes: 0 OK (for route: the result was printed, or the task was sent without waiting),
1 failed, 2 refused before anything was logged, 3 sent to Grok but no result yet
(don't resend; run check later), 4 the task came back to you (nothing was sent to an agent),
5 the result was not passed by its checker after one fix round (you were shown both sides),
130 stopped with Ctrl+C. `sr show <n> --history` lists every call a task made.
"""
import argparse
import contextlib
import copy as _copy
import dataclasses
import functools
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path

import requests
from dotenv import dotenv_values

from router import availability, cardline, chatgpt_worker, checking, claude_probe, claude_worker, codex_probe, context, cursor_probe, cursor_worker, drop, fallback, copies, filecalls, filemode, files_probe, fromblock, gitops, grok, ideas, ids, inbox, jev, jsonview, landing, locks, log, media, memory, memory_auto, memory_server, online, page, plan_limit, plansection, presets, probes, projgit, projects, receipt, relay, resume, rounds, routing, runs, safety, search, settings, split, state, status, suggest, takeover, teams, testrun, web_files_probe, whatnow
from router import auto, awake, callrun, codex_build_probe, codex_judge_probe, commandlog, commands_probe, connectors, subagents_probe, instructions, pages_probe, playbooks, roles, sandbox_settings, connread, fileview, intake, models, nextsteps, notes, projnotes, projrun, projsecrets, projspec, projtest, splitview, toolplan, versusfiles
from router import spec as spec_mod  # noqa: E402 (brief 33.2): the project's SPEC.md
from router import canaries as canaries_mod, evening as evening_mod, night as night_mod  # noqa: E402 (MCP brief 3)
from router.roster import RosterError, load_roster

presets_mod = presets  # the module, inside functions whose `presets` parameter is the loaded file
from router import plan as plan_mod  # noqa: E402 (brief 33.1) the module; many functions here keep a local `plan`

TIMEOUT_MINUTES = 30
WAIT_SECONDS = 10 * 60   # how long route waits for Grok by default
POLL_SECONDS = 20
MAX_INBOX_ERRORS = 3     # inbox errors in a row before route stops waiting
GH_LOGGED_OUT = 4        # gh's exit code when it needs `gh auth login`
MAX_BAD_ANSWERS = 3      # answers in a row that aren't choices before a task comes back
UNCHECKED_LINE = "UNCHECKED: no other agent has checked this result yet."
SANITY_NOTE = "The checker can't open links or verify facts."
FILES_NOTE = "The checker could not open the files."
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "router.db"
BACKUPS_DIR = ROOT / "backups"
ENV_PATH = ROOT / ".env"
PROBE_STATE = ROOT / "probe_state.json"   # gitignored: the Claude Code version `sr probe`'s search check passed on
CLAUDE_SETTINGS = [
    Path.home() / ".claude" / "settings.json",
    Path.home() / ".claude" / "settings.local.json",
]


def _secrets(config):
    """Build brief 22 (decision 10): every `.env` value of 8 characters or more, not only the three named keys; the same
    set the JSON and the round files redact with (safety.env_secrets)."""
    return safety.env_secrets(config)


def _file_holds_a_secret(paths, secrets):
    """Build brief 22 (decision 10): a file whose name holds a `.env` value is refused at intake (its copy is named from
    it, so it can't be renamed in the log alone)."""
    return any(secret in Path(path).name for path in paths for secret in secrets)


def _releases_its_runs(command):
    """Build brief 22 (decision 4): a command that runs tasks lets go of every run it took when it returns, however it
    returns (a result, a refusal, an error, Ctrl+C), so a row never keeps a run its process no longer has."""
    @functools.wraps(command)
    def wrapped(*args, **kwargs):
        before = set(runs._HELD)
        try:
            return command(*args, **kwargs)
        finally:
            for task_id in [t for t in list(runs._HELD) if t not in before]:
                runs.release_fully(kwargs.get("conn"), task_id)
    return wrapped


def _describe(e):
    if isinstance(e, safety.SafeError):
        return str(e)
    return f"unexpected error: {type(e).__name__}"


def _dedupe(items):
    return list(dict.fromkeys(items))


def _refusals(config, environ, settings_paths):
    """Every reason to refuse before anything is logged or sent. route and check share them."""
    return _dedupe(
        safety.check_env({**environ, **config})
        + safety.billing_problems(environ)
        + safety.billing_problems(config)
        + safety.check_claude_settings_files(settings_paths)
    )


CLAUDE_SETUP = "Claude is required for every task: see Setup, Claude (docs/SETUP.md)"


def _claude_refusal(available, out):
    """Build brief 24 (decision 2): `route`, `relay` and `split` refuse every task while Claude isn't available, before
    any row, with the reason and its Setup row. `available` is the command's availability gate (router/availability.py);
    None (a caller that hands none) checks nothing. True when it refused."""
    if available is None:
        return False
    found = available("claude")
    if found.available:
        if found.why:  # brief 24, the owner's decision 2 after F: a sign-in check that didn't answer; the call decides
            out(f"{found.why}.")
        return False
    receipt.mark(out, code=found.code)
    out(f"Refused: {found.why}. {CLAUDE_SETUP}. Nothing was logged or sent.")
    return True


def _gate(roster, config):
    """Build brief 24 (decision 1): this command's availability gate, with the checks router/online.py makes (never a
    model call, never the webhook), run side by side for the agents a task needs; an installed version is read only when
    a safety-check failure on record needs one."""
    return availability.Gate(roster, config, checks=online.CHECKS, run_all=online.run_all, probe_path=PROBE_STATE,
                             versions={"chatgpt": codex_probe.codex_version, "cursor": cursor_worker.installed_version})


def _refuse_problems(out, problems, config, environ, settings_paths, tail="Nothing was logged or sent."):
    """_refusals' problems and the tail line, printed as every command always has. Brief 21: the JSON's reason_code is
    billing_switch when a per-token switch is set, else setup (read from the switches, never from the lines)."""
    receipt.mark(out, code="billing_switch" if safety.bills_per_token(environ, config, settings_paths) else "setup",
                 command=True)
    for problem in problems:
        out(f"Refused: {problem}")
    out(tail)


# Which local call (Claude or ChatGPT) is running, so a Ctrl+C can tell a check round from the
# task's first call (and a relay stage from the chain's first call).
_STAGE = {"task_id": None, "kind": None, "agent": None, "stage": None, "role": None}
_CHECK = object()  # _relay_step's answer when every stage is done and the checker loop takes over
_TOOK = object()   # brief 24 (decision 6): _take_over made the takeover's call; the loop goes round
BACKDATE_MINUTES = None  # brief 24 (C8): SR_INJECT_OVERDUE; main sets it for one command on a scratch log only
GROK_SKIPPED = takeover.GROK_SKIPPED  # brief 24 (the owner's C11)
# Web search is on only for the calls that need the open web (build brief 3, the owner's choice;
# the three web skills since rules v2.9). The rules themselves live in router/checking.py.
LIVE_SEARCH_SKILLS = checking.WEB_SKILLS


# Rules v2.27, Memory, "The tag": `--chat` is accepted by route and relay (and with an override), refused with --project
# (one tag per task) and on a split, in main, before any row. Brief 29 (decision 12): `--project` is taken on a split.
SPLIT_CHAT_REFUSAL = ("Refused: --chat on sr split is refused: a split carries no chat tag (its pieces neither). Nothing "
                      "was logged or sent.")
ONE_TAG_REFUSAL = "Refused: one tag per task: --chat with --project. Nothing was logged or sent."


def _chat_refusal(chat):
    """Why `--chat <name>` cannot be taken, or None: the name's shape (lower case letters, digits and -)."""
    if not isinstance(chat, str) or not log.PROJECT_NAME.fullmatch(chat):
        return f"a chat name is lower case letters, digits and - (not {safety.one_line(str(chat))!r})"
    return None


def _say_new_chat(conn, chat, out):
    """`new chat: <name>` on the first task with a name the log has not seen (a typo is seen, not refused)."""
    if chat is not None and not log.chat_exists(conn, chat):
        out(f"new chat: {chat}")


# Brief 29 (decision 7): the intake helpers live in router/intake.py, where the split's approval reads them for each
# piece as `sr route` and `sr relay` read them for a task; the old names stay for the callers here.
_project_refusal = intake.project_refusal
_build_slot_refusal = intake.build_slot_refusal
_project_presets = intake.project_presets
_grok_vote_refusal = intake.grok_vote_refusal
_cursor_length_refusal = intake.cursor_length_refusal


def _file_mode_start(conn, task_id, project, agent, files_ready, out, *, read_only=False):
    """Brief 28 (decision 1): whether a --project task works on a copy of the project, decided at intake once the doer is
    known. Claude's file check is asked (and run once, under the probe lock) only when a copy agent builds (Claude, or ChatGPT
    since lift brief 2: Claude still checks its change in the copy) and every other condition holds. On: the copy is made and one line says so. Off: the record names why (the card's line); Terminal
    prints nothing more, so a project without git reads as before. Brief 33.2 fix 1: `read_only` (`--no-files`), the copy
    Claude reads and never writes; without it, handoff only with the reason."""
    folder = projects.folder_of(project)
    if folder is None:
        if read_only:
            log.set_project_files(conn, task_id, {"mode": "off", "state": "none", "copy": False, "why": spec_mod.TEXT_ONLY})
        return None
    ready = files_ready if agent in filecalls.COPY_AGENTS else (lambda: (True, None))  # lift brief 2: ChatGPT's too
    ready = ready or (lambda: (False, "Claude's file check can't be run by this command"))
    found = filecalls.start(conn, task_id, project, filemode.decide(folder, files_ready=ready), agent, read_only=read_only)
    if found.get("mode") == "on":
        out(filecalls.start_words(project, found))
    return found


def _now():
    """The local time, for the date on a handoff entry (patched in tests)."""
    return datetime.now()


def _project_entry(conn, task_id, out, *, force=False):
    """Rules v2.25, "When the entry is written": the one place the router writes a task's entry into its project's
    HANDOFF.md, called after every ending (delivered, failed check, failed, stopped, returned, timed out). Once per
    ending: the write record on the task row names the ending it was made for, so a fallback or a resume gets its own
    entry while the earlier line stays. Nothing on a cancel. `force` writes again (tests)."""
    row = log.get_task(conn, task_id)
    name = log.project_of(row) if row is not None else None
    if not name or log.is_piece(row):  # brief 29 (decision 13): a piece writes no entry; its split writes one
        return
    if _mode(row) == "split" and row["status"] == "returned":  # waiting at its plan or on its pieces: not an ending
        return
    if plan_mod.waiting_answers(row):  # brief 33.4 (decision 1b): a plan waiting for answers: not an ending either
        return
    if _mode(row) == suggest.MODE:  # brief 33.4 (decisions 1b and 10): a suggest writes no entry, however it ends
        return
    if filecalls.waiting(row) and not force:  # brief 28 (decision 10): a change waiting to land gets its entry at the land
        return
    calls = log.calls_for(conn, task_id)
    if row["status"] == "returned" and not calls:  # brief 29.1 (issue 15): it came back before any agent call
        return
    state = f"{row['status']}/{row['check_state']}/{len(calls)}"
    writes = log.handoff_of(row)
    if writes and writes[-1].get("state") == state and not force:
        return
    delivered = _delivered_text(row, calls)
    root = media.MEDIA_ROOT.parent  # the image paths as `sr show` prints them: media/out/<task-id>/<name>.png
    images = [str(p.relative_to(root)) if p.is_relative_to(root) else str(p) for p in media.outputs(task_id)]
    found = context.entry_for(row, calls, date=f"{_now():%Y-%m-%d}", delivered_text=delivered, images=images)
    if found is None:
        return
    entry, kind = found
    drafts = connread.states_line(log.connector_calls_for(conn, task_id)) if kind == "entry" else None
    if drafts:  # lift brief 1, rider 26: the writes' states on the entry, "Drafts: 2 made, 1 refused"
        entry = f"{entry}\n{drafts}"
    folder = projects.folder_of(name)
    if folder is None:
        out(f"No handoff entry for #{row['n']}: project {name} is no longer registered.")
        return
    try:  # brief 29.1 (decision 6): under the project's lock, waiting for a land, undo, discard or files in to end
        with locks.held(f"project-{name}", folder=DB_PATH.parent / runs.FOLDER_NAME, task_id=task_id):
            wrote = landing.write_entry(conn, folder, row["n"], entry, journal_dir=_journal_dir())  # Cleanup 1 (2.5)
    except projects.ProjectError as e:
        out(f"No handoff entry for #{row['n']}: {safety.one_line(e)}.")
        return
    lines, start = wrote.lines, wrote.block_start
    log.add_handoff_write(conn, task_id, {"kind": kind, "text": entry, "lines": lines, "block_start": start,
                                          "state": state})
    out(f"HANDOFF.md: {'entry' if kind == 'entry' else 'line'} for #{row['n']} written ({name}, {lines} lines).")
    if wrote.warning:
        out(wrote.warning)
    warning = projects.size_warning(lines, start)
    if warning:
        out(warning)


def _say_memory_unavailable(conn, task_id, record, out):
    """Rules v2.27, "Down": one line to the owner on the first call of a task that found the store unreachable."""
    if not record or not record.get("unavailable"):
        return
    earlier = [c for c in log.calls_for(conn, task_id) if (log.call_memory_of(c) or {}).get("unavailable")]
    if earlier:
        return
    if record.get("sent"):  # the memory brief, step 2: the newest tasks went from the log
        out(f"memory: the store is down; this task gets its {record['sent']} newest tasks from the log, with no search")
    else:
        out("memory: unavailable; this task runs without its memory block")  # brief 23 (decision 5): never "sr memory"


def _memory_store(conn, task_id, out, *, hindsight, secrets):
    """Rules v2.27, "When": right after the handoff entry at every ending, the one retain for a delivered tagged
    task (router/memory.py, store): once per ending, logged on the task row, one line to the owner, never a change to
    the task's status or output, nothing retried. No store given (tests): nothing happens."""
    if hindsight is None:
        return
    row = log.get_task(conn, task_id)
    if row is None or not log.tag_of(row) or log.is_piece(row):  # brief 29 (decision 13): the split stores one memory
        return
    found = memory.store(conn, row, log.calls_for(conn, task_id), hindsight, secrets)
    if found is None:
        return
    record, line = found
    log.add_memory_write(conn, task_id, record)
    out(line)


RECALL_REDO_LINE = ("Its first call ran without the memory block, so this one would too: send the task again as a new task; "
                    "the router starts memory when that task needs it.")
RECALL_REDO_LINE_OFF = ("Its first call ran without the memory block, so this one would too: memory is off in settings, so "
                        "the router never starts the store.")


def _recall_redo_line():
    """Brief 23 (decision 5, the owner's change 1): the redo line by the memory setting (`off` never starts the store)."""
    return RECALL_REDO_LINE_OFF if settings.memory_mode() == "off" else RECALL_REDO_LINE
_CALL_WORDS = {"do": "first call", "check": "check", "fix": "fix round", "recheck": "re-check",
               "tools": "connector plan call"}  # the connector brief (row 5)


def _recall_memory_problem(task, mem, hindsight, reuse):
    """Rules v2.29 (the owner, 2026-10-20, after live #103; amended before the merge): a tagged recall task never calls
    an agent without its memory. Asked before every call such a task would make. Only a call that does a fresh recall
    (the first call) checks the store: "store" when there is no store or its recall found the store unreachable. A
    call that reuses a saved block (a re-ask, a check, fix or re-check round, a fallback, a resume) uses that block
    without asking the store; "record" only when the saved block was itself unavailable (its first call ran without
    one, as live #103 did before this rule). None when the call may go. Any other task, and an untagged one, is not
    asked (decision 12 stands)."""
    if task["skill"] != routing.NEEDS_TAG or not log.tag_of(task):
        return None
    if hindsight is None or mem is None:  # memory off: no block could ride, fresh or saved
        return "store"
    if mem.get("unavailable") or mem.get("off"):  # brief 27: an off record is no store, fresh or saved
        return "record" if reuse is not None else "store"
    return None


def _recall_came_back(conn, task, agent, kind, problem, out):
    """The task comes back before the call (rules v2.29): `returned` with the reason, one line, the project's stopped
    line. Returns _attach_context's refusal shape: (None, exit code, None)."""
    task_id, reason = task["task_id"], routing.no_store_for_recall(settings.memory_mode())
    with _hold_interrupts():
        try:
            log.return_for_memory(conn, task_id, reason)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
            return None, 1, None
    receipt.mark(out, code="memory_down")
    if log.calls_for(conn, task_id):
        what = _CALL_WORDS.get(kind, kind or "call")
        out(f"{task_id} came back to you: {reason}. The {what} by {agent} was not sent; nothing was delivered.")
    else:
        out(f"{task_id} came back to you: {reason}. Nothing was sent to an agent.")
    if problem == "record":
        out(_recall_redo_line())
    _project_entry(conn, task_id, out)
    return None, 4, None


def _notes_at_intake(config, out):
    """Brief 30 (decision 4): the router notes read and checked once, at intake, before Jev and before any row. The
    Parsed notes, or None when they are invalid: the task is refused with nothing written, naming the problem's line
    (never its text) and where to fix it (`notes_invalid`, or `notes_key` for a key or a `.env` value)."""
    found = notes.read(_secrets(config), lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
    if found.problem is None:
        return found
    receipt.mark(out, code=found.code)
    out(f"Refused: the router notes can't go with this task: {found.problem}. Fix it in {notes.WHERE}. "
        "Nothing was logged or sent.")
    return None


def _spec_at_intake(project, config, out):
    """Brief 33.2 (decision 2): the project's SPEC.md read and checked once, at intake, before Jev and before any row.
    spec.Found, None when the project has none, or False once refused (`spec_refused`, nothing written, the line
    named, never its text)."""
    if project is None:
        return None
    folder = projects.folder_of(project)
    if folder is None:
        return None
    try:
        return spec_mod.read_for_task(folder, _secrets(config))
    except spec_mod.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: SPEC.md can't go with this task: {safety.one_line(e)}. Nothing was logged or sent.")
        return False


PLAYBOOK_FLAGS = ()  # lift brief 1, row 10: main sets the task's --playbook names; () in tests and reads
SUBAGENTS_FLAG = None  # lift brief 3, row 4: main sets the task's --subagents on|off; None reads the setting


def _subagents_snapshot():
    """Lift brief 3, row 4: the task's sub-agent snapshot at intake ({on, max, source}): `--subagents` when given (source
    `task`), else the setting (`setting`); the max is always the setting's. A split's pieces and join keep the split's;
    an Auto step's own intake reads the setting (Auto follows it); a resume or takeover uses the task's."""
    on, _problem = settings.subagents()
    most, _bad = settings.subagents_max()
    if SUBAGENTS_FLAG in ("on", "off"):
        return {"on": SUBAGENTS_FLAG == "on", "max": most, "source": "task"}
    return {"on": on, "max": most, "source": "setting"}


def _subagents_view():
    """`sr subagents`' `subagents {setting, max, ready, why}`, as status gives it (`status.subagents_view`)."""
    return status.subagents_view(PROBE_STATE, _installed_versions())


def cmd_subagents(words, *, max_value=None, out=print):
    """`sr subagents [on|off] [--max <n>] [--json]` (lift brief 3, row 4; rules 2.62, Sub-agents): writes `subagents` and
    `subagents_max` in this Mac's local settings as `sr memory on|off` writes `memory` (the other keys, their order and
    the file's mode kept; a missing file made 0600; a temp file and `os.replace`). Exit 0 with the eight keys and
    `subagents {setting, max, ready, why}`, or 2 refused with nothing written: `usage` (a word but on or off, or a max
    that isn't a whole number from 1) or `setup` (the file isn't a JSON object)."""
    if len(words) > 1 or (words and words[0] not in ("on", "off")):
        receipt.mark(out, code="usage")
        out("Usage: sr subagents [on|off] [--max <n>] [--json]")
        return 2
    keys = {}
    if words:
        keys[settings.SUBAGENTS_KEY] = words[0]
    if max_value is not None:
        text = str(max_value).strip()
        if not text.isdigit() or int(text) < 1:
            receipt.mark(out, code="usage")
            out("Refused: --max is a whole number from 1. Nothing was written.")
            return 2
        keys[settings.SUBAGENTS_MAX_KEY] = int(text)
    if keys:
        try:
            settings.set_local_keys(keys)
        except settings.SettingsError as e:
            receipt.mark(out, code="setup")
            out(f"Refused: {e}. Nothing was written.")
            return 2
    view = _subagents_view()
    receipt.attach(out, subagents=view)
    out(f"Sub-agents: {view['setting']}, at most {view['max']} per call (Claude only for now)"
        + ("" if view["ready"] else f"; {view['why']}"))
    return 0


def cmd_playbooks(words, *, set_value=None, clear=False, secrets=(), out=print):
    """`sr playbooks [--json]` lists them; `add <name>`, `remove <name>`, `command <name> --set /<word>`, `project
    <project> --set <a,b> | --clear` (lift brief 1, row 10). Exit 0, or 2 refused with nothing written
    (`playbook_refused`, or `usage`)."""
    words = list(words or [])
    try:
        if not words:
            found = playbooks.listing()
            receipt.attach(out, playbooks=found, projects=playbooks.projects())
            if not found:
                out("No playbooks yet: sr playbooks add <name> (a skill in ~/.claude/skills).")
            for p in found:
                left = f", left out: {', '.join(p['left_out'])}" if p.get("left_out") else ""
                out(f"{p['name']}  {p['command']}  {p['chars']:,} characters  {p['sha256'][:12]}  added {p['added_at']}{left}")
            for project, names in sorted(playbooks.projects().items()):
                out(f"Project {project}: {', '.join(names)}")
            return 0
        verb, rest = words[0], words[1:]
        if verb == "add" and len(rest) == 1:
            record = playbooks.add(rest[0], secrets=secrets)
            receipt.attach(out, playbook={"name": rest[0], **record})
            out(f"Added playbook {rest[0]} ({record['chars']:,} characters), command {record['command']}"
                + (f"; left out: {', '.join(record['left_out'])}" if record["left_out"] else "") + ".")
            return 0
        if verb == "remove" and len(rest) == 1:
            playbooks.remove(rest[0])
            out(f"Removed playbook {rest[0]}.")
            return 0
        if verb == "command" and len(rest) == 1 and set_value is not None:
            playbooks.set_command(rest[0], set_value)
            out(f"Playbook {rest[0]}'s command is {set_value}.")
            return 0
        if verb == "project" and len(rest) == 1 and (set_value is not None) != clear:
            names = [] if clear else [n.strip() for n in set_value.split(",") if n.strip()]
            playbooks.set_project(rest[0], names)
            out(f"Project {rest[0]}'s playbooks: {', '.join(names) if names else 'none'}.")
            return 0
    except playbooks.Refused as e:
        receipt.mark(out, code=e.code, command=True)
        out(f"Refused: {safety.one_line(e)}. Nothing was written.")
        return 2
    receipt.mark(out, code="usage", command=True)
    out("Usage: sr playbooks [add <name> | remove <name> | command <name> --set /<word> | project <project> "
        "--set <a,b> | --clear] [--json]")
    return 2


def _playbooks_at_intake(project, out):
    """Lift brief 1, row 10: the task's playbooks (its --playbook names with the project's defaults), checked at intake
    before Jev: [Playbook], or False once refused with nothing written."""
    try:
        return playbooks.for_task(PLAYBOOK_FLAGS, project=project)
    except playbooks.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was logged or sent.")
        return False


def _keep_playbooks(conn, task_id, found, out):
    if not found:
        return
    try:
        record = playbooks.keep_copy(rounds.log_folder(conn), task_id, found)
    except OSError as e:
        out(f"The playbooks could not be kept with {task_id} ({type(e).__name__}); its calls go without them.")
        return
    log.set_task_playbooks(conn, task_id, record)


def _instructions_at_intake(project, config, out):
    """Lift brief 1, row 9: the project's CLAUDE.md and AGENTS.md read once at intake ([File], [] for neither, None with no
    project), or False once refused (`instructions_refused`, nothing written, the file and line named, never quoted)."""
    if project is None:
        return None
    folder = projects.folder_of(project)
    if folder is None:
        return None
    git_mode = gitops.installed() and (Path(folder) / ".git").exists()
    try:
        return instructions.read_for_task(folder, git_mode=git_mode, secrets=_secrets(config))
    except instructions.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: the project's {safety.one_line(e)}; it can't go with this task. Nothing was logged or sent.")
        return False


def _keep_instructions(conn, task_id, found, out):
    """Lift brief 1, row 9: the files kept with the task (`tasks/<id>/instructions/`) and recorded on its row."""
    if not found:
        return
    try:
        record = instructions.keep_copy(rounds.log_folder(conn), task_id, found)
    except OSError as e:
        out(f"The project's CLAUDE.md/AGENTS.md could not be kept with {task_id} ({type(e).__name__}); its calls go "
            "without them.")
        return
    log.set_task_instructions(conn, task_id, record)


def _keep_spec(conn, task_id, found, out):
    """Brief 33.2 (decision 2.1): the spec kept with the new task (`tasks/<task_id>/SPEC.md`), so every call on the task
    sends from that copy; a split's pieces send from the split's. A copy that can't be written is said."""
    if found is None:
        return
    try:
        spec_mod.keep_copy(rounds.log_folder(conn), task_id, found.text)
    except OSError as e:
        out(f"SPEC.md could not be kept with {task_id} ({type(e).__name__}); its calls go without it.")


def _keep_notes(conn, task_id, found, out):
    """Brief 30 (decision 4): a valid file with text is kept with the new task (`tasks/<task_id>/router-notes.md`), and
    every call on the task sends from that copy; a blank file keeps nothing and sends nothing. A copy that can't be
    written is said, and the task's calls send none."""
    try:
        notes.keep_copy(rounds.log_folder(conn), task_id, found)
    except OSError as e:
        out(f"The router notes could not be kept with {task_id} ({type(e).__name__}); its calls go without them.")


def _attach_context(conn, task, agent, prompt, secrets, out, *, hindsight=None, reuse=None, kind=None, role=None, handoff=None):
    """The handoff block, then the memory block, on a call about to be sent (rules v2.25 and v2.27): (prompt, context
    record, memory record), or (None, exit code 4, None) when the task came back to the owner instead (the handoff still
    looks like it holds a key, or the file is gone; or, rules v2.29, a tagged recall task's memory can't be had).
    `hindsight` is the store's client; `reuse` the earlier call row whose block this call gets again (router/memory.py,
    for_call); `kind` the call about to be sent (do, check, fix, recheck, stage, reask), for the come-back line; `role` a
    stage's role (brief 30: with `kind`, which says a judging call and a plan call for the router notes). Brief 30
    (decision 4): router notes that look like a key on the send come back the same way (`notes_key`), nothing sent."""
    try:
        prompt, record, mem = context.attach(prompt, task, agent, secrets, conn=conn, hindsight=hindsight, reuse=reuse,
                                             kind=kind, role=role, handoff=handoff)  # brief 33.4: a suggest's, read under the lock
    except (context.ContextRefused, projects.ProjectError, notes.Refused) as e:
        task_id = task["task_id"]
        if isinstance(e, notes.Refused):
            short, where, code = f"the router notes kept with it look like they hold a key (line {e.line})", "", e.code
        else:
            short = f"handoff line {e.line} looks like a key" if isinstance(e, context.ContextRefused) else safety.one_line(e)
            folder = projects.folder_of(log.project_of(task))
            where = f" (HANDOFF.md in {safety.one_line(str(folder))})" if folder else ""
            code = "handoff_key" if isinstance(e, context.ContextRefused) else "handoff_unreadable"  # brief 21: from the exception
        with _hold_interrupts():
            try:
                log.return_for_context(conn, task_id, short, code)
            except log.StateError:
                receipt.mark(out, code="state_changed")
                out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
                return None, 1, None
        receipt.mark(out, code=code)
        out(f"{task_id} came back to you: {safety.one_line(e)}{where}. Nothing was sent. Fix the line and run the "
            "task again.")
        _project_entry(conn, task_id, out)
        return None, 4, None
    problem = _recall_memory_problem(task, mem, hindsight, reuse)
    if problem:
        return _recall_came_back(conn, task, agent, kind, problem, out)
    _say_memory_unavailable(conn, task["task_id"], mem, out)
    return prompt, record, mem


@_releases_its_runs
def cmd_route(task, *, conn, config, roster, environ, settings_paths, label, post, worker, chatgpt=None,
              codex_login=None, cursor=None, cursor_ready=None, ask=None, fetch=None, close=None, sleep=None, clock=None, wait=False, source="cli",
              files=(), frames=None, drop_folder=None, ask_attach=None, convert=None, pages=None, claude_ready=None,
              web=False, project=None, chat=None, hindsight=None, skill=None, answers=None, available=None,
              chatgpt_ready=None, files_ready=None, from_ref=None, idea_ref=None, step_ref=None, model_flags=(),
              effort_flags=(), auto_run=None, auto_start=None, no_files=False, connector_names=(), out=print):
    """Route one task. `connector_names` (the connector brief, row 5): the `--connector` names, checked at intake. `no_files` (brief 33.2, decision 5; fix 1 and 1b): with --project, Claude reads a read-only copy and
    answers in text, ChatGPT checking, whatever the label or `--skill` would pick (`routing.for_no_files`); without file
    mode it runs handoff only, saying why; refused without --project. `auto_run` (brief 34, decision 2) names the run this task is a step of: the open-task rule is set
    aside (the run holds it), the row names the run as its parent, and it builds in the run's copy from the snapshot
    `auto_start`; the run's passed steps count as done for its `--step`. `from_ref` (brief 33, decision 8) names the earlier task whose delivered result it builds from;
    `idea_ref` (decision 16) the project's idea it is sent from. `project` (rules v2.25) is the registered project name from --project, or None; `chat`
    (rules v2.27) the chat name from --chat, or None (main refuses both together); a task whose skill is recall
    with neither comes back after Jev's row, before any agent call (rules v2.28, Jev); `hindsight` the memory store's
    client (main passes memory.client(requests.request); None means no store, so no block and no retain).
    `config` is the .env values; `roster` is the checked config files;
    `label` asks Jev (main passes jev.label with the key from .env; tests pass a fake).
    `chatgpt` runs a prompt through Codex (None when ChatGPT isn't configured); `codex_login`
    says whether Codex is signed in with ChatGPT, checked once per command.
    `ask` reads the owner's answer when Jev can't label the task; None means there is no terminal
    to ask in, so the task comes back instead. With wait=True a Grok task is followed until its
    result arrives; fetch, close, sleep and clock are then required (main passes the real ones).
    `files` are the paths from --file; `frames` pulls still frames from a video (media.extract_frames).
    `drop_folder` is the drop folder from config/settings.json and `ask_attach` reads the owner's y/N
    (None without a terminal, and then the folder is ignored); `convert` turns a HEIC into a jpg;
    `pages` renders a PDF's first pages to png (media.extract_pages)."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if _claude_refusal(available, out):  # brief 24 (decision 2): before any row, Jev included
        return 2
    kept_notes = _notes_at_intake(config, out)  # brief 30 (decision 4): read once, before Jev and before any row
    if kept_notes is None:
        return 2

    tag, clean = routing.parse_override(task, roster.names)
    clean = safety.redact(clean, _secrets(config))  # brief 22 (decision 10): before Jev and before the row
    if tag and tag not in roster.live:
        receipt.mark(out, code="not_live")
        out(f"Refused: {tag} is not live yet, so @{tag} can't be used. Nothing was logged or sent.")
        return 2
    if tag and available is not None and not available(tag).available:  # brief 24 (decision 5): never falls back
        found = available(tag)
        receipt.mark(out, code=found.code)
        out(f"Refused: @{tag} can't be used: {found.why}. An override never goes to another agent. "
            "Nothing was logged or sent.")
        return 2
    if not clean.strip():
        receipt.mark(out, code="bad_task")
        out("Refused: the task is empty. Nothing was logged or sent.")
        return 2
    if clean.lstrip().startswith("/"):
        receipt.mark(out, code="bad_task")
        out("Refused: a task can't start with / (claude could read it as a slash command). "
            "Nothing was logged or sent.")
        return 2
    floor = None
    if skill is not None or answers is not None:  # brief 22 (decision 2): the owner's answer by flag; Jev is skipped
        refused = _skill_refusal(conn, roster, tag, skill, answers, clean)
        if isinstance(refused, tuple):
            receipt.mark(out, code=refused[0])
            out(f"Refused: {refused[1]}. Nothing was logged or sent.")
            return 2
        floor = refused
        if floor is not None:  # the task as it was: its tag, --web and files come from the floor row
            given = {"--project": (project, log.project_of(floor)), "--chat": (chat, log.chat_of(floor)),
                     "--web": (web or None, log.web_of(floor) or None)}
            wrong = [flag for flag, (value, floor_value) in given.items() if value is not None and value != floor_value]
            if from_ref is not None:  # brief 33 (decision 8): --answers carries the floor row's --from
                named = log.find_task(conn, str(from_ref))[0]
                if named is None or named["task_id"] != fromblock.source_of(floor):
                    wrong.append("--from")
            if idea_ref is not None and str(idea_ref).strip() != str(floor["idea"]):  # ...and its --idea
                wrong.append("--idea")
            if files or wrong:
                receipt.mark(out, code="flag_refused")
                what = "--file" if files else wrong[0]
                out(f"Refused: {what} with --answers: #{floor['n']}'s task goes again as it was (its tag, --web, files "
                    "and --from come from it). Nothing was logged or sent.")
                return 2
            project, chat, web = log.project_of(floor), log.chat_of(floor), log.web_of(floor)
            from_ref = fromblock.source_of(floor)
            idea_ref = floor["idea"]
    if no_files and project is None:  # brief 33.2 (decision 5): the switch is a project task's
        receipt.mark(out, code="flag_refused")
        out("Refused: --no-files goes with --project: it runs a project task handoff only. Nothing was logged or sent.")
        return 2
    if project is not None:  # rules v2.25: every --project refusal before any row or call
        if tag:
            receipt.mark(out, code="override_refused")
            out(f"Refused: an override prefix with --project is refused (@{tag}): an override may run unchecked, and a "
                "project's handoff is never written unchecked. Nothing was logged or sent.")
            return 2
        refused = _project_refusal(conn, project, open_rule=auto_run is None)  # brief 34: the run holds the project
        if refused:
            receipt.mark(out, code=refused[0])
            out(f"Refused: {refused[1]}. Nothing was logged or sent.")
            return 2
    kept_spec = _spec_at_intake(project, config, out)  # brief 33.2 (decision 2): read once, before Jev and before any row
    if kept_spec is False:
        return 2
    kept_instructions = _instructions_at_intake(project, config, out)  # lift brief 1, row 9: read once, before any row
    if kept_instructions is False:
        return 2
    kept_playbooks = _playbooks_at_intake(project, out)  # lift brief 1, row 10: before Jev
    if kept_playbooks is False:
        return 2
    if chat is not None:  # rules v2.27: the shape only; no registry, nothing to create
        refused = _chat_refusal(chat)
        if refused:
            receipt.mark(out, code="bad_name")
            out(f"Refused: {refused}. Nothing was logged or sent.")
            return 2
    if floor is not None and (model_flags or effort_flags):  # brief 33.3: a floor row's choices come from that row
        receipt.mark(out, code="flag_refused")
        out(f"Refused: --model with --answers: #{floor['n']}'s task goes again as it was (its models come from it). "
            "Nothing was logged or sent.")
        return 2
    choices = (log.models_of(floor) if floor is not None  # brief 33.3 (decision 4): before Jev, before --step's file check and any probe
               else _model_choices(model_flags, effort_flags, _route_models_allowed, out))
    if choices is False:
        return 2
    source_row = _from_refusal(conn, from_ref, out)  # brief 33 (decision 8): before Jev, nothing written
    if source_row is False:
        return 2
    idea = _idea_refusal(conn, idea_ref, project, out, floor=floor)  # brief 33 (decision 16): before Jev
    if idea is False:
        return 2
    step = _step_refusal(conn, step_ref, project, files_ready, out, passed=_run_passed(conn, auto_run))  # brief 33.1 (decision 12): before Jev
    if step is False:
        return 2
    chosen = _connectors_at_intake(connector_names, config, out)  # the connector brief (row 5): before Jev, nothing written
    if chosen is False:
        return 2
    cursor_ok = None
    if tag == "cursor":  # rules v2.28 with the owner's 20 Oct change: ready before any row, or refused with the reason
        cursor_ok = _cursor_readiness(cursor, cursor_ready)
        if not cursor_ok[0]:
            receipt.mark(out, code=cursor_ok.code)
            out(f"Refused: {cursor_ok[1]}. Nothing was logged or sent.")
            return 2
    dropped = _offer_drop(drop_folder, ask_attach, out, skip=files) if floor is None else []
    # brief 23 (decision 8): a --file at the drop folder's top level moves to sent/<task_id>/ once attached, as a drop does
    given_in_folder = [Path(f) for f in files if drop.at_top_level(drop_folder, f)] if floor is None else []
    task_id = ids.new_task_id()
    receipt.mark(out, task_id=task_id)  # brief 21: the JSON names it once its row exists
    if floor is not None:  # brief 22: the floor row's own copies, taken in again under the new task
        files = [media.in_dir(floor["task_id"]) / f["name"] for f in log.files_of(floor)]
    with tempfile.TemporaryDirectory(prefix="sr-intake-") as temp:
        try:
            sources, originals = _convert_all(list(files) + dropped, Path(temp), convert or drop.convert_heic)
        except drop.DropError as e:
            receipt.mark(out, code="bad_file")
            out(f"Refused: {safety.one_line(e)}. Nothing was logged or sent.")
            return 2
        if _file_holds_a_secret(list(sources) + list(originals), _secrets(config)):
            receipt.mark(out, code="bad_file")
            out("Refused: a file name holds a value from .env; rename the file. Nothing was logged or sent.")
            return 2
        problems = media.check_files(sources)  # before the log row and before Jev (rules v2.10, Media)
        if problems:
            receipt.mark(out, code="bad_file")
            for problem in problems:  # a problem names the file as it is, so it prints through one_line
                out(f"Refused: {safety.one_line(problem)}")
            out("Nothing was logged or sent." + (" The drop folder is as it was." if dropped else ""))
            return 2
        if sources and tag in routing.NO_FILES_FOR:  # rules v2.10 and v2.28: never a file to Grok or Cursor
            receipt.mark(out, code="files_to_agent")
            out(f"Refused: @{tag} can't take files; a file goes only to Claude and ChatGPT. Nothing was logged or sent.")
            return 2
        records = []
        if sources:
            try:
                records = _take_in(task_id, sources, frames or media.extract_frames, pages or media.extract_pages)
            except media.MediaError as e:
                media.remove_task_folders(task_id)
                receipt.mark(out, code="bad_file")
                out(f"Refused: {e}. Nothing was logged or sent.")
                return 2
    moving = given_in_folder + dropped
    if moving:
        dest = drop.move_sent(drop_folder, task_id, moving)
        for record, original in zip(records, originals):
            if original in moving:
                record["moved_to"] = str(dest)
        out(f"Moved {len(moving)} file(s) from the drop folder to {dest}/.")
    for record, original in zip(records, originals):
        if original.name != record["name"]:
            record["original"] = original.name
    if floor is not None:  # what the owner's files were called, and where the drop folder moved them, as the floor row says
        for record, was in zip(records, log.files_of(floor)):
            for key in ("original", "moved_to"):
                if was.get(key):
                    record[key] = was[key]
    secrets = _secrets(config)
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=cursor_ok, fetch=fetch, close=close,
                           sleep=sleep, clock=clock, wait=wait, presets=None,
                           live=roster.live, claude_ready=claude_ready, hindsight=hindsight, chatgpt_ready=chatgpt_ready,
                           available=available, roster=roster)
    _STAGE.update(task_id=None, kind=None, agent=None, stage=None, role=None)
    try:
        # Every Jev call that used tokens ends in a log row, so a Ctrl+C here waits until the
        # row is written. One row per task, logged before anything else happens.
        with _hold_interrupts() as held:
            if skill is not None:  # brief 22 (decision 2): the owner's label; Jev is not asked
                answer = {"status": "not_asked", "tokens": 0}
            else:  # Jev gets the owner's text plus one line per file; the log keeps the text and the files apart.
                answer = label(media.jev_text(clean, records), task_id=task_id,
                               tokens_this_month=log.jev_tokens_this_month(conn))
                # brief 29.1 (decision 24): the stored status is judged against the task's own floor (0.4 when tagged)
                answer = jev.judge(answer, roster, tagged=project is not None or chat is not None)
            first_of_chat = chat is not None and not log.chat_exists(conn, chat)
            try:
                log.add_task(conn, task_id, clean, source, answer, files=records, web=web, project=project, chat=chat,
                             run=runs.me(), owner_label=skill is not None, parent=auto_run,  # brief 34: a run's step
                             answers=floor["task_id"] if floor is not None else None,  # brief 22: born with its run
                             from_task=source_row["task_id"] if source_row else None,  # brief 33 (decision 17)
                             idea=idea, plan_step=step or None,  # brief 33.1 (decision 19)
                             models=choices or None,  # brief 33.3 (decision 4): the task's own choices
                             connectors=chosen,  # the connector brief (row 5): each allowed tool as of intake
                             subagents=_subagents_snapshot())  # lift brief 3, row 4: an Auto step's own reads the setting
            except log.StateError:
                receipt.mark(out, code="already_used")
                out(f"Refused: #{floor['n']} was answered or closed a moment ago. Nothing was logged or sent.")
                media.remove_task_folders(task_id)
                return 2
            runs.adopt(task_id)
            _keep_notes(conn, task_id, kept_notes, out)  # brief 30 (decision 4): the task's own copy
            _keep_spec(conn, task_id, kept_spec, out)  # brief 33.2 (decision 2.1): its own copy (a run's step too)
            _keep_instructions(conn, task_id, kept_instructions, out)  # lift brief 1, row 9
            _keep_playbooks(conn, task_id, kept_playbooks, out)  # lift brief 1, row 10
        if first_of_chat:
            out(f"new chat: {chat}")
        if held.pressed:
            raise KeyboardInterrupt
        has_files, tagged = bool(records), project is not None or chat is not None
        table = _routing_table(available, roster, skill or answer.get("label"))  # brief 24: availability, side by side
        if skill is not None:  # brief 22: the skill table routes the owner's answer, as after the floor prompt
            decision = routing.decide(answer, roster, answer=skill, can_ask=False, files=has_files, tagged=tagged,
                                      available=table)
        else:
            decision = routing.decide(answer, roster, override=tag, can_ask=ask is not None, files=has_files, tagged=tagged,
                                      available=table)
        if decision.action == "ask":
            out(_jev_text(answer, roster))
            choice = _ask_for_skill(ask, roster, out)
            decision = routing.decide(answer, roster, override=tag, answer=choice, files=has_files, tagged=tagged,
                                      available=table)
        if no_files and project is not None and auto_run is None:  # brief 33.2 fix 1b: Claude reads, ChatGPT checks
            decision = routing.for_no_files(decision, table, roster)
        if decision.action == "send" and decision.agent == "grok" and source_row:  # brief 33 (decision 11)
            decision = _grok_from_return(conn, task_id, decision, secrets) or decision
        if decision.action == "return":
            return _came_back(conn, task_id, answer, decision, roster, out)
        try:
            _set_route(conn, task_id, decision, roster)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}. Nothing was sent.")
            return 1
        if decision.reason == "override" and decision.skill is None:
            out(_jev_text(answer, roster))
        out(_route_text(task_id, answer, decision, roster))
        if auto_run is not None:  # brief 34 (decision 2): the step builds in the run's copy from its snapshot
            _auto_file_mode(conn, task_id, auto_run, auto_start, decision.agent, out)
        elif project is not None and no_files:  # brief 33.2 fix 1 (the owner's decision 1): a read-only copy, text back
            _file_mode_start(conn, task_id, project, decision.agent, files_ready, out, read_only=True)
        elif project is not None:  # brief 28 (decision 1): file mode, now that the doer is known
            _file_mode_start(conn, task_id, project, decision.agent, files_ready, out)
        return _run_loop(conn, task_id, deps, secrets, out)
    except KeyboardInterrupt:
        return _after_interrupt(conn, task_id, secrets, out, hindsight=hindsight)


# ---------- Auto (build brief 34, rules 2.48's Auto section): the run ----------

AUTO_USAGE = ("sr auto <project> --on [--dry-run [--evening]] [--budget <n> --allowance <n> --attempts <n> "
              "--tiers <n> [--usage -- '<words>']] | --off | --status")


def _run_passed(conn, run_id):
    """Brief 34 (decision 2): a run's passed steps, {k: row}, counted as done for its next step's --step; None without
    a run (`auto.passed_rows`)."""
    return auto.passed_rows(conn, run_id)


def _auto_file_mode(conn, task_id, run_id, start, agent, out):
    """Brief 34 (decision 2): a run's step builds in the run's copy from its starting snapshot, as a split's piece builds
    in its split's copy; another doer than Claude can't change project files, and its result is text."""
    run = log.get_task(conn, run_id)
    copy = log.project_files_of(run) or {}
    k = (log.plan_step_of(log.get_task(conn, task_id)) or {}).get("step")
    if agent in filecalls.COPY_AGENTS and copy.get("mode") == "on":  # lift brief 2, row 5: ChatGPT and Cursor too
        found = {**filecalls.piece_record(run_id, k, copy), "start": start, "run": run_id}
        over = ((night_mod.of(log.auto_of(run)) or {}).get("overrides") or {}).get("tests")
        if over:  # MCP brief 3, row 6: the run's test command tonight, on this step's record (filecalls.test_words)
            found["test_words"] = list(over)
        out(f"Files: step {k} builds in run #{run['n']}'s copy from its snapshot {start}; the run lands the whole change "
            "once.")
    else:
        found = {"mode": "off", "owner": run_id, "run": run_id, "state": "none", "copy": False,
                 "why": f"{availability.name_of(agent)} can't change project files: its result is text"}
    log.set_project_files(conn, task_id, found)
    return found


def _auto_run_row(conn, name):
    """The project's run while it holds the project (`auto.run_row_of`)."""
    return auto.run_row_of(conn, name)


def _auto_can_start(conn, name, run=None, *, claude_ok=True, files_ready=None):
    """Brief 34 (decision 1): why `sr auto <name> --on` would be refused now, or None (`auto.can_start`)."""
    return auto.can_start(conn, name, run, claude_ok=claude_ok, files_ready=files_ready)


def _project_auto(conn, name):
    """Brief 34 (decision 10): a project's Auto state for the project list and status (`auto.project_entry`)."""
    return auto.project_entry(conn, name)


def _auto_note(conn, run_id, note):
    conn.execute("UPDATE tasks SET check_note = ? WHERE task_id = ?", (note, run_id))
    conn.commit()


@_releases_its_runs
def cmd_auto(words, *, conn, config, roster, loaded, environ, settings_paths, label, post, worker, chatgpt=None,
             codex_login=None, cursor=None, cursor_ready=None, fetch=None, close=None, sleep=None, clock=None,
             claude_ready=None, hindsight=None, available=None, chatgpt_ready=None, files_ready=None, on=False, off=False,
             status=False, dry_run=False, source="cli", out=print, night_flags=None, usage=False, text=None,
             evening=False, night_tool=None, path=None, offset=0, step=None, expect=None, delete=False, field=None,
             resume_k=None):
    """`sr auto <project> --on [--dry-run] | --off | --status` (brief 34). `--on` starts a run on the project's current
    plan from its first open step, or goes on from where a stopped run stopped (decision 4), after every refusal of decision
    1 (`auto_refused`, nothing written); `--dry-run` says what the run would cover and writes nothing; `--off` stops a
    running run after the step in progress; `--status` prints the run. The run goes step to step in this process until a
    stop (decision 5)."""
    words = list(words or [])
    if night_tool is not None:  # MCP brief 3, row 6: the Commander's tools, none with --on, --off or --status
        if len(words) != 1 or on or off or status or dry_run or usage or any(v is not None for v in (night_flags or {}).values()):
            receipt.mark(out, code="usage", command=True)
            out(f"Refused: {NIGHT_TOOL_USAGE}. Nothing was changed.")
            return 2
        if night_tool not in ("fix_check", "resume_step"):
            return _night_tool(conn, words[0], night_tool, path=path, offset=offset, step=step, expect=expect,
                               delete=delete, field=field, text=text, secrets=_secrets(config), out=out)
        deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                               codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=None, fetch=fetch,
                               close=close, sleep=sleep, clock=clock, wait=True, presets=loaded,
                               live=roster.live if roster is not None else {}, claude_ready=claude_ready,
                               hindsight=hindsight, chatgpt_ready=chatgpt_ready, available=available, roster=roster)
        go_on = functools.partial(_night_go_on, deps=deps, environ=environ, settings_paths=settings_paths, label=label,
                                  source=source, files_ready=files_ready)
        if night_tool == "fix_check":
            if step is None or text is None or path is not None or expect is not None or delete or field is not None:
                receipt.mark(out, code="usage", command=True)
                out(f"Refused: sr auto <project> --fix-check --step <k> -- '<reason>'. Nothing was changed.")
                return 2
            return _night_fix_check(conn, words[0], step, text, deps, _secrets(config), out, go_on=go_on, source=source)
        if any(x is not None for x in (step, text, path, expect, field)) or delete:
            receipt.mark(out, code="usage", command=True)
            out("Refused: sr auto <project> --resume-step <k>. Nothing was changed.")
            return 2
        return _night_resume_step(conn, words[0], resume_k, deps, _secrets(config), out, go_on=go_on)
    flags_given = any(v is not None for v in (night_flags or {}).values())
    if (len(words) != 1 or sum(1 for x in (on, off, status) if x) != 1 or (dry_run and not on)
            or (evening and not dry_run) or ((flags_given or usage) and not on) or (usage and text is None)
            or (text is not None and not usage)):
        receipt.mark(out, code="usage", command=True)
        out(f"Refused: {AUTO_USAGE}. Nothing was logged or sent.")
        return 2
    try:  # MCP brief 3, row 4: the night's numbers, all or none, checked before anything is read or written
        flags = night_mod.numbers(night_flags or {}, usage=text if usage else None, secrets=_secrets(config))
    except night_mod.NightError as e:
        receipt.mark(out, code=e.code, command=True)
        out(f"Refused: {safety.one_line(e)}. Nothing was logged or sent.")
        return 2
    name = words[0]
    if status:
        return _auto_status(conn, name, out)
    if off:
        return _auto_off(conn, name, out)
    problems = _refusals(config, environ, settings_paths)  # the billing switches, as every sending command checks
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    claude = available("claude") if available is not None else None
    claude_ok, claude_why = teams.split_ready(claude) if claude is not None else (True, None)
    run = _auto_run_row(conn, name)
    why = _auto_can_start(conn, name, run, claude_ok=claude_ok, files_ready=files_ready)
    if why is not None:
        receipt.mark(out, code=auto.REFUSED, command=True)
        out(f"Refused: Auto can't start on {name}: {why}. Nothing was logged or sent.")
        return 2
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=None, fetch=fetch,
                           close=close, sleep=sleep, clock=clock, wait=True, presets=loaded, live=roster.live,
                           claude_ready=claude_ready, hindsight=hindsight, chatgpt_ready=chatgpt_ready,
                           available=available, roster=roster)
    plan_row = plan_mod.current(conn, name)
    plan_record = plan_mod.record_of(plan_row)
    steps = plan_mod.steps_of(plan_record)
    passed = _run_passed(conn, run["task_id"]) if run is not None else {}
    nxt = plan_mod.first_open(conn, plan_row, found={**plan_mod.ticks(conn, plan_row), **(passed or {})})
    k0 = nxt[0] if nxt is not None else None  # None only for a run that stopped on its last step: --on finishes it
    upper = auto.upper_estimate(plan_mod.view(conn, plan_row, _plan_menu(deps)), k0) if k0 is not None else None
    spec_now = spec_mod.folder_hash(projects.folder_of(name))  # brief 33.2 (decision 7.2): the SPEC.md the run runs under
    spec_changed = False
    if run is None:
        record = auto.new_record(plan_row, steps, from_step=k0, budget=auto.budget_for(upper["max_calls"]), estimate=upper,
                                 spec_hash=spec_now)
    else:
        record = auto.stale_running_stopped(auto.cleared(log.auto_of(run) or {}))
        stop = (log.auto_of(run) or {}).get("stop") or {}
        if stop.get("code") == "budget" and upper is not None:  # decision 7: going on gives used + ceil(1.5 × U_left)
            record["budget"] = auto.budget_for(upper["max_calls"], used=record.get("used") or 0)
            record["estimate"] = upper
        spec_changed = record.get("spec_hash") != spec_now  # going on takes the new hash; the confirm says so
        record["spec_hash"] = spec_now
    if k0 is not None and k0 in auto.marks_of(plan_record):  # decision 6: a mark at the step an --on starts or goes on
        record["passed_marks"] = sorted(set(record.get("passed_marks") or []) | {k0})  # at is passed, whatever stopped it
    try:
        hook = auto.hook_budget(environ, DB_PATH, root=ROOT, is_real_log=plan_limit.is_real_log)
        _auto_hooks(environ)  # MCP brief 3 (section 10): the live check's two hooks, refused on the real log
    except auto.AutoError as e:
        receipt.mark(out, code=e.code, command=True)
        out(f"Refused: {safety.one_line(e)} Nothing was logged or sent.")
        return 2
    covered_n = len(steps) - k0 + 1 if k0 is not None else 0  # MCP brief 3, row 4: the router's own suggestions
    suggested = night_mod.suggestions(record.get("budget") or 0, covered_n)
    if flags is not None:  # the owner's numbers: his budget over budget_for's, and the night record
        record["budget"] = flags["budget"]
        old_night = night_mod.of(record)
        record["night"] = (night_mod.renewed(old_night, flags, suggested) if old_night is not None
                           else night_mod.new_night(flags, suggested))
    record["hook"] = hook is not None  # read at every --on; a hook from an earlier --on never carries over
    if hook is not None:
        record["budget"] = hook
    if flags is not None and not dry_run:  # answer 3: what is certain to stop the night refuses the --on
        found = _evening(conn, name, plan_row, record, k0, deps, reuse=True)
        record["night"]["warnings"] = list(found["warnings"])  # row 9: the recap's "left open"
        if found["refusals"]:
            receipt.mark(out, code=auto.REFUSED, command=True)
            out(f"Refused: Auto can't start the night on {name}: {safety.one_line(found['refusals'][0]['words'])}. "
                "Nothing was logged or sent.")
            return 2
    if dry_run:
        doc = auto.dry_run_view(plan_row, record, plan_record, used=record.get("used") or 0, spec_changed=spec_changed)
        doc["suggested"] = suggested  # MCP brief 3, row 4: beside the numbers the owner says
        doc["allowance_words"] = night_mod.allowance_words(suggested["allowance"])
        doc["night"] = night_mod.of(record)
        doc["evening"] = _evening(conn, name, plan_row, record, k0, deps) if evening else None
        doc["commands"] = _auto_commands_words()  # lift brief 1, row 4 (Q4): the confirm says so; no probe runs here
        if spec_changed:
            out(auto.SPEC_ON_LINE)
        out(doc["words"])
        out(f"Steps' builds: {doc['commands']}.")
        out(doc["overrun"])
        out(f"Suggested for a night: budget {suggested['budget']}, allowance {doc['allowance_words']}, "
            f"{suggested['attempts']} fix attempts a step, tiers up to {suggested['tiers']}.")
        for line in ([f"Evening refuses: {r['words']}" for r in doc["evening"]["refusals"]]
                     + [f"Evening warns: {w}" for w in doc["evening"]["warnings"]] if doc["evening"] else []):
            out(safety.one_line(line))
        receipt.attach(out, always=True, auto=doc)
        return 0
    secrets = _secrets(config)
    if run is None:
        run_id = ids.new_task_id()
        folder = projects.folder_of(name)
        decision = filemode.decide(folder, files_ready=files_ready or (lambda: (True, None)))
        try:
            made = copies.make(run_id, decision.repo.folder, decision.repo.head)
        except (copies.CopyError, OSError) as e:
            receipt.mark(out, code=auto.REFUSED, command=True)
            out(f"Refused: the copy of {name} could not be made: {safety.one_line(str(e))[:200]}. Nothing was logged or sent.")
            return 2
        receipt.mark(out, task_id=run_id)
        text = f"Auto: plan #{plan_row['n']}, steps {k0} to {len(steps)}"
        with _hold_interrupts():
            log.add_task(conn, run_id, text, source, {"status": "not_asked", "tokens": 0}, mode=auto.MODE, project=name,
                         run=runs.me(), auto=record)
            runs.adopt(run_id)
            log.set_project_files(conn, run_id, {
                "mode": "on", "state": "none", "copy": True, "base": decision.repo.head, "branch": decision.repo.branch,
                "files": made.files, "left_out": made.left_out, "changed": [], "diff": None, "latest": None, "tests": None,
                "commit": None, "undo_commit": None, "why": None})
        out(f"{run_id}: Auto on {name}: {auto.dry_run_view(plan_row, record, plan_record)['words']}")
        out(filecalls.start_words(name, log.project_files_of(log.get_task(conn, run_id))) + "; every step builds in it")
    else:
        run_id = run["task_id"]
        receipt.mark(out, task_id=run_id)
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
            log.reopen_run(conn, run_id, run=runs.me())
            runs.adopt(run_id)
        out(f"{run_id}: Auto goes on on {name}: {auto.dry_run_view(plan_row, record, plan_record, used=record.get('used') or 0)['words']}")
    return _auto_run(conn, run_id, deps, secrets, out, environ=environ, settings_paths=settings_paths, label=label,
                     source=source, files_ready=files_ready)


NIGHT_TOOL_FLAGS = ("copy_read", "fix_write", "fix_step", "fix_tests", "fix_check")  # resume_step: an int flag
NIGHT_TOOL_USAGE = ("sr auto <project> --copy-read [--path <rel>] [--offset <n>] | --fix-write --step <k> --path <rel> "
                    "--expect <sha256|none> [--delete] [-- '<text>'] | --fix-step --step <k> --field text|done_when -- "
                    "'<words>' | --fix-tests -- '<words>'")
COPY_LIST_MOST = 500     # section 3.4: the copy's file list, at most this many, the cut said
COPY_READ_CHARS = 4000   # a file's text, this many characters a call, as `result` gives a job's
FIX_WRITE_MOST = 200_000  # [my call] one whole file, at most this many characters


def _night_refuse(out, code, words, what="Nothing was changed"):
    receipt.mark(out, code=code, command=True)
    out(f"Refused: {safety.one_line(words)}. {what}.")
    return 2


def _copy_path_problem(run_id, rel, *, writing):
    """Why `rel` can't be read or written in the run's copy, or None (section 3.4's path rule): relative, no `..` part,
    no link on the way, inside the copy after resolving, not one the copy never holds."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\x00" in rel or "\\" in rel:
        return "the path is relative to the copy's top, like tray/needs.py"
    parts = [x for x in rel.split("/") if x not in ("", ".")]
    if not parts or ".." in parts:
        return "the path stays inside the copy (no .. part)"
    if copies.excluded(rel):
        return f"the copy never holds {copies.excluded(rel)}"
    root = copies.folder_of(run_id)
    here = root
    for i, part in enumerate(parts):
        here = here / part
        if here.is_symlink():
            return f"{'/'.join(parts[:i + 1])} is a link"
        if i < len(parts) - 1 and here.exists() and not here.is_dir():
            return f"{'/'.join(parts[:i + 1])} is a file, not a folder"
    try:
        if not here.resolve().is_relative_to(root.resolve()):
            return "the path leaves the copy"
    except OSError:
        return "the path could not be read"
    if here.exists() and not here.is_file():
        return f"{rel} is not a plain file"
    return None


def _sha_of(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _night_copy_read(conn, name, path, offset, secrets, out):
    """Section 3.4, `--copy-read`: writes nothing. No path: the copy's files (path, size, SHA-256), at most 500, the cut
    said; a path: 4,000 characters of the file from `offset`, its SHA-256 and size. Through the redactor."""
    run = _auto_run_row(conn, name)
    if run is None or not copies.exists(run["task_id"]):
        return _night_refuse(out, "wrong_state", f"{name} has no run with a copy", "Nothing was read")
    run_id = run["task_id"]
    root = copies.folder_of(run_id)
    if path is None:
        files, total = [], 0
        for top, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not copies.excluded(os.path.relpath(os.path.join(top, d), root))
                             and not os.path.islink(os.path.join(top, d)))
            for n in sorted(names):
                full = Path(top) / n
                rel = full.relative_to(root).as_posix()
                if copies.excluded(rel):
                    continue
                total += 1
                if len(files) >= COPY_LIST_MOST:
                    continue
                if full.is_symlink():
                    files.append({"path": safety.redact(rel, secrets), "link": True})
                else:
                    files.append({"path": safety.redact(rel, secrets), "size": full.stat().st_size, "sha256": _sha_of(full)})
        cut = total - len(files)
        receipt.attach(out, copy={"run": run_id, "n": run["n"], "files": files, "total": total, "cut": cut})
        out(f"Run #{run['n']}'s copy: {total} file{'' if total == 1 else 's'}" + (f", the first {len(files)} listed" if cut else "") + ".")
        for f in files:
            out(f"  {f['path']}" + ("  (a link)" if f.get("link") else f"  {f['size']} bytes  {f['sha256'][:12]}"))
        return 0
    problem = _copy_path_problem(run_id, path, writing=False)
    if problem:
        return _night_refuse(out, "bad_path", problem, "Nothing was read")
    full = root / path
    if not full.is_file():
        return _night_refuse(out, "bad_path", f"no file {path} in run #{run['n']}'s copy", "Nothing was read")
    if offset is None or offset < 0:
        return _night_refuse(out, "usage", "--offset is 0 or more", "Nothing was read")
    data = full.read_bytes()
    text = data.decode("utf-8", errors="replace")
    piece = safety.redact(text[offset:offset + COPY_READ_CHARS], secrets)
    more = offset + COPY_READ_CHARS < len(text)
    receipt.attach(out, copy={"run": run_id, "n": run["n"], "path": path, "sha256": _sha_of(full), "size": len(data),
                              "chars": len(text), "offset": offset, "text": piece,
                              "next_offset": offset + COPY_READ_CHARS if more else None})
    out(f"{path} in run #{run['n']}'s copy: {len(data)} bytes, SHA-256 {_sha_of(full)}; characters {offset} to "
        f"{min(offset + COPY_READ_CHARS, len(text))} of {len(text)}:")
    out(piece)
    return 0


def _night_test_words(run_record, name):
    """The run's test command tonight: the night's override, else the project's."""
    over = ((night_mod.of(run_record) or {}).get("overrides") or {}).get("tests")
    return list(over) if over else (projects.tests_of(name) or [])


def _night_reading(run_id, record, name, entry, step, plan_record):
    """The attempt's tier so far: the copy now against its `fix-<k>-<a>-before` snapshot, and the overrides."""
    from router import tiers as tiers_mod
    now = f"fix-{entry['step']}-{entry['attempt']}-now"
    copies.snapshot(run_id, now)
    before = copies.contents_at(run_id, entry["snapshot"])
    after = copies.contents_at(run_id, now)
    link = lambda found: {p: (tiers_mod.LINK if v == copies.LINK_MODE else v) for p, v in found.items()}  # noqa: E731
    night = night_mod.of(record)
    return tiers_mod.read(link(before), link(after), (entry.get("overrides") or {}).get("before"),
                          _copy.deepcopy(night.get("overrides")), test_words=_night_test_words(record, name),
                          plan_record=plan_record, step=step)


def _night_tool(conn, name, tool, *, path, offset, step, expect, delete, field, text, secrets, out):
    """MCP brief 3, row 6 (section 3.4): the Commander's tools on the project's run, each behind the doors' guards,
    under the run's hold. `copy_read` reads; `fix_write`, `fix_step` and `fix_tests` change the run's copy or its night
    overrides only, after the attempt's first change takes the `fix-<k>-<a>-before` snapshot. A refusal changes nothing."""
    if tool == "copy_read":
        if step is not None or expect is not None or delete or field is not None or text is not None:
            return _night_refuse(out, "usage", NIGHT_TOOL_USAGE)
        return _night_copy_read(conn, name, path, offset, secrets, out)
    run = _auto_run_row(conn, name)
    if run is None:
        return _night_refuse(out, "other_project", f"{name} has no run")
    run_id = run["task_id"]
    with runs.held(conn, run_id) as ok:
        if not ok:
            return _night_refuse(out, "wrong_state", f"run #{run['n']} is running in another process")
        run = log.get_task(conn, run_id)
        record = log.auto_of(run) or {}
        stop = record.get("stop") or {}
        stopped_k = stop.get("step")
        if tool == "fix_write":
            if step is None or path is None or expect is None or (delete and text):
                return _night_refuse(out, "usage", NIGHT_TOOL_USAGE)
        elif tool == "fix_step":
            if step is None or field is None or text is None or path is not None or expect is not None or delete:
                return _night_refuse(out, "usage", NIGHT_TOOL_USAGE)
        elif tool == "fix_tests":
            if text is None or step is not None or path is not None or expect is not None or delete or field is not None:
                return _night_refuse(out, "usage", NIGHT_TOOL_USAGE)
        # fix_step names the step whose words change (the stopped one or a later open one); its attempt is the stopped
        # step's, as fix_tests' is
        guard_step = step if tool == "fix_write" else stopped_k
        refusal = night_mod.door_refusal(run, record, tool, guard_step, project=name, state=auto.run_state(run, record))
        if refusal:
            return _night_refuse(out, *refusal)
        night = record["night"]
        plan_row = log.get_task(conn, record["plan"])
        plan_record = plan_mod.record_of(plan_row)
        from router import tiers as tiers_mod
        if tool == "fix_write":
            if tiers_mod.is_tier4_path(path):  # A4: refused at once, and the night closes
                return _night_close(conn, run_id, record, f"a fix tried to write {path}, which is tier 4", out)
            problem = _copy_path_problem(run_id, path, writing=True)
            if problem:
                return _night_refuse(out, "bad_path", problem)
            if not delete:
                text = text if text is not None else ""
                if len(text) > FIX_WRITE_MOST:
                    return _night_refuse(out, "too_long", f"a fix writes at most {FIX_WRITE_MOST:,} characters, not {len(text):,}")
                if "\x00" in text:
                    return _night_refuse(out, "bad_text", "the text holds a NUL")
                if safety.key_like(text) is not None or safety.redact(text, secrets) != text:
                    return _night_close(conn, run_id, record, f"a fix to {path} held a key shape or a .env value", out)
            target = copies.folder_of(run_id) / path
            now_sha = _sha_of(target) if target.is_file() else "none"
            if expect != now_sha:
                return _night_refuse(out, "stale", f"{path}'s SHA-256 is {now_sha[:16]}…, not the one given: read it again"
                                     if now_sha != "none" else f"{path} isn't in the copy: expect none")
            if delete and now_sha == "none":
                return _night_refuse(out, "bad_path", f"no file {path} to delete")
        elif tool == "fix_step":
            problem = night_mod.step_line_problem(field, text)
            steps = plan_mod.steps_of(plan_record)
            if problem is None and not 1 <= step <= len(steps):
                problem = f"plan #{plan_row['n']} has no step {step}"
            if problem is None:
                entry_k = auto.step_entry(record, step)
                if step < (stopped_k or 0) or (entry_k or {}).get("state") == "done":
                    problem = f"step {step} is done: only the stopped step or a later open one changes tonight"
            if problem:
                return _night_refuse(out, "bad_step", problem)
        elif tool == "fix_tests":
            folder = projects.folder_of(name)
            try:
                words = testrun.split_words(text)
                problem = testrun.check_words(words, folder)
            except testrun.TestsError as e:
                words, problem = None, str(e)
            if problem or not words:
                return _night_refuse(out, "bad_tests", problem or "the test command is empty")
        k = stopped_k
        entry = night_mod.open_attempt(night, k)
        if entry is None:  # the attempt's first change: the copy as the failed try left it, kept by the router
            snap = f"fix-{k}-{len(night_mod.attempts_on(night, k)) + 1}-before"
            copies.snapshot(run_id, snap)
            entry = night_mod.start_attempt(night, k, snapshot=snap,
                                            overrides_before=_copy.deepcopy(night.get("overrides") or {"steps": {}, "tests": None}))
        answer = {}
        if tool == "fix_write":
            target = copies.folder_of(run_id) / path
            if delete:
                target.unlink()
                answer = {"path": path, "deleted": True, "sha256": None, "size": 0}
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(text.encode("utf-8"))
                answer = {"path": path, "sha256": _sha_of(target), "size": target.stat().st_size}
        elif tool == "fix_step":
            night.setdefault("overrides", {"steps": {}, "tests": None}).setdefault("steps", {}).setdefault(str(step), {})[field] = text
            answer = {"step": step, "field": field, "words": night_mod.step_words(night, plan_record, step)}
        else:
            night.setdefault("overrides", {"steps": {}, "tests": None})["tests"] = list(words)
            answer = {"tests": list(words)}
        reading = _night_reading(run_id, record, name, entry, k, plan_record)
        entry.update(tier=reading.tier, why=list(reading.why), files=list(reading.files),
                     overrides={"before": (entry.get("overrides") or {}).get("before"),
                                "after": _copy.deepcopy(night.get("overrides"))})
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        answer.update(step=k, attempt=entry["attempt"], tier=reading.tier, why=list(reading.why))
        receipt.mark(out, task_id=run_id)
        receipt.attach(out, night=answer)
        out(f"Run #{run['n']}, step {k}, fix attempt {entry['attempt']}: {tool.replace('_', ' ')} done; the tier so far is "
            f"{reading.tier} ({'; '.join(reading.why) or 'nothing changed'}).")
        return 0


FIX_RESULT = ("The step's change as the run's copy holds it now, from the step's own start: its files, its diff and the "
              "router's test run are below. Judge the step against its finish line.")  # the checker's result: the router's
FIX_REASON_MOST = 200


def _night_go_on(conn, run_id, *, deps, environ, settings_paths, label, source, files_ready, out):
    """A door that opened: the run goes on in this process, as `--on` would from here (the loop checks the budget, the
    marks, the spec and the needs before each step)."""
    record = auto.cleared(log.auto_of(log.get_task(conn, run_id)) or {})
    with _hold_interrupts():
        log.set_auto(conn, run_id, record)
        log.reopen_run(conn, run_id, run=runs.me())
        runs.adopt(run_id)
    return _auto_run(conn, run_id, deps, _secrets(deps.config), out, environ=environ, settings_paths=settings_paths,
                     label=label, source=source, files_ready=files_ready)


def _fix_test_task(run_id, name, record):
    """A task-like row for the run's tests at a fix check: the run's copy, the run's test command tonight."""
    found = {"mode": "on", "owner": run_id, "copy": True, "state": "none"}
    over = ((night_mod.of(record) or {}).get("overrides") or {}).get("tests")
    if over:
        found["test_words"] = list(over)
    return {"task_id": run_id, "project": name, "project_files": json.dumps(found), "mode": "fix"}


def _row_dict(row):
    return {k: row[k] for k in row.keys()}


def _night_fix_check(conn, name, k, reason, deps, secrets, out, *, go_on, source):
    """MCP brief 3, row 7 (section 3.2, door 1): check my fix. The guards; the attempt's change against its before
    snapshot (none: `no_change`); the tier (above the night's: refused; 4: the night closes); the run's tests first (a
    failing run comes back with its last 4,000 characters, no call, no attempt used); then the step's own checker, on a
    fix task of the run (mode `fix`, the reason its text, `main_agent` its doer, no call row of its own), told the step's
    words, never the reason nor who made the fix, and judging the change since the step's own start snapshot. PASS: the
    step is done and the run goes on. FIX: the fix task waits on the main agent (`waiting_on: fix`); the next fix_check
    is the re-check. A failed attempt with none left stops the run `fix_failed`."""
    if not isinstance(reason, str) or not reason.strip() or "\n" in reason or len(reason) > FIX_REASON_MOST:
        return _night_refuse(out, "bad_reason", f"the reason is one line of at most {FIX_REASON_MOST} characters")
    if safety.key_like(reason) is not None or safety.redact(reason, secrets) != reason:
        return _night_refuse(out, "bad_reason", "the reason holds a key or a value from .env")
    run = _auto_run_row(conn, name)
    if run is None:
        return _night_refuse(out, "other_project", f"{name} has no run")
    run_id = run["task_id"]
    with runs.held(conn, run_id) as ok:
        if not ok:
            return _night_refuse(out, "wrong_state", f"run #{run['n']} is running in another process")
        run = log.get_task(conn, run_id)
        record = log.auto_of(run) or {}
        refusal = night_mod.door_refusal(run, record, "fix_check", k, project=name, state=auto.run_state(run, record))
        if refusal:
            return _night_refuse(out, *refusal)
        night = record["night"]
        entry = night_mod.open_attempt(night, k)
        if entry is None:
            return _night_refuse(out, "no_change", f"nothing was changed for step {k} since its failed try")
        plan_row = log.get_task(conn, record["plan"])
        plan_record = plan_mod.record_of(plan_row)
        reading = _night_reading(run_id, record, name, entry, k, plan_record)
        if reading.tier == 0 and entry.get("state") != "waiting":
            return _night_refuse(out, "no_change", f"the copy and the overrides are as step {k}'s failed try left them")
        if reading.tier == 4:
            return _night_close(conn, run_id, record, "; ".join(w for w in reading.why) or "a tier-4 change", out)
        if reading.tier > int(night.get("tiers") or 0):
            return _night_refuse(out, "tier_too_high", f"this fix is tier {reading.tier} and tonight's limit is tier "
                                 f"{night.get('tiers')} ({'; '.join(reading.why)})")
        entry.update(tier=reading.tier, why=list(reading.why), files=list(reading.files), reason=reason,
                     overrides={"before": (entry.get("overrides") or {}).get("before"),
                                "after": _copy.deepcopy(night.get("overrides"))})
        tests = filecalls.run_tests(conn, _fix_test_task(run_id, name, record), secrets)  # the cheapest yardstick first
        if tests.get("outcome") in ("failed", "timed_out"):
            kept = filecalls._read_kept(conn, tests.get("output")) or ""
            with _hold_interrupts():
                log.set_auto(conn, run_id, record)
            receipt.mark(out, task_id=run_id)
            # always: a door's exit 4 or 5 (FIX, tests failed, a stop) carries its facts too (live check, 21 Nov)
            receipt.attach(out, always=True, night={"step": k, "attempt": entry["attempt"], "tier": reading.tier, "tests": {
                "outcome": tests.get("outcome"), "exit": tests.get("exit"), "summary": tests.get("summary"),
                "tail": safety.redact(kept[-4000:], secrets)}, "verdict": None, "checked": False,
                "allowance_left": night_mod.left(night), "went_on": False})
            out(f"Run #{run['n']}, step {k}: the tests failed before any check ({tests.get('summary')}), so no check was "
                "sent, no call counted and no attempt used.")
            return 5
        step_entry = auto.step_entry(record, k)
        step_row = log.get_task(conn, step_entry["task_id"]) if step_entry.get("task_id") else None
        if step_row is None or not step_row["checker"]:
            return _night_refuse(out, "no_checker", f"step {k}'s task has no checker to judge the fix")
        start = f"step-{k}-{int(step_entry.get('attempt') or 1)}-start"
        waiting = entry.get("state") == "waiting" and entry.get("task")
        if waiting:
            fix_id = entry["task"]
            log.reopen_fix(conn, fix_id)
        else:
            fix_id = ids.new_task_id()
            log.add_task(conn, fix_id, reason, source, {"status": "not_asked", "tokens": 0}, mode=auto.FIX_MODE,
                         project=name, parent=run_id, plan_step={"plan": plan_row["task_id"], "step": k})
            agents = tuple(deps.roster.names) if deps.roster is not None else (step_row["agent"], step_row["checker"])
            log.set_route(conn, fix_id, agents=(*agents, "main_agent"), agent="main_agent",
                          route_reason=f"the main agent's fix of step {k}, attempt {entry['attempt']}",
                          skill=step_row["skill"], checker=step_row["checker"], check_state="pending")
            entry["task"] = fix_id
        copy_record = log.project_files_of(run) or {}
        now_snap = f"fix-{k}-{entry['attempt']}-check"
        copies.snapshot(run_id, now_snap)
        change = copies.change(run_id, now_snap, since=start)  # the whole step: the failed try and the fix
        diff = filecalls._keep_diff(conn, fix_id, change.diff, secrets) if change.diff else None
        file_record = {**filecalls.piece_record(run_id, k, copy_record), "start": start, "run": run_id,
                       "changed": change.changed, "diff": diff, "latest": now_snap, "tests": tests}
        over = (night.get("overrides") or {}).get("tests")
        if over:
            file_record["test_words"] = list(over)
        log.set_project_files(conn, fix_id, file_record)
        fix_row = log.get_task(conn, fix_id)
        view = _row_dict(fix_row)
        view["task"] = night_mod.step_words(night, plan_record, k)["text"] or step_row["task"]  # never the reason
        calls = log.calls_for(conn, fix_id)
        if waiting:
            first = checking.read_check((checking.first_check_row(calls) or {"text": ""})["text"])
            step_now = checking.Step("recheck", result=FIX_RESULT, reading=first)
        else:
            step_now = checking.Step("check", result=FIX_RESULT)
        searching = _call_search(view, step_now, _ready_once(deps))
        call_id, kind, agent, prompt, web_search = _plan_call(view, step_now, calls, searching=searching)
        prompt, ctx, mem = _attach_context(conn, fix_row, agent, prompt, secrets, out, hindsight=deps.hindsight,
                                           kind=kind)
        if prompt is None:
            return _night_refuse(out, "context_refused", "the check's context could not be sent")
        prompt = filecalls.with_blocks(conn, fix_row, kind, None, agent, prompt, secrets)
        rounds.keep_prompt(conn, fix_id, call_id, kind, agent, prompt, secrets)
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)  # the entry names its fix task before the call
        SENDERS[agent](conn, fix_row, call_id, kind, prompt, deps, secrets=secrets, out=out, web_search=web_search,
                       files=(), searching=searching, limited=True, context=ctx, memory=mem)
        calls = log.calls_for(conn, fix_id)
        done = next((c for c in reversed(calls) if c["call_id"] == call_id), None)
        record = log.auto_of(log.get_task(conn, run_id)) or {}
        night = record["night"]
        entry = night_mod.open_attempt(night, k) or entry
        if done is None or done["status"] != "done":
            with _hold_interrupts():
                log.set_auto(conn, run_id, record)
            return _night_refuse(out, "check_failed", f"the check call didn't run: {(done or {}).get('text') or 'no answer'}"
                                 [:300], "The attempt stays open")
        night["used"] = int(night.get("used") or 0) + 1
        entry["calls"] = int(entry.get("calls") or 0) + 1
        found = (checking.read_recheck(done["text"], checking.read_check(checking.first_check_row(calls)["text"]))
                 if kind == "recheck" else checking.read_check(done["text"]))
        verdict = found.verdict
        entry["verdict"] = verdict
        went_on = False
        if verdict == "PASS":
            outcome = "fixed" if kind == "recheck" else "passed"
            log.set_done(conn, fix_id, FIX_RESULT, check_state=outcome)
            entry["state"] = "passed"
            step_entry = auto.step_entry(record, k)
            step_entry.update(state="done", task_id=fix_id, outcome=outcome)
            words = f"Run #{run['n']}, step {k}: the fix {outcome} its check (tier {entry['tier']}); the run goes on."
        elif verdict == "FIX" and kind == "check":
            entry["state"] = "waiting"
            log.set_fix_waiting(conn, fix_id, "the check found musts; the main agent's next fix_check re-checks it")
            words = f"Run #{run['n']}, step {k}: the check found musts; one more fix, then fix_check again re-checks it."
        else:
            entry["state"] = "failed"
            if log.get_task(conn, fix_id)["status"] in ("queued", "sent"):
                log.set_done(conn, fix_id, FIX_RESULT, check_state="failed")
            words = f"Run #{run['n']}, step {k}: fix attempt {entry['attempt']} failed its {kind.replace('recheck', 're-check')}."
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        musts = [{"n": i.n, "text": i.text} for i in (getattr(found, "items", ()) or ()) if getattr(i, "tag", None) == "must"]
        musts += [{"n": i.n, "text": i.text} for i in (getattr(found, "lines", ()) or ()) if getattr(i, "state", None) == "not_fixed"]
        answer = {"step": k, "attempt": entry["attempt"], "tier": entry["tier"], "task": fix_id, "verdict": verdict,
                  "kind": kind, "musts": musts, "tests": {"outcome": tests.get("outcome"), "summary": tests.get("summary")},
                  "allowance_left": night_mod.left(night),
                  "attempts_left": max(0, int(night.get("attempts") or 0) - night_mod.failed_attempts(night, k)),
                  "checked": True, "went_on": False}
        receipt.mark(out, task_id=run_id)
        out(words)
        if entry["state"] == "failed" and night_mod.failed_attempts(night, k) >= int(night.get("attempts") or 0):
            receipt.attach(out, always=True, night=answer)
            return _auto_stop(conn, run_id, "fix_failed", f"step {k}: the fix failed its check on every attempt",
                              step=k, out=out)
        if entry["state"] != "passed":
            receipt.attach(out, always=True, night=answer)
            return 4
        _auto_tick(conn, run_id, plan_row)
    answer["went_on"] = True
    receipt.attach(out, always=True, night=answer)
    return go_on(conn, run_id, out=out)


def _night_resume_step(conn, name, k, deps, secrets, out, *, go_on):
    """MCP brief 3, row 8 (section 3.2, door 2): resume once. The guards (a stuck call, a sub-agent limit or a process
    that ended; once a step a night), then Resume's own reading of the step (`resume.decide`; a step that ended since is
    read as it stands); the step is marked in `night.resumed` and the run goes on in this process, where the loop resumes
    it exactly as `--on` does (`_auto_step_again`). It costs nothing from the allowance; its calls count in the budget."""
    run = _auto_run_row(conn, name)
    if run is None:
        return _night_refuse(out, "other_project", f"{name} has no run")
    run_id = run["task_id"]
    with runs.held(conn, run_id) as ok:
        if not ok:
            return _night_refuse(out, "wrong_state", f"run #{run['n']} is running in another process")
        run = log.get_task(conn, run_id)
        record = log.auto_of(run) or {}
        refusal = night_mod.door_refusal(run, record, "resume_step", k, project=name, state=auto.run_state(run, record))
        if refusal:
            return _night_refuse(out, *refusal)
        entry = auto.step_entry(record, k)
        row = log.get_task(conn, entry["task_id"]) if entry.get("task_id") else None
        if row is None:
            return _night_refuse(out, "resume_refused", f"step {k} has no task to resume")
        calls = log.calls_for(conn, row["task_id"])
        found = jsonview.state_of(conn, row, calls, getattr(deps, "presets", None))
        preset = presets.for_task(row, getattr(deps, "presets", None))[0] if _mode(row) in log.CHAINED_MODES else None
        decided = resume.decide(row, calls, live=deps.live, preset=preset)
        if not decided.ok and found.outcome not in ENDED_OUTCOMES:
            return _night_refuse(out, "resume_refused", f"Resume refuses step {k}: "
                                 f"{safety.one_line(decided.reason).rstrip('.')}")
        record["night"].setdefault("resumed", []).append(k)
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        receipt.mark(out, task_id=run_id)
        receipt.attach(out, always=True, night={"step": k, "resumed": True, "went_on": True,
                                   "how": "resumed" if decided.ok else "ended since: read as it stands"})
        out(f"Run #{run['n']}, step {k}: resumed once tonight; the run goes on.")
    return go_on(conn, run_id, out=out)


def _night_close(conn, run_id, record, why, out):
    """A4: a tier-4 finding refuses with nothing changed and closes the night until the owner's next `--on`."""
    record["night"]["closed"] = safety.one_line(why)[:200]
    with _hold_interrupts():
        log.set_auto(conn, run_id, record)
    awake.drop(run_id)  # row 10: no door opens on a closed night
    receipt.mark(out, code="tier_4", command=True)
    out(f"Refused: {safety.one_line(why)}: tier 4, so nothing was changed and the night is closed until the owner's next "
        "--on.")
    return 2


EVENING_REUSE_SECONDS = 30 * 60  # [my call] --on reuses the dry run's Test of the same head and command this long


def _evening(conn, name, plan_row, record, k0, deps, *, reuse=False):
    """MCP brief 3, row 4: the evening check's document (router/evening.py) for the steps a run covers from `k0`:
    the project's tests at its head (the router's sandbox, as `sr project test`; `reuse`: the last kept result of the same
    head and command from the last 30 minutes, so `--on` right after the dry run doesn't run them again), the steps naming
    a tier-4 path, the next step's unmet need with the accounts and decisions, and each builder agent's keychain check."""
    run_folder = DB_PATH.parent / runs.FOLDER_NAME
    secrets = _secrets(deps.config)
    record_now, refused, tail = None, None, ""
    try:
        folder, words, repo = projtest.check(name, router_root=ROOT)
        last = projtest.last(name, run_folder=run_folder) if reuse else None
        fresh = (last is not None and last.get("head") == repo.head and last.get("command") == list(words)
                 and time.time() - _iso_seconds(last.get("when")) <= EVENING_REUSE_SECONDS)
        if not fresh:
            projtest.run(name, run_folder=run_folder, secrets=[*secrets, *projtest.project_secrets(folder)],
                         router_root=ROOT)
        record_now = last if fresh else projtest.last(name, run_folder=run_folder)  # the kept one, with its output
        out_text = projtest.output_of(record_now, run_folder=run_folder, name=name) or ""
        tail = "\n".join(out_text.splitlines()[-20:])
    except (projtest.Refused, projtest.Unknown) as e:
        refused = safety.one_line(str(e))
    tests = evening_mod.tests_outcome(record_now, tail, refused)
    plan_record = plan_mod.record_of(plan_row)
    steps = plan_mod.steps_of(plan_record)
    covered = [(k, s.get("text"), s.get("done_when")) for k, s in enumerate(steps, 1) if k0 is not None and k >= k0]
    needs = plan_mod.needs_view(plan_record, name)
    needs = [n for n in needs if k0 is None or not n.get("step") or n.get("step") >= k0]
    unmet = plan_mod.unmet_need(plan_record, name, k0) if k0 is not None else None
    loaded = deps.presets.presets if deps.presets is not None else {}
    teams_used = [steps[k - 1].get("team") or "route" for k, _t, _d in covered]
    agents = evening_mod.builders(teams_used, {n: presets_mod.project_shape(pr) for n, pr in loaded.items()})
    versions = _installed_versions()
    rows = evening_mod.keychain(agents, passed=lambda key, version: search.ready(PROBE_STATE, version, key),
                                versions=versions, journal=canaries_mod.KEYCHAIN_JOURNAL)
    return evening_mod.check(tests=tests, steps=covered, needs=needs, unmet=unmet, keychain_rows=rows,
                             battery=awake.on_battery(),  # row 10
                             remote=evening_mod.remote_control())  # MCP cleanup, row 4 (C9)


def _iso_seconds(value):
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _auto_status(conn, name, out):
    run = _auto_run_row(conn, name)
    if run is None:
        run = next((r for r in log.project_tasks(conn, name) if _mode(r) == auto.MODE), None)
    found = _project_auto(conn, name)
    if run is None:
        out(f"Auto on {name}: no run yet" + (f" (the switch is hidden: {found['why']})" if found.get("why") else ""))
    else:
        out(f"Auto on {name}: #{run['n']} {run['task_id']} · {auto.words(run, log.auto_of(run) or {})}")
    receipt.deliver(out, {"api_version": jsonview.API_VERSION, "auto": auto.view(conn, run) if run is not None else None,
                          "project": found})
    return 0


def _auto_off(conn, name, out):
    """`sr auto <project> --off` (decision 1): the running run stops after the step in progress, never mid-call; the loop
    reads the request before each step."""
    run = _auto_run_row(conn, name)
    record = log.auto_of(run) if run is not None else None
    if run is None or auto.run_state(run, record or {}) != "running":
        receipt.mark(out, code=auto.REFUSED, command=True)
        out(f"Refused: no run is running on {name}. Nothing was changed.")
        return 2
    receipt.mark(out, task_id=run["task_id"])
    with _hold_interrupts():
        log.set_auto(conn, run["task_id"], {**record, "off_requested": True})
    out(f"Auto off: run #{run['n']} stops after the step in progress.")
    return 0


def cmd_plan_stop_here(ref, words, *, conn, out=print):
    """`sr plan --stop-here <plan task>:<k> on|off` (brief 34, decision 6): the mark on the plan's record in the log, never in
    docs/PLAN.md, so nothing is committed. A run stops before a marked step; a mark an `--on` passes stays passed."""
    words = [w for w in (words or []) if w]
    m = plan_mod.STEP_REF.match(str(ref or ""))
    if not m or len(words) != 1 or words[0] not in ("on", "off"):
        receipt.mark(out, code="usage", command=True)
        out("Refused: sr plan --stop-here <plan task>:<step> on|off. Nothing was changed.")
        return 2
    row, missing, _ = log.find_task(conn, m.group(1).lstrip("#"))
    if row is None or not plan_mod.is_plan(row):
        receipt.mark(out, code="bad_step", command=True)
        out(f"Refused: {safety.one_line(missing) if row is None else f'#{row['n']} is not a plan task'}. Nothing was changed.")
        return 2
    try:
        marks = plan_mod.stop_here(conn, row, int(m.group(2)), words[0] == "on")
    except ValueError as e:
        receipt.mark(out, code="bad_step", command=True)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    receipt.mark(out, task_id=row["task_id"])
    receipt.attach(out, stop_here=marks)
    out(f"Stop here {words[0]} for step {int(m.group(2))} of plan #{row['n']}: Auto stops before "
        f"{'steps ' + ', '.join(str(k) for k in marks) if marks else 'no step'}. Nothing is committed.")
    return 0


def _auto_run(conn, run_id, deps, secrets, out, *, environ, settings_paths, label, source, files_ready):
    """The run's process (decision 5): step to step until a stop, under the run's own hold."""
    with runs.held(conn, run_id) as ok:
        if not ok:
            out(f"Run {run_id} is running in another window; it goes on there.")
            return 1
        awake.drop(run_id)  # MCP brief 3, row 10: an after-stop hold ends once the run works again
        working = awake.hold(pid=os.getpid())  # the Mac stays awake while this process runs the run
        try:
            return _auto_loop(conn, run_id, deps, secrets, out, environ=environ, settings_paths=settings_paths,
                              label=label, source=source, files_ready=files_ready)
        except KeyboardInterrupt:  # outside a step's own command: the step in progress reads as stopped
            record = auto.stale_running_stopped(log.auto_of(log.get_task(conn, run_id)) or {})
            with _hold_interrupts():
                log.set_auto(conn, run_id, record)
            return _auto_stop(conn, run_id, "cancelled", "Ctrl+C", step=auto.next_open(record), out=out, code=130)
        except Exception as e:  # Cleanup 1 (2.0, #162): a crash never leaves the row queued and its step running for good
            return _auto_crashed(conn, run_id, e, out)
        finally:
            awake.release(working)


def _auto_crashed(conn, run_id, error, out):
    """Any other exception out of the run's loop: the run stops as any stop does, waiting in Needs you with its copy kept,
    the reason the error's type only (`_describe`, never its text). The step in progress reads as stopped. Its row is named
    on the record when it got that far, so `--on` handles it as a stopped step's (`_auto_step_again`: resume, or closed and
    the copy put back); with no row the attempt is given back, as a refused intake's is, and nothing else is read."""
    record = log.auto_of(log.get_task(conn, run_id)) or {}
    k = next((s["k"] for s in record.get("steps") or () if s.get("state") == "running"), None)
    if k is not None:
        entry = auto.step_entry(record, k)
        known = {s.get("task_id") for s in record.get("steps") or ()}
        row = next((r for r in reversed(log.pieces_of(conn, run_id))
                    if r["status"] in ("queued", "sent", "returned") and r["task_id"] not in known), None)
        if row is not None:
            entry["task_id"] = row["task_id"]
        else:
            entry.update(task_id=None, attempt=max(int(entry.get("attempt") or 1) - 1, 0))
    record = auto.stale_running_stopped(record)
    with _hold_interrupts():
        log.set_auto(conn, run_id, record)
    receipt.mark(out, task_id=run_id, code="internal_error", command=True)
    where = f"step {k}" if k is not None else "the run"
    return _auto_stop(conn, run_id, "stopped", f"{where} crashed ({_describe(error)})", step=auto.next_open(record) or k,
                      out=out, code=1)


def _auto_hooks(environ):
    """MCP brief 3 (section 10): (step fail, auto stop), each None when unset; AutoError on the real log or a bad value."""
    return (auto.hook_step_fail(environ, DB_PATH, root=ROOT, is_real_log=plan_limit.is_real_log),
            auto.hook_auto_stop(environ, DB_PATH, root=ROOT, is_real_log=plan_limit.is_real_log))


def _auto_loop(conn, run_id, deps, secrets, out, *, environ, settings_paths, label, source, files_ready):
    run = log.get_task(conn, run_id)
    name = log.project_of(run)
    try:
        _fail_hook, stop_hook = _auto_hooks(environ)
    except auto.AutoError as e:  # a door's process carrying a hook onto the real log: nothing runs
        return _auto_stop(conn, run_id, "refused", safety.one_line(e)[:200], step=auto.next_open(log.auto_of(run) or {}),
                          out=out)
    while True:
        run = log.get_task(conn, run_id)
        record = log.auto_of(run) or {}
        plan_row = log.get_task(conn, record.get("plan"))
        plan_record = plan_mod.record_of(plan_row)
        total = len(plan_mod.steps_of(plan_record))
        k = auto.next_open(record)
        if k is None:
            return _auto_finish(conn, run_id, plan_row, out)
        if record.get("off_requested"):  # decision 1: --off, after the step in progress, never mid-call
            return _auto_stop(conn, run_id, "off", "the switch was turned off", step=k, out=out)
        if auto.mark_blocks(record, plan_record, k):  # decision 6
            return _auto_stop(conn, run_id, "stop_here", f"stop here before step {k}", step=k, out=out)
        if spec_mod.folder_hash(projects.folder_of(name)) != record.get("spec_hash"):  # brief 33.2 (decision 7.2)
            return _auto_stop(conn, run_id, auto.SPEC_CHANGED, auto.SPEC_STOP_WHY, step=k, out=out)
        used = auto.used_calls(conn, run_id)
        record["used"] = used
        _auto_save(conn, run_id, record)
        if auto.over_budget(record, used):  # decision 7: before each step and each retry
            return _auto_stop(conn, run_id, "budget", f"the budget is reached: {auto.budget_words(record, used)} used",
                              step=k, out=out)
        need = plan_mod.unmet_need(plan_record, name, k)
        if need is not None:  # decision 4: never a step with an unmet need
            return _auto_stop(conn, run_id, "need", need["words"], step=k, out=out)
        if stop_hook is not None and stop_hook[1] == k:  # section 10: the injected stop, no model call
            return _auto_stop(conn, run_id, stop_hook[0], f"{auto.INJECTED_WHY}: {stop_hook[0]} before step {k} "
                              f"({auto.AUTO_STOP_ENV}, test-only)", step=k, out=out)
        claude = deps.available("claude") if getattr(deps, "available", None) is not None else None
        ok, why = teams.split_ready(claude) if claude is not None else (True, None)
        if not ok:
            return _auto_stop(conn, run_id, "unavailable", f"Claude isn't available: {why}", step=k, out=out)
        entry = auto.step_entry(record, k)
        if entry.get("state") == "stopped" and entry.get("task_id"):  # decision 4: the step it stopped on
            row, code, how = _auto_step_again(conn, run, k, entry, deps, out, environ=environ, settings_paths=settings_paths)
            if how != "again":
                found = _auto_outcome(conn, run_id, k, row, code, start=f"step-{k}-{entry.get('attempt') or 1}-start",
                                      deps=deps, out=out)
                if found is not None:
                    return found
                continue
            entry["state"] = "open"
            with _hold_interrupts():
                log.set_auto(conn, run_id, record)
        attempt = int(entry.get("attempt") or 0) + 1
        start = f"step-{k}-{attempt}-start"
        try:
            copies.snapshot(run_id, start)  # decision 2: the copy as each step starts
        except (copies.CopyError, OSError) as e:
            return _auto_stop(conn, run_id, "copy", f"the copy could not be snapshotted: {safety.one_line(str(e))[:120]}",
                              step=k, out=out)
        entry.update(state="running", attempt=attempt)
        _auto_save(conn, run_id, record)
        step_def = plan_mod.steps_of(plan_record)[k - 1]
        out(f"Auto: step {k} of {total}{' (the retry)' if attempt > 1 else ''} · {step_def.get('team') or 'route'}: "
            f"{safety.one_line(step_def.get('text') or '')[:120]}")
        row, code = _auto_step(conn, run, plan_row, k, step_def, start, deps, out, environ=environ,
                               settings_paths=settings_paths, label=label, source=source, files_ready=files_ready)
        found = _auto_outcome(conn, run_id, k, row, code, start=start, deps=deps, out=out)
        if found is not None:
            return found


def _auto_save(conn, run_id, record):
    """The record written with an `--off` that came in since it was read (`_auto_off` writes only that key), so a request
    that lands between the loop's read and its write is never lost."""
    stored = log.auto_of(log.get_task(conn, run_id)) or {}
    if stored.get("off_requested"):
        record["off_requested"] = True
    with _hold_interrupts():
        log.set_auto(conn, run_id, record)


def _auto_stuck_words(k, n, text):
    """Lift brief 1, row 2 (2.60, Limits): "step 3 (#12) stuck: no output for 10 minutes"."""
    return f"step {k} (#{n}) {text or 'stuck'}"


def _auto_limit_words(k, n, text):
    """Lift brief 3, row 4: "step 2 (#14) stopped: 4 sub-agents, your limit is 3"."""
    said = (text or "Stopped at the sub-agent limit")
    return f"step {k} (#{n}) {said[0].lower()}{said[1:]}"


def _auto_outcome(conn, run_id, k, row, code, *, start, deps, out):
    """What the step's row says now, on the run's record (decisions 3 and 4): None when the run goes on to the next
    step, else the exit code of the stop."""
    record = log.auto_of(log.get_task(conn, run_id)) or {}
    entry = auto.step_entry(record, k)
    if row is None:  # refused at intake: nothing was written for the step, so the attempt is given back
        entry.update(state="open", attempt=max(int(entry.get("attempt") or 1) - 1, 0))
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        return _auto_stop(conn, run_id, "refused", f"step {k} was refused at intake (exit {code})", step=k, out=out)
    row = log.get_task(conn, row["task_id"])
    calls = log.calls_for(conn, row["task_id"])
    found = jsonview.state_of(conn, row, calls, getattr(deps, "presets", None))
    entry.update(task_id=row["task_id"], calls=sum(1 for c in calls if c["agent"] in auto.COUNTED_AGENTS),
                 outcome=found.outcome)
    if code == 130:  # Ctrl+C during the step: its row is as the command left it
        entry["state"] = "stopped"
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        return _auto_stop(conn, run_id, "cancelled", f"step {k} (#{row['n']}) was interrupted (Ctrl+C)", step=k, out=out,
                          code=130)
    if found.outcome in ("passed", "fixed"):
        entry["state"] = "done"
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        _auto_tick(conn, run_id, log.get_task(conn, record.get("plan")))
        out(f"Auto: step {k} {found.outcome} (#{row['n']}); {auto.budget_words(record, auto.used_calls(conn, run_id))} used.")
        return None
    if found.outcome == "unchecked":  # decision 4: the owner decides
        entry["state"] = "done"
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        _auto_tick(conn, run_id, log.get_task(conn, record.get("plan")))
        return _auto_stop(conn, run_id, "unchecked", f"step {k} (#{row['n']}) was delivered unchecked", step=k, out=out)
    if found.outcome == "failed_check":
        if int(entry.get("attempt") or 1) == 1:  # decision 3: one retry, from the step's starting snapshot
            copies.restore(run_id, start)
            entry["state"] = "retried"
            with _hold_interrupts():
                log.set_auto(conn, run_id, record)
            out(f"Auto: step {k} (#{row['n']}) failed its check twice; the copy is back at {start} and the step goes once more.")
            return None
        entry["state"] = "failed"
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        return _auto_stop(conn, run_id, "failed", f"step {k} (#{row['n']}) failed its check twice, on its retry too",
                          step=k, out=out)
    if found.outcome == "blocked":
        entry["state"] = "failed"
        with _hold_interrupts():
            log.set_auto(conn, run_id, record)
        return _auto_stop(conn, run_id, "blocked", f"step {k} (#{row['n']}) is blocked: {checking_blocked(row)}",
                          step=k, out=out)
    entry["state"] = "stopped"
    with _hold_interrupts():
        log.set_auto(conn, run_id, record)
    if found.outcome == "cancelled":
        return _auto_stop(conn, run_id, "cancelled", f"step {k} (#{row['n']}) was cancelled", step=k, out=out)
    if found.outcome == callrun.STUCK:  # lift brief 1, row 2: Auto stops; --on resumes the step as Resume allows
        said = next((c["text"] for c in reversed(calls) if c["reason_code"] == callrun.STUCK), None)
        return _auto_stop(conn, run_id, "stuck", _auto_stuck_words(k, row["n"], said), step=k, out=out)
    if found.outcome == state.SUBAGENT_LIMIT:  # lift brief 3, row 4: Auto stops; --on resumes the step as Resume allows
        said = next((c["text"] for c in reversed(calls) if c["reason_code"] == state.SUBAGENT_LIMIT), None)
        return _auto_stop(conn, run_id, "subagent_limit", _auto_limit_words(k, row["n"], said), step=k, out=out)
    if found.waiting_on == "needs_label":
        return _auto_stop(conn, run_id, "label", f"step {k} (#{row['n']}) waits for your label", step=k, out=out)
    if found.waiting_on:
        return _auto_stop(conn, run_id, "stopped", f"step {k} (#{row['n']}) is waiting on {found.waiting_on}", step=k, out=out)
    return _auto_stop(conn, run_id, "stopped", f"step {k} (#{row['n']}) stopped: {found.outcome or 'ended'}", step=k, out=out)


ENDED_OUTCOMES = ("passed", "fixed", "unchecked", "failed_check", "blocked")


def _auto_step_again(conn, run, k, entry, deps, out, *, environ, settings_paths):
    """Decision 4, going on from the step the run stopped on: (its row, the exit code, how). `resumed`: the step was
    resumed as Resume allows, in the same copy, by `sr resume`'s own path; `as-is`: it ended since (a resume by hand, a
    check that came in), read as it stands; `again`: it can't be resumed, so an open row of it is cancelled, the copy is
    put back at the attempt's start, and the loop starts the step again as a new attempt."""
    row = log.get_task(conn, entry["task_id"])
    if row is None:
        return None, 0, "again"
    calls = log.calls_for(conn, row["task_id"])
    found = jsonview.state_of(conn, row, calls, getattr(deps, "presets", None))
    preset = None
    if _mode(row) in log.CHAINED_MODES:
        preset, _ = presets.for_task(row, getattr(deps, "presets", None))
    plan = resume.decide(row, calls, live=deps.live, preset=preset)
    if plan.ok:
        out(f"Auto: step {k} (#{row['n']}) goes on where it stopped (Resume, {plan.substitute}).")
        step_out = receipt.Receipt()
        code = cmd_resume([row["task_id"]], conn=conn, config=deps.config, roster=deps.roster, loaded=deps.presets,
                          environ=environ, settings_paths=settings_paths, post=deps.post, worker=deps.worker,
                          chatgpt=deps.chatgpt, codex_login=deps.codex_login, fetch=deps.fetch, close=deps.close,
                          sleep=deps.sleep, clock=deps.clock, wait=True, claude_ready=deps.claude_ready,
                          hindsight=deps.hindsight, cursor=deps.cursor, cursor_ready=deps.cursor_ready,
                          available=deps.available, chatgpt_ready=deps.chatgpt_ready, out=step_out)
        for line in step_out.lines:
            out(f"  {line}")
        return log.get_task(conn, row["task_id"]), code, "resumed"
    if found.outcome in ENDED_OUTCOMES:
        out(f"Auto: step {k} (#{row['n']}) ended since the stop ({found.outcome}); read as it stands.")
        return row, 0, "as-is"
    if row["status"] in ("queued", "sent", "returned"):  # an open row of the step: Auto never asks, so it is closed
        with _hold_interrupts():
            log.set_cancelled(conn, row["task_id"], allowed_from=("queued", "sent", "returned"))
            conn.execute("UPDATE tasks SET check_note = ? WHERE task_id = ?",
                         (f"cancelled: Auto started step {k} again", row["task_id"]))
            conn.commit()
    start = f"step-{k}-{entry.get('attempt') or 1}-start"
    if copies.has_snapshot(run["task_id"], start):
        copies.restore(run["task_id"], start)
    out(f"Auto: step {k} (#{row['n']}) can't be resumed ({safety.one_line(plan.reason).rstrip('.')}); the copy is back at "
        f"{start} and the step starts again.")
    return None, 0, "again"


def checking_blocked(row):
    return str(row["check_note"] or "").split("; ")[0].removeprefix("blocked: ") or "what it needed wasn't given"


def _auto_step(conn, run, plan_row, k, step_def, start, deps, out, *, environ, settings_paths, label, source, files_ready):
    """One step as a task of its team, as Build step k sends it (decision 2): the same command, `--step`, `--project`, the
    same prompts; the run as its parent, its copy and snapshot. (the step row or None, the command's exit code)."""
    name = log.project_of(run)
    team = step_def.get("team") or "route"
    fail_hook = _auto_hooks(environ)[0]
    if fail_hook is not None and fail_hook[0] == k:  # section 10: the injected failed try, no model call
        return _auto_step_injected(conn, run, plan_row, k, step_def, start, fail_hook[1], source, out)
    step_out = receipt.Receipt()
    common = dict(conn=conn, config=deps.config, roster=deps.roster, environ=environ, settings_paths=settings_paths,
                  post=deps.post, worker=deps.worker, chatgpt=deps.chatgpt, codex_login=deps.codex_login, cursor=deps.cursor,
                  cursor_ready=deps.cursor_ready, fetch=deps.fetch, close=deps.close, sleep=deps.sleep, clock=deps.clock,
                  wait=True, source=source, claude_ready=deps.claude_ready, hindsight=deps.hindsight,
                  available=deps.available, chatgpt_ready=deps.chatgpt_ready, files_ready=files_ready, project=name,
                  step_ref=f"{plan_row['task_id']}:{k}", auto_run=run["task_id"], auto_start=start, out=step_out)
    text = step_def.get("text") or ""
    night = night_mod.of(log.auto_of(run))
    if night is not None:  # MCP brief 3, row 6: a step's words changed tonight, for this run only
        text = night_mod.step_words(night, plan_mod.record_of(plan_row), k)["text"] or text
    if team == "route":
        code = cmd_route(text, label=label, **common)
    else:
        code = cmd_relay(team, text, loaded=deps.presets, **common)
    for line in step_out.lines:
        out(f"  {line}")
    row = log.get_task(conn, step_out.task_id) if step_out.task_id else None
    return row, code


def _auto_step_injected(conn, run, plan_row, k, step_def, start, plant, source, out):
    """MCP brief 3 (section 10), `SR_INJECT_STEP_FAIL=<k>`: step k's attempt ends failed_check with no model call and
    no Jev call. Its row is a routed step of the run (Claude its doer, ChatGPT its checker, as Build step k's default),
    marked injected in its route reason; the plant's bytes are written into the run's copy, so the failed try is real
    files. Test-only: the hook is refused on the real log before anything runs."""
    run_id, name = run["task_id"], log.project_of(run)
    task_id = ids.new_task_id()
    text = step_def.get("text") or f"step {k}"
    with _hold_interrupts():
        log.add_task(conn, task_id, text, source, {"status": "not_asked", "tokens": 0}, project=name, parent=run_id,
                     owner_label=True, plan_step={"plan": plan_row["task_id"], "step": k})
        log.set_route(conn, task_id, agents=("claude", "chatgpt"), agent="claude", skill="code", skill_source="owner",
                      route_reason=f"{auto.INJECTED_WHY}: {auto.STEP_FAIL_ENV}={k} (test-only, no model call)",
                      checker="chatgpt", check_state="pending")
    _auto_file_mode(conn, task_id, run_id, start, "claude", out)
    folder = copies.folder_of(run_id)
    for rel, body in sorted(plant.items()):
        target = (folder / rel).resolve()
        if not str(target).startswith(str(folder.resolve()) + os.sep) or any(
                p.is_symlink() for p in [folder / rel, *(folder / rel).parents] if str(p).startswith(str(folder))):
            continue  # the hook's own path rule refused these already; never write outside the copy
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    with _hold_interrupts():
        log.set_done(conn, task_id, f"{auto.INJECTED_WHY}: a failed try ({auto.STEP_FAIL_ENV}, no model call)",
                     check_state="failed")
    out(f"  Auto: step {k}'s try is injected ({auto.STEP_FAIL_ENV}): it fails its check with no model call.")
    return log.get_task(conn, task_id), 0


def _auto_ticks(conn, run_id, plan_row):
    """The plan's ticks as the run sees them: the landed ones, plus the run's passed steps."""
    found = plan_mod.ticks(conn, plan_row)
    for k, row in (_run_passed(conn, run_id) or {}).items():
        found.setdefault(k, row)
    return found


def _auto_tick(conn, run_id, plan_row):
    """Decision 2: a passed step's tick goes into the copy's docs/PLAN.md, never committed mid-run."""
    changes = night_mod.step_changes(night_mod.of(log.auto_of(log.get_task(conn, run_id))), plan_mod.record_of(plan_row))
    text = plan_mod.render(plan_mod.record_of(plan_row), n=plan_row["n"], date=plan_mod.date_of(plan_row),
                           ticks=plan_mod.tick_numbers(_auto_ticks(conn, run_id, plan_row)), changes=changes)
    folder = copies.folder_of(run_id)
    docs = folder / plan_mod.FOLDER
    if docs.is_symlink():
        docs.unlink()
    docs.mkdir(exist_ok=True)
    target = docs / "PLAN.md"
    if target.is_symlink():
        target.unlink()
    target.write_text(text, encoding="utf-8")


def _auto_stop(conn, run_id, stop, why, *, step=None, out=print, code=4):
    """Decision 4: the run stops, waiting in Needs you with why; its copy is kept."""
    run = log.get_task(conn, run_id)
    record = auto.with_stop({**(log.auto_of(run) or {}), "used": auto.used_calls(conn, run_id)}, stop, why, step=step)
    with _hold_interrupts():
        log.set_auto(conn, run_id, record)
        if run["status"] in ("queued", "sent"):
            if run["status"] == "sent":
                conn.execute("UPDATE tasks SET status = 'queued' WHERE task_id = ?", (run_id,))
            log.set_returned(conn, run_id, f"returned: {safety.one_line(why)[:200]}",
                             reason_code=auto.BUDGET if stop == "budget" else None)
        _auto_note(conn, run_id, f"{auto.STOP_NOTE}{safety.one_line(why)[:200]}")
    _awake_after_stop(conn, run_id)
    if stop == "budget":
        receipt.mark(out, code=auto.BUDGET, command=True)
    out(f"Auto stopped: {why}. The run keeps its copy; sr auto {log.project_of(run)} --on goes on from here"
        + (" once that is fixed" if stop in ("need", "unavailable", "failed", "blocked") else "") + ".")
    return code


def _awake_after_stop(conn, run_id):
    """MCP brief 3, row 10: after a night run's stop a door may open, the Mac stays awake `night_awake_minutes` so the
    main agent can fix; after any other stop nothing is held, so the Mac sleeps."""
    run = log.get_task(conn, run_id)
    record = log.auto_of(run) or {}
    if night_mod.of(record) is not None and night_mod.door_may_open(run, record, project=log.project_of(run)):
        awake.hold_after_stop(run_id, settings.night_setting("night_awake_minutes")[0])
    else:
        awake.drop(run_id)


def _auto_finish(conn, run_id, plan_row, out):
    """Decision 8: at the plan's end the router writes docs/PLAN.md in the copy with every passed step ticked, reads the
    whole change against the base, and the run waits to land."""
    run = log.get_task(conn, run_id)
    _auto_tick(conn, run_id, plan_row)
    found = filecalls.after_build(conn, run, "end")
    with _hold_interrupts():
        log.set_auto(conn, run_id, {**(log.auto_of(run) or {}), "used": auto.used_calls(conn, run_id)})
        log.update_project_files(conn, run_id, state="waiting")
        log.set_done(conn, run_id, "Auto finished: every step passed; the run waits to land.", check_state="passed")
        _auto_note(conn, run_id, auto.FINISHED_NOTE)
        # Cleanup 2, row 8: an earlier stop's words go, so Details stops printing them; Land the run so far keeps them, as that run did stop
        conn.execute("UPDATE tasks SET route_reason = NULL WHERE task_id = ?", (run_id,))
        conn.commit()
    out(f"Auto finished: every step of plan #{plan_row['n']} passed. {filecalls.change_words(log.project_files_of(log.get_task(conn, run_id)))}. "
        f"Land run: sr land {run['n']} puts the whole change in the folder as one commit; sr discard {run['n']} drops it.")
    return 0


def _auto_process_ended(conn, row, pid, out):
    """Decision 5: a run whose process ended is a stopped run; its step in progress is handled as its own row."""
    record = log.auto_of(row) or {}
    for step in record.get("steps") or ():
        if step.get("state") == "running":
            step["state"] = "stopped"
    with _hold_interrupts():
        log.set_auto(conn, row["task_id"], record)
    _auto_stop(conn, row["task_id"], "stopped", f"the process ended (pid {pid})", step=auto.next_open(record), out=out)


def _auto_land_so_far(conn, row, out):
    """Decision 8: a stopped run lands as it stands: the copy as it was at the starting snapshot of the step it stopped on,
    so only the steps it passed land, with their ticks. None once the run waits to land; an exit code when refused."""
    record = log.auto_of(row) or {}
    state = auto.run_state(row, record)
    if state == "finished":
        return None
    if state != "stopped":
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is {state}; a run lands once it is finished or stopped. Nothing was changed.")
        return 2
    stop = record.get("stop") or {}
    k = stop.get("step")
    entry = auto.step_entry(record, k) if k else None
    copies.snapshot(row["task_id"], SO_FAR_BEFORE)  # put back if the land is refused after this
    put_back = False
    if entry is not None and entry.get("attempt") and entry.get("state") != "done":
        start = f"step-{k}-{entry['attempt']}-start"
        if copies.has_snapshot(row["task_id"], start):
            copies.restore(row["task_id"], start)
            put_back = True
    plan_row = log.get_task(conn, record.get("plan"))
    if plan_row is not None:
        _auto_tick(conn, row["task_id"], plan_row)
    found = filecalls.after_build(conn, row, "so-far")
    with _hold_interrupts():
        log.reopen_run(conn, row["task_id"], run=runs.me())
        log.update_project_files(conn, row["task_id"], state="waiting")
        log.set_done(conn, row["task_id"], "Auto: landed so far (the steps it passed).", check_state="passed")
        _auto_note(conn, row["task_id"], auto.FINISHED_NOTE)
    change = filecalls.change_words(log.project_files_of(log.get_task(conn, row["task_id"])))
    if put_back:
        out(f"Land the run so far: the copy is back at the start of step {k}; {change}.")
    else:
        out(auto.so_far_words(record, change))
    return None


SO_FAR_BEFORE = "before-so-far"
BEFORE_STEP_KEY = "before_step"  # the run record's note of a land up to before step k, so a refused land is put back


def _auto_land_before_step(conn, row, k, out):
    """MCP brief 3, row 9 (A3): a finished or stopped run lands up to before step k: the copy at step k's own first
    start snapshot (`step-<k>-1-start`, as step k − 1 left it), `before-so-far` taken first; steps 1 to k − 1 land ticked,
    k on stay open. Refused (nothing changed) for k = 1, past the last step, or a step before k that didn't pass. A land
    refused after this puts the run back as it was (`_so_far_back`)."""
    record = log.auto_of(row) or {}
    problem = auto.before_step_problem(conn, row, k, record)
    if problem:
        receipt.mark(out, code="wrong_state")
        out(f"Refused: {safety.one_line(problem)}. Nothing was changed.")
        return 2
    copies.snapshot(row["task_id"], SO_FAR_BEFORE)  # put back if the land is refused after this
    kept = _copy.deepcopy(record)
    target = auto.before_step_snapshot(row["task_id"], k)
    if target is not None:
        copies.restore(row["task_id"], target)
    for entry in record.get("steps") or ():
        if entry["k"] >= k and entry.get("state") == "done":
            entry["state"] = "open"  # not landing tonight: open again, never ticked
    record[BEFORE_STEP_KEY] = {"k": k, "record": kept}
    with _hold_interrupts():
        log.set_auto(conn, row["task_id"], record)
    plan_row = log.get_task(conn, record.get("plan"))
    if plan_row is not None:
        _auto_tick(conn, row["task_id"], plan_row)
    filecalls.after_build(conn, row, "before-step")
    with _hold_interrupts():
        if row["status"] == "returned":
            log.reopen_run(conn, row["task_id"], run=runs.me())
            log.set_done(conn, row["task_id"], f"Auto: landed up to before step {k}.", check_state="passed")
        log.update_project_files(conn, row["task_id"], state="waiting")
        _auto_note(conn, row["task_id"], auto.FINISHED_NOTE)
    change = filecalls.change_words(log.project_files_of(log.get_task(conn, row["task_id"])))
    out(f"Land up to before step {k}: the copy is as step {k - 1} left it; {change}.")
    return None


def _so_far_back(conn, row, so_far, out):
    """Brief 34 (decision 8): Land's refusals apply to "so far" too: after one, the run is stopped again as it was."""
    if not so_far:
        return
    _auto_unland_so_far(conn, log.get_task(conn, row["task_id"]))
    out(f"Run #{row['n']} is stopped again as it was, its copy as before; Land the run so far once that is fixed.")


def _auto_unland_so_far(conn, row):
    """A land refused after "so far" put the copy back and moved the run on: the run is stopped again as it was (its stop
    kept on the record), and the copy as it stood before."""
    record = log.auto_of(row) or {}
    if isinstance(record.get(BEFORE_STEP_KEY), dict):  # MCP brief 3, row 9: the record as it was before the land
        record = record[BEFORE_STEP_KEY]["record"]
        with _hold_interrupts():
            log.set_auto(conn, row["task_id"], record)
    stop = record.get("stop") or {}
    was_finished = not stop
    if copies.has_snapshot(row["task_id"], SO_FAR_BEFORE):
        copies.restore(row["task_id"], SO_FAR_BEFORE)
    if was_finished:  # a finished run put back: done and waiting to land, as it was
        filecalls.after_build(conn, log.get_task(conn, row["task_id"]), "put-back")
        with _hold_interrupts():
            log.update_project_files(conn, row["task_id"], state="waiting")
        return
    with _hold_interrupts():
        conn.execute("UPDATE tasks SET status = 'returned', check_state = NULL, result = NULL, pid = NULL, "
                     "run_started_at = NULL WHERE task_id = ?", (row["task_id"],))
        conn.commit()
        log.update_project_files(conn, row["task_id"], state="none")
        _auto_note(conn, row["task_id"], f"{auto.STOP_NOTE}{safety.one_line(stop.get('why') or 'it stopped')[:200]}")


def _auto_tests_words(conn, row):
    """Brief 33.2 (decision 16, 34's D2): a run's entry ends with one line summed from its passed steps' build and fix
    calls' test runs, each step judged by its last run (Land the run so far: the landed steps only); None for any other
    task, whose entry ends with its own row's tests line."""
    if _mode(row) != auto.MODE:
        return None
    return auto.tests_sum(auto.step_test_runs(conn, log.auto_of(row) or {}))


def _auto_entry(conn, row):
    """Decision 2: the run's one handoff entry, built from its steps' sections: each step's Produced line, the last
    step's Status and Next. Brief 33.2 (decision 16): the passed steps' rows alone (the ones the land puts in the
    folder; a stopped or failed attempt's section never describes what landed)."""
    passed = set(auto.passed_steps(log.auto_of(row) or {}).values())
    pieces = log.pieces_of(conn, row["task_id"])
    steps = []
    for s_ in pieces:  # MCP brief 3, row 9: a step a fix passed reads its last build's section (the fix has none)
        if s_["task_id"] not in passed:
            continue
        if (s_["mode"] or "") == auto.FIX_MODE:
            k = (log.plan_step_of(s_) or {}).get("step")
            built = [p_ for p_ in pieces if (p_["mode"] or "") != auto.FIX_MODE and (log.plan_step_of(p_) or {}).get("step") == k]
            steps.append(built[-1] if built else s_)
        else:
            steps.append(s_)
    sections = {}
    for step in steps:
        calls = log.calls_for(conn, step["task_id"])
        section = context.split_handoff(_delivered_text(step, calls) or "")[1]
        if section:
            sections[step["task_id"]] = context.raw_parts(section)
    return auto.run_entry(row, steps, sections, date=f"{_now():%Y-%m-%d}")


def _auto_plan_md(conn, row, verb):
    """Decision 8: the run's land commits docs/PLAN.md with its passed steps ticked, each naming its task; Undo writes it
    with those steps open."""
    record = log.auto_of(row) or {}
    plan_row = log.get_task(conn, record.get("plan"))
    folder = projects.folder_of(log.project_of(row))
    if plan_row is None or folder is None:
        return {}, None
    case, words = plan_mod.folder_case(folder, plan_mod.record_of(plan_row))
    note = plan_mod.note_of(case, words, kind=verb)
    if case in ("dirty", "link"):
        return {}, note
    if verb == "land":
        changes = night_mod.step_changes(night_mod.of(record), plan_mod.record_of(plan_row))  # MCP 3, row 9
        text = plan_mod.rendered(conn, plan_row, extra=_run_passed(conn, row["task_id"]) or {}, changes=changes)
    else:
        text = plan_mod.rendered(conn, plan_row, without=row["task_id"])
    return {plan_mod.FILE: text.encode("utf-8")}, note


def _auto_memory_store(conn, run_id, out, *, hindsight, secrets):
    """Decision 2: each step's memory is stored when the run lands (a discarded run stores none)."""
    if hindsight is None:
        return
    for step in log.pieces_of(conn, run_id):
        if (step["mode"] or "") == auto.FIX_MODE:  # MCP brief 3, row 9: a fix check's text is the router's, never stored
            continue
        calls = log.calls_for(conn, step["task_id"])
        found = memory.store(conn, step, calls, hindsight, secrets, as_step=True)
        if found is None:
            continue
        record, line = found
        log.add_memory_write(conn, step["task_id"], record)
        out(line)


def _model_choices(model_flags, effort_flags, agents_allowed, out):
    """Brief 33.3 (decision 4): the task's own choices from `--model <agent>=<model>` and `--effort <agent>=<level>`,
    checked before Jev, before any probe and before any row; refused with nothing written (`bad_model`, naming why, or
    `usage` for a doubled agent or a bad shape). {} without flags; False once refused."""
    if not model_flags and not effort_flags:
        return {}
    try:
        return models.choices_from_flags(list(model_flags or ()), list(effort_flags or ()), agents_allowed=agents_allowed,
                                         fable_on=models.local().fable_on)
    except models.ModelsError as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was logged or sent.")
        return False


def _route_models_allowed(agent):
    """On `sr route` any agent with a model choice may be named: the choice applies to whatever calls it makes."""
    return (True, None) if agent in models.AGENTS else (False, models.NO_CHOICE.get(agent, f"{agent} has no model choice"))


def _relay_models_allowed(preset, name):
    """On `sr relay` (and a plan) only an agent the preset's filled slots hold, or its checker."""
    held = set(presets.slot_map(preset).values()) | ({preset.check_agent} if preset.check_agent else set())
    held.discard(None)

    def allowed(agent):
        if agent in held:
            return True, None
        return False, f"{agent} makes no call on {name} (its agents are {', '.join(sorted(held))})"
    return allowed


def _split_models_allowed(agent):
    """On `sr split` the choice reaches the plan and the join (Claude) and the join's check (ChatGPT); the pieces use
    their teams' defaults."""
    if agent in (split.PLANNER, split.CHECKER):
        return True, None
    return False, (f"{agent} makes no call of the split's own (Claude plans and joins, ChatGPT checks the join); a piece "
                   "uses its team's defaults")


def _choice_for(task, agent, call_id, kind, stage, role, deps):
    """Brief 33.3 (decision 1): the model, effort and time limit of this call (router/models.py). A takeover's call
    (`<stopped>-takeover`) reads the layers without the task's own choice (decision 4: the substitute's own defaults)."""
    roster = getattr(deps, "roster", None)
    pins = {name: roster.model(name) for name in ("chatgpt", "cursor")} if roster is not None else {}
    return models.resolve(task, agent, kind=kind, stage=stage, role=role, pins=pins,
                          takeover=str(call_id).endswith(relay.TAKEOVER_SUFFIX))


def _cursor_model(choice):
    """Brief 33.3: Cursor's worker is bound to its pin (`_workers`); a task's own choice or a layer's default names another
    pinned Grok model for this call, and the pin itself needs no keyword."""
    return {"model": choice.model} if choice.model and choice.layer != "agent" else {}


def _credits_stop(task_id, out):
    """Decision 6: a call billed to usage credits stops its task, Fable turns off, and nothing is retried."""
    try:
        was, _ = models.set_fable(False, by=f"{models.CREDITS_TURNED_OFF}: {task_id}",
                                  lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
    except (models.ModelsError, OSError) as e:
        out(f"Fable could not be turned off: {safety.one_line(e)}")
        return
    out("Usage credits: this call was billed to usage credits, so the task stops and Fable is off"
        + (" (it was on)" if was else "") + "; nothing is retried. Check your account's usage page.")


def _from_limited(record, kind, call_id):
    """Brief 33 (decision 11): a Grok call carrying a from-block hands Grok an earlier result, so Relay's Grok rule holds
    it to the limit (never trimmed; the call fails past it), as a stage given an earlier stage's result is. A fix round
    and a re-ask stay exempt, as the rule says."""
    carried = (record or {}).get("from") or (record or {}).get("connectors")  # the connector brief (row 6): its block too
    return bool(carried) and kind not in ("fix", "reask") and not str(call_id).endswith(context.DO_REASK)


def _from_refusal(conn, from_ref, out):
    """Brief 33 (decision 8): the source row `--from` names, None without one, or False once refused (`bad_from`, with
    the reason), before Jev and before any row."""
    if from_ref is None:
        return None
    row, why = fromblock.refusal(conn, from_ref, _status_word)
    if row is None:
        receipt.mark(out, code="bad_from")
        out(f"Refused: --from: {why}. Nothing was logged or sent.")
        return False
    return row


def _step_refusal(conn, step_ref, project, files_ready, out, passed=None):
    """Brief 33.1 (decision 12): the step `--step <plan task>:<k>` names, {plan, step}; None without one; or False once
    refused (`bad_step`, with the reason), before Jev and before any row. `passed` (brief 34, decision 2): a run's passed
    steps, {k: row}, counted as done for its next step."""
    if step_ref is None:
        return None

    def file_mode():
        folder = projects.folder_of(project) if project else None
        if folder is None:
            return False, "no project"
        found = filemode.decide(folder, files_ready=files_ready or (
            lambda: (False, "Claude's file check can't be run by this command")))
        return found.on, found.why
    found, why = plan_mod.step_refusal(conn, step_ref, project, file_mode=file_mode, passed=passed)
    if found is None:
        receipt.mark(out, code="bad_step")
        out(f"Refused: --step: {why}. Nothing was logged or sent.")
        return False
    return found


def _idea_refusal(conn, idea_ref, project, out, floor=None):
    """Brief 33 (decision 16): the idea id `--idea` names, None without one, or False once refused (`bad_idea`), before
    Jev and before any row: not a number, no such idea, another project's, a task without that --project, or an idea that
    isn't open. A floor row answered by flag (`floor`) passes its own idea on, which it holds while it waits."""
    if idea_ref is None:
        return None
    text = str(idea_ref).strip()
    if not text.isdigit():
        why = f"an idea is its number from sr ideas <project>, not {safety.one_line(text)[:40]!r}"
    else:
        found = ideas.get(conn, int(text))
        held = (floor is not None and found is not None and found.state == ideas.SENT  # the floor row holds it
                and found.task["task_id"] == floor["task_id"])
        why = None if held and found.project == project else ideas.intake_refusal(conn, int(text), project)
    if why:
        receipt.mark(out, code="bad_idea")
        out(f"Refused: --idea: {why}. Nothing was logged or sent.")
        return False
    return int(text)


def _grok_from_return(conn, task_id, decision, secrets):
    """Brief 33 (decision 11): Grok would do a task built from an earlier result, and the block would push the doer's
    prompt past Grok's limit: the task comes back after the label, with both lengths (`too_long`), as a task with files
    comes back when its doer would be Grok. None when it fits."""
    task = {**dict(log.get_task(conn, task_id)), "agent": "grok", "skill": decision.skill}
    record = fromblock.for_call(conn, task, secrets)
    prompt = _plan_call(task, checking.Step("do"))[3]
    lengths = fromblock.grok_length(prompt, record) if record is not None else None
    if lengths is None:
        return None
    return routing.Decision("return", decision.skill, decision.skill_source, code="too_long",
                            reason=f"returned: too long for grok: {fromblock.grok_words(lengths, 'its prompt')}")


def _grok_from_refusal(preset, task, record):
    """Brief 33 (decision 11): on `sr relay`, the first stage Grok fills whose prompt the block would push past Grok's
    limit, in words with both lengths, or None. Measured on the stage's prompt with an empty earlier stage, the least it
    can be. A Grok check already passes the limit without the block and is skipped when the checker is chosen."""
    for stage in preset.stages:
        if stage.agent != "grok" or stage.is_check:
            continue
        alone = stage.input == "task"
        prompt = relay.prompt_for(stage.role, task, None if alone else "", task_alone=alone)
        lengths = fromblock.grok_length(prompt, record)
        if lengths is not None:
            return (f"the task is too long for grok in stage {stage.n} ({stage.role}): "
                    f"{fromblock.grok_words(lengths, 'its prompt')}. Put another agent in that stage, or build from a "
                    "shorter result.")
    return None


def _routing_table(available, roster, skill=None):
    """Brief 24 (decisions 3 and 4): what routing.decide reads for availability: the command's gate, its answers for the
    skill's candidates (best, interim, second, Claude, ChatGPT) checked side by side first; None without a gate (today's
    table: a live agent is available)."""
    if available is None:
        return None
    row = roster.skills.get(skill) if skill else None
    if row is not None:
        available.of(list(dict.fromkeys(routing.doers(row) + routing.checkers(row))))
    return available


def _skill_refusal(conn, roster, tag, skill, answers, clean):
    """Brief 22 (decision 2, Phase 0 choice 8): (reason_code, why) when `--skill` / `--answers` can't be taken, else the
    floor row `--answers` names (None without it). Before any row and before Jev."""
    if skill is None:
        return "usage", "--answers <n> goes with --skill <key>: your label for the floor row's task"
    if skill == routing.FOLLOW_UP:  # brief 29.1 (decision 24): the router's route, never a skill to pick
        return "usage", (f"{routing.FOLLOW_UP} is the router's route for a tagged task Jev isn't sure of, not a skill. "
                         f"Skills: {', '.join(roster.skill_order)}")
    if tag:
        return "flag_refused", f"--skill with an override prefix (@{tag}): the agent is already chosen"
    if skill not in roster.skills:
        if skill.lower() in ("none", "0", "none_of_these"):
            return "usage", "--skill takes a skill; a task none of them fits is closed with sr cancel <n>"
        return "usage", f"no skill {safety.one_line(skill)}. Skills: {', '.join(roster.skill_order)}"
    if answers is None:
        return None
    row, missing, code = log.find_task(conn, str(answers))
    if row is None:
        return code, safety.one_line(missing).rstrip(".")
    n = row["n"]
    if log.is_piece(row):
        return "wrong_state", f"#{n} is a piece: its split's approval labels it (sr split --go <split> --answer y --skill <k>=<key>)"
    if not (row["status"] == "returned" and row["reason_code"] in log.ANSWERABLE_CODES):  # brief 29.1 (decision 3): a
        return "wrong_state", (f"#{n} is not a Jev floor question waiting for its label, nor a task Jev labeled with a "  # not_routed
                               f"skill version 2 doesn't route (it is {_status_word(row)})")  # return is sent again too
    if row["answered_by"]:
        return "already_used", f"#{n} was answered already ({row['answered_by']})"
    if row["task"] != clean:
        return "bad_task", f"the text is not #{n}'s, byte for byte: --answers sends #{n}'s task again as it was"
    return row


def _set_route(conn, task_id, decision, roster):
    """Write a routing decision on a queued task: `route`'s, and a piece's at the approval (rules v2.18)."""
    log.set_route(conn, task_id, agents=roster.names, agent=decision.agent, route_reason=decision.reason,
                  skill=decision.skill, skill_source=decision.skill_source, checker=decision.checker,
                  check_state=decision.check_state, check_note=decision.check_note)


@_releases_its_runs
def cmd_relay(preset_name, task, *, conn, config, roster, loaded, environ, settings_paths, post, worker, chatgpt=None,
              codex_login=None, cursor=None, cursor_ready=None, fetch=None, close=None, sleep=None, clock=None, wait=False, source="cli", files=(),
              claude_ready=None, slots=(), project=None, chat=None, hindsight=None, available=None, chatgpt_ready=None,
              files_ready=None, from_ref=None, idea_ref=None, step_ref=None, model_flags=(), effort_flags=(), auto_run=None,
              auto_start=None, connector_names=(), out=print):
    """`sr relay <preset> "task"` (rules v2.13): run a preset's chain, then the usual check, or, on a
    preset whose last stage is the check, that stage's verdict (never both), or, on a preset with
    review stages (versus, rules v2.16), the candidates with their reviews, awaiting the owner's pick. Jev is never called. Refused before any log row: a file, no or unknown or bad preset, an override
    prefix, an empty task, a task starting with /. `loaded` is the checked config/presets.json.
    Waits like `route` (wait=True in a terminal); otherwise `sr check` continues the chain.
    `slots` are the `--<slot> <agent>` flags (rules v2.21), [(slot, agent)]: every refusal comes here, before any
    row or call; the row stores the whole slot map and names the filled preset's doer and checker."""
    if files:  # before anything else (build brief 5, hard limits)
        receipt.mark(out, code="flag_refused")
        out("Refused: a relay task carries no files (rules v2.12). Nothing was logged or sent.")
        return 2
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if _claude_refusal(available, out):  # brief 24 (decision 2)
        return 2
    kept_notes = _notes_at_intake(config, out)  # brief 30 (decision 4): read once, before any row
    if kept_notes is None:
        return 2
    if not preset_name:
        receipt.mark(out, code="bad_preset")
        out('Refused: name a preset: sr relay <preset> "task". `sr relay --list` prints them. Nothing was logged or sent.')
        return 2
    if preset_name in loaded.problems:
        receipt.mark(out, code="bad_preset")
        out(f"Refused: preset {preset_name} can't run:")
        for problem in loaded.problems[preset_name]:
            out(f"  - {problem}")
        out("Nothing was logged or sent.")
        return 2
    preset = loaded.presets.get(preset_name)
    if preset is None:
        receipt.mark(out, code="bad_preset")
        out(f"Refused: no preset {safety.one_line(preset_name)}. Presets: {', '.join(loaded.names)} (`sr relay --list`). "
            "Nothing was logged or sent.")
        return 2
    table = _relay_table(available, preset, slots)  # brief 24 (decision 8): the slots' agents, checked side by side
    flagged, refused = presets.slot_refusals(preset, slots, roster, table)
    if not refused:  # anything else a preset may not do, asked of the filled preset as of the file
        refused = presets.problems(flagged.name, presets.as_entry(flagged), roster, tuple(SENDERS), relay.CONTRACTS,
                                   roles=relay.ROLES, verdicts=relay.VERDICTS)
    if refused:
        receipt.mark(out, code="slot_refused")
        for reason in refused:
            out(f"Refused: {reason}")
        out("Nothing was logged or sent.")
        return 2
    fills = []
    if table is not None:  # brief 24 (decision 8): a slot whose default isn't available is filled, or the task refused
        filled, fills, why = presets.fill_unavailable(preset, slots, roster, table, send_paths=tuple(SENDERS),
                                                      contracts=relay.CONTRACTS, roles=relay.ROLES, verdicts=relay.VERDICTS)
        if filled is None:
            receipt.mark(out, code="slot_refused")
            out(f"Refused: {why}. Nothing was logged or sent.")
            return 2
        flagged = filled
    preset = presets.project_shape(flagged) if project is not None else flagged  # brief 29.1 (decision 8)
    tag, clean = routing.parse_override(task, roster.names)
    clean = safety.redact(clean, _secrets(config))  # brief 22 (decision 10): before the row
    if tag:
        receipt.mark(out, code="override_refused")
        out(f"Refused: an override prefix on a relay task is refused (@{tag}); the preset already names the agents. "
            "Nothing was logged or sent.")
        return 2
    if not clean.strip():
        receipt.mark(out, code="bad_task")
        out("Refused: the task is empty. Nothing was logged or sent.")
        return 2
    if clean.lstrip().startswith("/"):
        receipt.mark(out, code="bad_task")
        out("Refused: a task can't start with / (claude could read it as a slash command). Nothing was logged or sent.")
        return 2
    refused = _grok_vote_refusal(preset, clean) or _cursor_length_refusal(preset, clean)
    if refused:
        receipt.mark(out, code="too_long")
        out(f"Refused: {refused} Nothing was logged or sent.")
        return 2
    if project is not None:  # rules v2.25: research-build and redteam only; every refusal before any row
        if preset_name not in _project_presets(loaded):
            receipt.mark(out, code="tag_refused")
            out(f"Refused: --project is not allowed on {preset_name} ({' and '.join(_project_presets(loaded))} only). "
                "Nothing was logged or sent.")
            return 2
        refused = _project_refusal(conn, project, open_rule=auto_run is None)  # brief 34: the run holds the project
        if refused:
            receipt.mark(out, code=refused[0])
            out(f"Refused: {refused[1]}. Nothing was logged or sent.")
            return 2
        refused = _build_slot_refusal(preset, project)  # brief 28 (decision 3): only Claude changes project files
        if refused:
            receipt.mark(out, code="slot_refused")
            out(f"Refused: {refused}. Nothing was logged or sent.")
            return 2
        refused = _versus_project_refusal(preset, project, clean, _secrets(config))  # brief 29.1 (decision 9)
        if refused:
            receipt.mark(out, code=refused[0])
            out(f"Refused: {refused[1]}. Nothing was logged or sent.")
            return 2
    kept_spec = _spec_at_intake(project, config, out)  # brief 33.2 (decision 2): read once, before any row
    if kept_spec is False:
        return 2
    kept_instructions = _instructions_at_intake(project, config, out)  # lift brief 1, row 9: read once, before any row
    if kept_instructions is False:
        return 2
    kept_playbooks = _playbooks_at_intake(project, out)  # lift brief 1, row 10: before Jev
    if kept_playbooks is False:
        return 2
    if chat is not None:  # rules v2.27: any preset; the shape only
        refused = _chat_refusal(chat)
        if refused:
            receipt.mark(out, code="bad_name")
            out(f"Refused: {refused}. Nothing was logged or sent.")
            return 2
    choices = _model_choices(model_flags, effort_flags, _relay_models_allowed(preset, preset_name), out)  # brief 33.3 (decision 4): before Cursor's canaries and --step's file check
    if choices is False:
        return 2
    cursor_ok = None
    if "cursor" in presets.slot_map(preset).values():  # rules v2.28 with the owner's 20 Oct change: ready before any row
        cursor_ok = _cursor_readiness(cursor, cursor_ready)
        flagged_slots = {slot for slot, _ in slots}
        optional = [s for s in presets.optional_slots(preset) if s.agent == "cursor" and s.name not in flagged_slots]
        others = [s for s in preset.slots if s.agent == "cursor" and s not in optional]
        if not cursor_ok[0] and optional and not others:  # brief 32 (decision 11): a default second attack is left out
            for slot in optional:
                fills.append({"slot": slot.name, "agent": None, "default": "cursor", "why": cursor_ok[1]})
                preset = presets.leave_out(preset, slot.name)
            cursor_ok = None
        elif not cursor_ok[0]:
            receipt.mark(out, code=cursor_ok.code)
            out(f"Refused: {cursor_ok[1]}. Nothing was logged or sent.")
            return 2
    source_row = _from_refusal(conn, from_ref, out)  # brief 33 (decision 8): before any row
    if source_row is False:
        return 2
    idea = _idea_refusal(conn, idea_ref, project, out)  # brief 33 (decision 16)
    if idea is False:
        return 2
    step = _step_refusal(conn, step_ref, project, files_ready, out, passed=_run_passed(conn, auto_run))  # brief 33.1 (decision 12)
    if step is False:
        return 2
    if connector_names and any(stage.agent == "grok" for stage in preset.stages):  # the connector brief (row 6)
        receipt.mark(out, code="too_long")
        out(f"Refused: {preset_name}'s Grok stage can't carry a connector's data block: a block is never cut, and Grok's "
            f"prompt limit is {settings.grok_prompt_limit()[0]:,} characters. Fill the slot with another agent, or send it "
            "without --connector. Nothing was logged or sent.")
        return 2
    chosen = _connectors_at_intake(connector_names, config, out)  # the connector brief (row 5): before any row
    if chosen is False:
        return 2
    if source_row:  # brief 33 (decision 11): the block is never cut to fit Grok
        refused = _grok_from_refusal(preset, clean, fromblock.make(source_row, _secrets(config)))
        if refused:
            receipt.mark(out, code="too_long")
            out(f"Refused: {refused} Nothing was logged or sent.")
            return 2
    task_id = ids.new_task_id()
    receipt.mark(out, task_id=task_id)
    secrets = _secrets(config)
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=cursor_ok, fetch=fetch, close=close,
                           sleep=sleep, clock=clock, wait=wait, presets=loaded,
                           live=roster.live, claude_ready=claude_ready, hindsight=hindsight, chatgpt_ready=chatgpt_ready,
                           available=available, roster=roster)
    with _hold_interrupts():  # the row is written whole, with its route, before anything is sent
        first_of_chat = chat is not None and not log.chat_exists(conn, chat)
        log.add_task(conn, task_id, clean, source, {"status": "not_asked", "tokens": 0}, mode="relay", preset=preset_name,
                     slots=presets.row_slots(preset), project=project, chat=chat, run=runs.me(),  # brief 32: attack2 null when left out
                     parent=auto_run,  # brief 34 (decision 2): a run's step
                     from_task=source_row["task_id"] if source_row else None, idea=idea,  # brief 33 (decision 17)
                     plan_step=step or None, models=choices or None,  # brief 33.1 (decision 19); 33.3 (decision 4)
                     connectors=chosen,  # the connector brief (row 5)
                     subagents=_subagents_snapshot())  # lift brief 3, row 4
        runs.adopt(task_id)  # brief 22 (decision 4): born with its run
        _keep_notes(conn, task_id, kept_notes, out)  # brief 30 (decision 4): the task's own copy
        _keep_spec(conn, task_id, kept_spec, out)  # brief 33.2 (decision 2.1)
        _keep_instructions(conn, task_id, kept_instructions, out)  # lift brief 1, row 9
        _keep_playbooks(conn, task_id, kept_playbooks, out)  # lift brief 1, row 10
        log.set_route(conn, task_id, agents=roster.names, agent=preset.doer, route_reason=presets.fills_reason(fills),
                      checker=preset.check_agent, check_state="pending")
    if first_of_chat:
        out(f"new chat: {chat}")
    chain = " -> ".join(f"{_stage_words(stage)} by {stage.agent}" for stage in preset.stages)
    check = preset.check_stage
    if preset.has_reviews:  # rules v2.16: the reviews are the checks; the owner picks
        out(f"{task_id}: relay {preset_name}: {chain}, then your pick.")
    elif preset.tallies:  # rules v2.24: the tally is the check
        out(f"{task_id}: relay {preset_name}: {chain}, then the tally.")
    else:
        by = f"stage {check.n} ({check.agent})" if check else preset.checker
        out(f"{task_id}: relay {preset_name}: {chain}, checked by {by}.")
    for found in fills:  # brief 24 (decision 8): the card and Terminal say which slot was filled and why
        if found.get("agent") is None:  # brief 32 (decision 11): the second attack left out
            out(f"One attacker: {availability.name_of(found['default'])} isn't available ({found['why']}).")
            continue
        out(f"Slot {found['slot']} filled by {found['agent']}: {found['why']}.")
    if project is not None and preset.has_reviews:  # brief 29.1 (decision 9): two copies, one per candidate
        found = versusfiles.start(conn, task_id, project, filemode.decide(
            projects.folder_of(project), files_ready=files_ready or (lambda: (False, "Claude's file check can't be run by "
                                                                                  "this command"))), preset)
        out(versusfiles.start_words(project, found))
    elif auto_run is not None and not preset.tallies:  # brief 34 (decision 2): the step builds in the run's copy
        _auto_file_mode(conn, task_id, auto_run, auto_start, "claude", out)
    elif project is not None and not preset.tallies:  # brief 28 (decision 1): the build slots are Claude's (refused
        _file_mode_start(conn, task_id, project, "claude", files_ready, out)  # above otherwise); a vote has no copy
    return run_relay(conn, task_id, deps, secrets, out)


def cmd_plan_edit(args, *, conn, config, roster=None, loaded=None, available=None, out=print):
    """`sr plan --edit <task> --step <k>` with exactly one of `--team <team>`, `--up`, `--down`, `--drop`, `--text -- <words>`
    or `--done-when -- <words>` (brief 33.1, decision 11): one change to a plan that waits for approval. It passes the
    contract's rules in code (the menu stored with the plan), renumbers the needs after a move or a drop, renders
    docs/PLAN.md in the copy again, and is logged beside the planner's version. Never after the land. Refusals write
    nothing: `usage`, `wrong_state`, `bad_task`."""
    changes = [name for name, given in (("team", args.team is not None), ("up", args.up), ("down", args.down),
                                        ("drop", args.drop), ("text", args.text), ("done_when", args.done_when),
                                        ("covers", getattr(args, "covers", False))) if given]  # brief 33.2 (decision 6)
    words = " ".join(args.task) if getattr(args, "task", None) else None
    usage = ("sr plan --edit <n> --step <k> takes exactly one of --team <team>, --up, --down, --drop, --text -- '<words>', "
             "--done-when -- '<words>' or --covers -- '<labels>'")
    if args.edit is None or args.step is None or len(changes) != 1 or (changes[0] in ("text", "done_when", "covers")) != bool(words):
        receipt.mark(out, code="usage")
        out(f"Refused: {usage}. Nothing was changed.")
        return 2
    row = _task_target(conn, [args.edit], out, "plan --edit")
    if row is None:
        return 2
    if _mode(row) != "plan":
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is not a plan task. Nothing was changed.")
        return 2
    found = log.project_files_of(row) or {}
    if found.get("state") in ("landed", "undone"):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']}'s plan is {found['state']}: a landed plan changes only by its ticks. Nothing was "
            "changed.")
        return 2
    if not (filecalls.waiting(row) or landing.anyway_refusal(row, found) is None):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']}'s plan isn't waiting for your approval (it is {_status_word(row)}"
            f"{', ' + found['state'] if found.get('state') not in (None, 'none') else ''}). Nothing was changed.")
        return 2
    if not re.fullmatch(r"[0-9]+", str(args.step).strip()):
        receipt.mark(out, code="usage")
        out(f"Refused: --step takes the step's number. Nothing was changed.")
        return 2
    record = plan_mod.record_of(row)
    try:
        with _project_lock(row["project"], task_id=row["task_id"], conn=conn, code="wrong_state"):
            edited, why = plan_mod.edit(record, int(args.step), changes[0], args.team if changes[0] == "team" else words,
                                        record.get("menu"))
            if edited is None:
                receipt.mark(out, code="bad_task")
                out(f"Refused: {why}. Nothing was changed.")
                return 2
            plan_mod.write_into_copy(conn, row, edited)
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    receipt.mark(out, task_id=row["task_id"])
    shown = {"text": "its text", "done_when": "its finish line", "team": f"its team ({edited['steps'][int(args.step) - 1]['team'] if changes[0] == 'team' else ''})",
             "up": "moved up", "down": "moved down", "drop": "dropped",
             "covers": f"covers {plan_mod.covers_words(edited['steps'][int(args.step) - 1]) if changes[0] == 'covers' else ''}"}[changes[0]]
    out(f"Step {args.step} of plan #{row['n']}: {shown}. docs/PLAN.md written again in the copy "
        f"({len(edited['steps'])} step{'' if len(edited['steps']) == 1 else 's'}).")
    return 0


def _plan_refused(out, why, code="plan_refused"):
    """Brief 33.1 (decision 1): `sr plan` refused at intake, before any row, naming why."""
    receipt.mark(out, code=code)
    out(f"Refused: {why}. Nothing was logged or sent.")
    return 2


def cmd_plan(task, *, conn, config, roster, loaded, environ, settings_paths, post, worker, chatgpt=None,
             codex_login=None, cursor=None, cursor_ready=None, fetch=None, close=None, sleep=None, clock=None, wait=False,
             source="cli", project=None, from_ref=None, hindsight=None, available=None, chatgpt_ready=None,
             files_ready=None, claude_ready=None, idea_ref=None, chat=None, files=(), web=False, model_flags=(), effort_flags=(),
             inject_questions=False, out=print):
    """`sr plan --project <name> [--from <task>] -- <text>` (rules 2.47, The plan; build brief 33.1, decisions 1 to 8).
    Plan is a team on a project only: it runs redteam's chain as it is filled now, in its plan shape: Claude plans read only
    in a copy of the project, ChatGPT and Cursor attack the plan, Claude revises it, ChatGPT checks it. Refused at intake
    with nothing written (`plan_refused`, naming why): `--idea`, `--chat`, a file, `--web`, an override (a slot flag is
    refused in main), no project, a project without file mode (with file mode's why), a project whose current plan still has
    an open step. Jev is never called. The copy is made before the row, so a copy that can't be made refuses the task too."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if _claude_refusal(available, out):  # brief 24 (decision 2): Claude plans
        return 2
    for flag, given in (("--chat", chat), ("a file", files), ("--web", web)):
        if given:
            return _plan_refused(out, f"{flag} on sr plan is refused: a plan takes a project and the text of what to plan")
    kept_notes = _notes_at_intake(config, out)  # brief 30 (decision 4): read once, before any row
    if kept_notes is None:
        return 2
    tag, clean = routing.parse_override(task, roster.names)
    clean = safety.redact(clean, _secrets(config))
    if tag:
        return _plan_refused(out, f"an override prefix on sr plan is refused (@{tag}): a plan's agents are redteam's")
    if not clean.strip():
        receipt.mark(out, code="bad_task")
        out("Refused: the task is empty: say what to plan, or \"Plan the first version.\". Nothing was logged or sent.")
        return 2
    if clean.lstrip().startswith("/"):
        receipt.mark(out, code="bad_task")
        out("Refused: a task can't start with / (claude could read it as a slash command). Nothing was logged or sent.")
        return 2
    if project is None:
        return _plan_refused(out, "Plan works on a project only: name one with --project <name> (sr project list)")
    refused = _project_refusal(conn, project)
    if refused:
        receipt.mark(out, code=refused[0])
        then = ", then revise" if refused[0] == "project_busy" and refused[1].endswith("Discard run first") else ""  # 33.2 (9)
        out(f"Refused: {refused[1]}{then}. Nothing was logged or sent.")
        return 2
    kept_spec = _spec_at_intake(project, config, out)  # brief 33.2 (decision 2): read once, before any row
    if kept_spec is False:
        return 2
    kept_instructions = _instructions_at_intake(project, config, out)  # lift brief 1, row 9: read once, before any row
    if kept_instructions is False:
        return 2
    kept_playbooks = _playbooks_at_intake(project, out)  # lift brief 1, row 10: before Jev
    if kept_playbooks is False:
        return 2
    idea = _idea_refusal(conn, idea_ref, project, out)  # brief 33.2 (decision 12): Add to plan, route's rules (`bad_idea`)
    if idea is False:
        return 2
    current = plan_mod.current(conn, project)  # decision 1: one plan at a time; brief 33.2 (decision 9): a revision
    revises, inherited = None, 0
    if current is not None:
        found = plan_mod.first_open(conn, current)
        if found is not None:  # the current plan has an open step: this plan revises it, keeping the done steps
            kept = _kept_failed_step(conn, current)
            if kept is not None:  # landing it later would tick a step the revision may have changed
                return _plan_refused(out, f"step {kept[0]}'s failed change (#{kept[1]['n']}) is still kept: "
                                          f"sr land {kept[1]['n']} --anyway (Land anyway) or sr discard {kept[1]['n']} "
                                          "first, then revise")
            revises, inherited = current, found[0] - 1
    base = loaded.presets.get(plan_mod.PRESET) if loaded is not None else None
    if base is None:
        return _plan_refused(out, "redteam isn't in config/presets.json, so a plan can't run")
    table = _relay_table(available, base, [])
    preset, fills = base, []
    if table is not None:  # brief 24 (decision 8): a slot whose default isn't available is filled, or the plan refused
        preset, fills, why = presets.fill_unavailable(base, [], roster, table, send_paths=tuple(SENDERS),
                                                      contracts=relay.CONTRACTS, roles=relay.ROLES, verdicts=relay.VERDICTS)
        if preset is None:
            return _plan_refused(out, f"redteam can't run now: {why}")
    refused = _build_slot_refusal(preset, project, only_claude=True)  # only Claude plans in the copy
    if refused:
        return _plan_refused(out, refused)
    choices = _model_choices(model_flags, effort_flags, _relay_models_allowed(preset, "plan"), out)  # brief 33.3 (decision 4): before Cursor's canaries
    if choices is False:
        return 2
    cursor_ok = None
    if "cursor" in presets.slot_map(preset).values():  # brief 32 (decision 11): a default second attack is left out
        cursor_ok = _cursor_readiness(cursor, cursor_ready)
        optional = [s for s in presets.optional_slots(preset) if s.agent == "cursor"]
        others = [s for s in preset.slots if s.agent == "cursor" and s not in optional]
        if not cursor_ok[0] and optional and not others:
            for slot in optional:
                fills.append({"slot": slot.name, "agent": None, "default": "cursor", "why": cursor_ok[1]})
                preset = presets.leave_out(preset, slot.name)
            cursor_ok = None
        elif not cursor_ok[0]:
            return _plan_refused(out, cursor_ok[1])
    preset = presets.plan_shape(preset)
    source_row = _from_refusal(conn, from_ref, out)  # brief 33 (decision 8); brief 33.1 (decision 18)
    if source_row is False:
        return 2
    if source_row:
        refused = _grok_from_refusal(preset, clean, fromblock.make(source_row, _secrets(config)))
        if refused:
            receipt.mark(out, code="too_long")
            out(f"Refused: {refused} Nothing was logged or sent.")
            return 2
    folder = projects.folder_of(project)
    decision = filemode.decide(folder, files_ready=files_ready or (
        lambda: (False, "Claude's file check can't be run by this command")))
    if not decision.on:  # decision 1: the planner reads the project's files, so a plan needs file mode
        why = str(decision.why or "file mode is off")
        if why.endswith("Turn on undo"):
            why += " first"
        return _plan_refused(out, f"Plan reads the project's files, and {project} has no file mode: {why}")
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=cursor_ok, fetch=fetch,
                           close=close, sleep=sleep, clock=clock, wait=wait, presets=loaded, live=roster.live,
                           claude_ready=claude_ready, hindsight=hindsight, chatgpt_ready=chatgpt_ready,
                           available=available, roster=roster, inject_questions=inject_questions)
    found = _plan_menu(deps)
    record = plan_mod.new_record(plan_mod.menu_names(found))
    record["menu_text"] = plan_mod.menu_block(found)
    tests_then = projects.tests_of(project)
    if tests_then:  # brief 33.2 (the review, 33.1's D5): the command the plan was made with is the need once it is cleared
        record["test_command_then"] = shlex.join(tests_then)
    if kept_spec is not None:  # brief 33.2 (decisions 6 and 7): the spec the plan reads, its hash and its lists
        record["spec_hash"] = kept_spec.hash
        record["spec"] = {"examples": list(kept_spec.parsed.examples), "done_when": list(kept_spec.parsed.done_when)}
    if revises is not None:  # brief 33.2 (decisions 9 and 10): the old plan, the done steps byte for byte, covers by text
        record.update(revises=revises["task_id"], revises_n=revises["n"], inherited=inherited,
                      decided=plan_mod.decided_of(plan_mod.record_of(revises)),  # brief 33.4 (decision 6b): carried over
                      done_steps=plan_mod.inherited_steps(plan_mod.record_of(revises), inherited,
                                                          (record.get("spec") or {}).get("examples") or []))
    task_id = ids.new_task_id()
    repo = decision.repo
    try:  # the copy before the row: a copy that can't be made is a refusal with nothing written
        made = copies.make(task_id, repo.folder, repo.head)
    except (copies.CopyError, OSError) as e:
        return _plan_refused(out, f"the copy of {project} could not be made: {safety.one_line(str(e))[:200]}")
    receipt.mark(out, task_id=task_id)
    secrets = _secrets(config)
    with _hold_interrupts():  # the row is written whole, with its route and its copy's record, before anything is sent
        log.add_task(conn, task_id, clean, source, {"status": "not_asked", "tokens": 0}, mode="plan",
                     preset=plan_mod.PRESET, slots=presets.row_slots(preset), project=project, run=runs.me(),
                     from_task=source_row["task_id"] if source_row else None, plan=record,
                     models=choices or None, idea=idea)  # brief 33.3 (decision 4); 33.2 (decision 12): the idea
        runs.adopt(task_id)
        _keep_notes(conn, task_id, kept_notes, out)
        _keep_spec(conn, task_id, kept_spec, out)  # brief 33.2 (decision 2.1): the plan reads this spec
        _keep_instructions(conn, task_id, kept_instructions, out)  # lift brief 1, row 9
        _keep_playbooks(conn, task_id, kept_playbooks, out)  # lift brief 1, row 10
        log.set_route(conn, task_id, agents=roster.names, agent=preset.doer, route_reason=presets.fills_reason(fills),
                      checker=preset.check_agent, check_state="pending")
        log.set_project_files(conn, task_id, {
            "mode": "on", "state": "none", "copy": True, "base": repo.head, "branch": repo.branch, "files": made.files,
            "left_out": made.left_out, "changed": [], "diff": None, "latest": None, "tests": None, "commit": None,
            "undo_commit": None, "why": None})
    chain = " -> ".join(f"{_stage_words(stage)} by {stage.agent}" for stage in preset.stages)
    out(f"{task_id}: plan on {project}: {chain}, checked by {preset.checker}.")
    if revises is not None:  # brief 33.2 (decision 9)
        out(f"A revision of plan #{revises['n']}: " + (
            f"step{'' if inherited == 1 else 's'} 1 to {inherited} {'is' if inherited == 1 else 'are'} done and stay; the "
            "planner returns the steps after." if inherited else "no step is done yet; the planner returns the whole plan again."))
    for item in fills:
        if item.get("agent") is None:
            out(f"One attacker: {availability.name_of(item['default'])} isn't available ({item['why']}).")
            continue
        out(f"Slot {item['slot']} filled by {item['agent']}: {item['why']}.")
    out(filecalls.start_words(project, log.project_files_of(log.get_task(conn, task_id))) + "; the plan reads it, read only")
    return run_relay(conn, task_id, deps, secrets, out)


def cmd_plan_answer(ref, *, conn, config, roster, loaded, environ, settings_paths, post, worker, chatgpt=None, codex_login=None,
                    cursor=None, cursor_ready=None, fetch=None, close=None, sleep=None, clock=None, wait=False, hindsight=None,
                    available=None, chatgpt_ready=None, claude_ready=None, picks=(), others=(), best_guess=False, by=(),
                    out=print):
    """`sr plan --answer <task> [--pick <k>=<letter>]… [--other <k>=<text>]… [--by <k>=owner|main_agent]…` or `--best-guess`
    (brief 33.4, decisions 3 to 5; MCP brief 2, row 1: `--by` keeps who each answer quotes; none means the owner):
    the owner's answers to a plan waiting on them, kept on its record; stage 1 then runs once more, carrying them, and
    the chain goes on. It never prompts. Refused with nothing written: `bad_answers` (a question left unanswered, an
    unknown letter, a typed answer the text rule refuses, named and never quoted), `wrong_state` (a task not waiting)."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if _claude_refusal(available, out):
        return 2
    row = _task_target(conn, [ref], out, "answer")
    if row is None:
        return 2
    if not plan_mod.waiting_answers(row):
        receipt.mark(out, code="wrong_state", task_id=row["task_id"])
        out(f"Refused: #{row['n']} isn't a plan waiting for your answers. Nothing was changed.")
        return 2
    secrets = _secrets(config)
    record = plan_mod.record_of(row)
    answers, why = plan_mod.answers_from(record, picks, others, best_guess, secrets, by=by)
    if why:
        receipt.mark(out, code="bad_answers", task_id=row["task_id"])
        out(f"Refused: {safety.one_line(why)}. Nothing was changed.")
        return 2
    receipt.mark(out, task_id=row["task_id"])
    with _hold_interrupts():
        log.set_plan(conn, row["task_id"], {**record, "answers": answers})
        log.answers_given(conn, row["task_id"], run=runs.me())
        runs.adopt(row["task_id"])
    out(f"Answers kept for #{row['n']}: planning with them.")
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=None, fetch=fetch,
                           close=close, sleep=sleep, clock=clock, wait=wait, presets=loaded, live=roster.live,
                           claude_ready=claude_ready, hindsight=hindsight, chatgpt_ready=chatgpt_ready,
                           available=available, roster=roster, inject_questions=False)
    return run_relay(conn, row["task_id"], deps, secrets, out)


def _kept_failed_step(conn, plan_row):
    """Brief 33.2 (decision 9): (k, the step task) of the current plan's step whose failed change is still kept (Land anyway
    would take it), or None."""
    for row in plan_mod.step_tasks(conn, plan_row["task_id"]):
        found = log.project_files_of(row) or {}
        if landing.anyway_refusal(row, found) is None:
            return (plan_mod.step_of(row) or {}).get("step"), row
    return None


def _versus_project_refusal(preset, project, task, secrets):
    """Brief 29.1 (decision 9): on a project whose folder is a git repository's top level (file mode's ground), versus takes
    Claude and ChatGPT only, and the ChatGPT slot's file view passes the redactor, the key scan and its size, read from git
    before any call or row. (code, why) or None."""
    folder = projects.folder_of(project)
    repo = gitops.inspect(folder) if folder is not None else None
    if repo is None or repo.why:
        return None  # handoff only: both candidates return the section, no copy
    grok = intake.grok_builder_refusal(preset, file_mode=True)  # lift brief 2, row 5 [my call]
    if grok:
        return "slot_refused", grok
    if not versusfiles.is_versus(preset):
        viewers = [s for s in preset.stages if s.agent in filecalls.VIEW_AGENTS and not filecalls.writes(s.agent)
                   and s.role in filecalls.BUILD_ROLES]
        if not viewers:
            return None
        try:  # lift brief 2, row 5: a builder that builds from the view; the key scan on every file it would see
            problem = fileview.key_problem(fileview.facts_of_commit(folder, repo.head), secrets)
        except copies.CopyError:
            return None
        return ("bad_file", f"the file view is refused: {problem}") if problem else None
    refused = versusfiles.slot_refusal(preset)
    if refused:
        return "slot_refused", refused
    return versusfiles.view_refusal(folder, repo.head, secrets)


def _relay_table(available, preset, flags):
    """Brief 24 (decision 8): the command's gate with the preset's slot agents, the flagged ones and the fill candidates
    checked side by side first; None without a gate (today's table: live flags)."""
    if available is None:
        return None
    names = [s.agent for s in preset.slots] + [agent for _, agent in flags if agent] + ["chatgpt", "claude"]
    available.of(list(dict.fromkeys(names)))
    return available


def _cursor_readiness(cursor, cursor_ready):
    """The owner's change of 2026-10-20 (after live #102): the Cursor readiness check at intake, before any row, whenever
    a task would reach Cursor: the worker is configured, the sandbox pass is on the installed agent version, the
    command is signed in (router/cursor_worker.py, ready: two local reads, never a model call). A stale pin then
    spends no other agent's stage first. (ok, reason); the stage-time check in _send_cursor stays for `sr check`."""
    if cursor is None:
        return cursor_worker.Readiness((False, "Cursor isn't configured (no model in config/agents.json, or the config "
                                               "didn't load)"), "not_configured")
    if cursor_ready is None:
        return cursor_worker.Readiness((False, "cursor: readiness unknown (no check given)"), "not_configured")
    found = cursor_ready()
    ok, reason = tuple(found)
    return cursor_worker.Readiness((ok, reason), getattr(found, "code", None) or (None if ok else "probe_failed"))


def cmd_pick(words, *, conn, loaded, secrets=(), hindsight=None, go_on=None, out=print):
    """`sr pick <n> a|b|none` (_pick), then, on a piece of a split, the split goes on in the same command (brief 29,
    decision 11): `go_on(row)` runs the refusals and Claude's gate first; when one refuses, the pick stands and the split
    waits, saying why. The pick's exit code stands unless the going on was stopped (130)."""
    code = _pick(words, conn=conn, loaded=loaded, secrets=secrets, hindsight=hindsight, out=out)
    row = _picked_row(conn, words) if code == 0 and go_on is not None else None
    if row is not None and log.is_piece(row):
        went = go_on(row)
        if went == 130:
            return 130
    return code


def _picked_row(conn, words):
    words = list(words)
    return log.find_task(conn, " ".join(words[:-1]).strip())[0] if len(words) >= 2 else None


def _pick(words, *, conn, loaded, secrets=(), hindsight=None, out=print):
    """`sr pick <n> a|b|none` (rules v2.16, Relay): the owner picks a candidate of a versus task whose
    reviews are in. a or b: that candidate's stored text becomes the task's result, byte for byte,
    with its review as the task's check; none: the task fails with both candidates kept. The owner's
    command is the consent; there is no y/N. One pick per task. Nothing is sent to anyone. Every
    refusal says why, changes nothing and exits 2."""
    words = list(words)
    if len(words) < 2:
        receipt.mark(out, code="usage")
        out("Refused: say which task and which candidate: sr pick <n> a|b|none. Nothing was changed.")
        return 2
    choice = words[-1].strip().lower()
    text = " ".join(words[:-1]).strip()
    row, missing, code = log.find_task(conn, text)  # brief 21: a number, an id or a unique prefix of one
    if row is None:
        if code != "ambiguous_task":  # not found: named as typed, as before
            number = re.fullmatch(r"#?([0-9]+)", text)
            missing, code = (f"No task #{number.group(1)}." if number else f"No task {safety.one_line(text)}."), "unknown_task"
        receipt.mark(out, code=code)
        out(f"Refused: {safety.for_terminal(missing)} Nothing was changed.")
        return 2
    receipt.mark(out, task_id=row["task_id"])
    n = row["n"]
    preset = None
    if _mode(row) == "relay":  # rules v2.21: the task's filled preset, never the defaults
        preset, problem = presets.for_task(row, loaded)
        if preset is None and (loaded is None or row["preset"] in loaded.problems or row["preset"] in loaded.presets):
            receipt.mark(out, code="bad_preset")
            out(f"Refused: #{n}'s preset {row['preset']} can't be read from config/presets.json: {problem}. "
                "Nothing was changed.")
            return 2
    if preset is not None and preset.tallies:  # rules v2.24, decision 9
        return _vote_pick(conn, row, preset, choice, out, secrets=secrets, hindsight=hindsight)
    if choice == "c" and preset is not None and preset.has_reviews:
        receipt.mark(out, code="usage")
        out(f"Refused: #{n} is not a vote task; c is the third voter on a vote. Nothing was changed.")
        return 2
    if preset is None or not preset.has_reviews:
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} is not a versus task. Nothing was changed.")
        return 2
    already = relay.picked(row)
    if already is not None:
        receipt.mark(out, code="already_used")
        out(f"Refused: #{n} already picked: {already}. Nothing was changed.")
        return 2
    if not relay.awaiting_pick(row):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} is not awaiting a pick (it is {_status_text(row)}). Nothing was changed.")
        return 2
    found = relay.candidates(log.calls_for(conn, row["task_id"]), preset)
    if len(found) != len(preset.review_stages) or any(c.verdict == "missing" for c in found):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} does not have both reviews in its log. Nothing was changed.")
        return 2
    if choice not in log.PICKS:
        receipt.mark(out, code="usage")
        out(f"Refused: pick a, b or none (not {safety.one_line(choice)!r}). Nothing was changed.")
        return 2
    task_id = row["task_id"]
    with _hold_interrupts():
        try:
            if choice == "none":
                log.set_pick(conn, task_id, agents=tuple({c.agent for c in found} | {c.reviewer for c in found}),
                             choice="none")
            else:
                pick = next(c for c in found if c.letter == choice)
                result = context.split_handoff(pick.text)[0] if log.project_of(row) else pick.text  # brief 29.1
                log.set_pick(conn, task_id, agents=(pick.agent, pick.reviewer), choice=choice, result=result,
                             agent=pick.agent, checker=pick.reviewer, verdict=pick.verdict)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"Refused: #{n} is already {_status_text(log.get_task(conn, task_id))}. Nothing was changed.")
            return 2
    versusfiles.picked(conn, task_id, choice, out)  # brief 29.1 (decision 9): one copy waits to land; none, neither
    if choice == "none":
        out(f"#{n} {task_id}: picked none. The task failed (no pick); both candidates are kept "
            f"(`sr show {n} --stages`).")
        _project_entry(conn, task_id, out)
        return 0
    out(f"#{n} {task_id}: picked {choice.upper()} ({pick.agent}), reviewed by {pick.reviewer}: "
        f"{pick.verdict.upper()}. It is the task's result (`sr show {n}`).")
    if pick.verdict == "fail":
        out(f"Warning: {pick.reviewer}'s review of {choice.upper()} said FAIL; picked anyway.")
    _project_entry(conn, task_id, out)  # brief 29.1 (decision 9): handoff only, the picked one's section; a change waits
    _memory_store(conn, task_id, out, hindsight=hindsight, secrets=secrets)  # rules v2.27: a picked candidate is stored
    return 0


def _vote_pick(conn, row, preset, choice, out, *, secrets=(), hindsight=None):
    """`sr pick` on a vote (rules v2.24, decision 9): only when the tally found no majority. a, b or c delivers that
    voter's stored text, byte for byte, unchecked; none fails the task with every answer kept. Refused, with
    nothing changed: a vote the tally decided, a second pick, a vote not waiting, a letter it has no voter for."""
    n, task_id = row["n"], row["task_id"]
    if relay.CHECKED_BY_VOTE.fullmatch(row["check_note"] or ""):
        decided = row["check_note"].removeprefix("checked-by-vote ")
        receipt.mark(out, code="already_used")
        out(f"Refused: #{n} already decided by vote {decided}. Nothing was changed.")
        return 2
    already = relay.picked(row)
    if already is not None:
        receipt.mark(out, code="already_used")
        out(f"Refused: #{n} already picked: {already}. Nothing was changed.")
        return 2
    if not relay.awaiting_pick(row):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} is not awaiting a pick (it is {_status_text(row)}). Nothing was changed.")
        return 2
    found = relay.voters(log.calls_for(conn, task_id), preset)
    letters = [v.letter for v in found]
    if len(found) != len(preset.stages):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} does not have every vote in its log. Nothing was changed.")
        return 2
    if choice not in letters + ["none"]:
        receipt.mark(out, code="usage")
        out(f"Refused: pick {', '.join(letters)} or none (not {safety.one_line(choice)!r}). Nothing was changed.")
        return 2
    with _hold_interrupts():
        try:
            if choice == "none":
                log.set_vote_pick(conn, task_id, agents=tuple({v.agent for v in found}), choice="none")
            else:
                pick = next(v for v in found if v.letter == choice)
                log.set_vote_pick(conn, task_id, agents=tuple({v.agent for v in found}), choice=choice,
                                  result=pick.text, agent=pick.agent)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"Refused: #{n} is already {_status_text(log.get_task(conn, task_id))}. Nothing was changed.")
            return 2
    if choice == "none":
        out(f"#{n} {task_id}: picked none. The task failed (no majority, no pick); every answer is kept "
            f"(`sr show {n}`).")
        return 0
    out(f"#{n} {task_id}: picked {choice.upper()} ({pick.agent}): {safety.for_terminal(pick.answer or '')}. It is the "
        f"task's result, unchecked: no two voters agreed on it (`sr show {n}`).")
    _project_entry(conn, task_id, out)  # brief 29.1 (decision 10): a vote on a project gets the router's one line
    _memory_store(conn, task_id, out, hindsight=hindsight, secrets=secrets)  # unchecked: never stored (choice 14)
    return 0


def _stage_words(stage):
    """A stage's role in words: "build", or "review of stage 1" for a review stage."""
    of = getattr(stage, "review_of", None)
    return f"review of stage {of}" if of is not None else stage.role


@_releases_its_runs
def cmd_resume(words, *, conn, config, roster, loaded, environ, settings_paths, post, worker, chatgpt=None,
               codex_login=None, fetch=None, close=None, sleep=None, clock=None, wait=False, claude_ready=None,
               hindsight=None, cursor=None, cursor_ready=None, available=None, chatgpt_ready=None, out=print):
    """`sr resume <n>` (rules v2.15, Resume): continue task n after Claude or ChatGPT stopped it on its
    plan limit. router/resume.py decides from the log alone; a refusal says why, writes nothing and
    exits 2. Otherwise this prints the plan, then the other of the two (the substitute) is sent what
    the stopped agent was sent, never its output. Only once that call returns is anything written:
    the task is reopened with the plan's doer and checker, and the substitute's row names the stopped
    call in `resume_of`. Then the usual loop runs: the rest of the chain, then the check. The owner's
    command is the consent; there is no y/N. A Ctrl+C during the substitute's call changes nothing."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    row = _resume_target(conn, words, out)
    if row is None:
        return 2
    task_id, n = row["task_id"], row["n"]
    if not _take_run(conn, row, out, "be resumed"):
        return 2
    calls = log.calls_for(conn, task_id)
    preset = split.PRESET if _mode(row) == "split" else None  # a split's plan and integration resume like any call
    if _mode(row) in log.CHAINED_MODES:  # rules v2.21: the task's filled preset, never the defaults
        preset, problem = presets.for_task(row, loaded)
        if preset is None:
            receipt.mark(out, code="bad_preset")
            out(f"Refused: #{n} can't be resumed: {problem}. Nothing was logged or sent.")
            return 2
    plan = resume.decide(row, calls, live=roster.live, preset=preset)
    if not plan.ok:
        receipt.mark(out, code=plan.code)
        out(f"Refused: #{n} can't be resumed: {plan.reason.rstrip('.')}.")
        made = re.search(r"stage ([0-9])'s result stays unchecked", plan.reason or "")
        if made:
            out(f"Stage {made.group(1)}'s result is unchecked; `sr show {n} --stages` prints it.")
        out("Nothing was logged or sent.")
        return 2
    sub, secrets = plan.substitute, _secrets(config)
    view = {**dict(row), "status": "queued", "agent": plan.agent, "checker": plan.checker,
            "check_state": plan.check_state, "check_note": plan.check_note, "result": None, "failed_stage": None}
    try:
        menu = (_split_menu(view, SimpleNamespace(presets=loaded, roster=roster, available=available))
                if _mode(row) == "split" else None)  # brief 29: a resumed plan call gets the menu as it stands now
        if plan.kind == toolplan.CALL_KIND:  # the connector brief (row 5): the plan call again, built as it was
            lead, notes_record = notes.for_call(rounds.log_folder(conn), view, sub, kind=toolplan.CALL_KIND)
            prompt = toolplan.prompt(view["task"], log.connectors_of(view), _connector_limits(), lead=lead)
            web_search, files, searching = "disabled", (), None
            record, mem = ({"notes": notes_record} if lead else None), None
        else:
            prompt, web_search, files, searching = _resume_call(view, calls, plan, preset, claude_ready, menu=menu)
            # rules v2.25: the handoff, last; rules v2.27: the block the stopped call got; both before any call
            prompt, record, mem = context.attach(prompt, view, sub, secrets, conn=conn, hindsight=hindsight,
                                                 reuse=plan.stopped, kind=plan.kind,
                                                 role=plan.role if plan.kind in log.STAGE_KINDS else None)
    except (ValueError, context.ContextRefused, projects.ProjectError, notes.Refused) as e:
        receipt.mark(out, code=_attach_refusal_code(e))
        out(f"Refused: #{n} can't be resumed: {safety.one_line(e)}. Nothing was logged or sent.")
        return 2
    role = plan.role if plan.kind in log.STAGE_KINDS else None
    if plan.kind != toolplan.CALL_KIND:  # a plan call carries no files and no memory
        if sub == "chatgpt":  # lift brief 2, rows 4 and 7: its checks run first, so the blocks read its proof
            _chatgpt_builds(view, plan.kind, role) or _chatgpt_judges(view, plan.kind, role)
        prompt = filecalls.with_blocks(conn, view, plan.kind, role, sub, prompt, secrets)  # brief 28 (decision 9)
    problem = (_recall_memory_problem(view, mem, hindsight, plan.stopped)  # rules v2.29: never a recall call without memory
               if plan.kind != toolplan.CALL_KIND else None)
    if problem:
        receipt.mark(out, code="memory_down")
        out(f"Refused: #{n} can't be resumed: {routing.no_store_for_recall(settings.memory_mode())}. Nothing was logged or sent.")
        if problem == "record":
            out(_recall_redo_line())
        return 2
    _say_memory_unavailable(conn, task_id, mem, out)
    if sub == "chatgpt":
        if chatgpt is None:
            receipt.mark(out, code="not_configured")
            out(f"Refused: #{n} can't be resumed: ChatGPT isn't configured (no model in config/agents.json). "
                "Nothing was logged or sent.")
            return 2
        if not (codex_login() if codex_login is not None else False):
            receipt.mark(out, code="signed_out")
            out(f"Refused: #{n} can't be resumed: Codex isn't signed in with ChatGPT: run `codex login` in Terminal "
                "(never an API key). Nothing was logged or sent.")
            return 2
        probed, why = tuple(chatgpt_ready()) if chatgpt_ready is not None else (True, None)  # brief 24 (decision 10)
        if not probed:
            receipt.mark(out, code="probe_failed")
            out(f"Refused: #{n} can't be resumed: {why}. Nothing was logged or sent.")
            return 2
    if sub == "cursor":  # brief 22 (decision 3): a process-ended Cursor call is made again by Cursor, when it is ready
        ready = _cursor_readiness(cursor, cursor_ready)
        if not ready[0]:
            receipt.mark(out, code=ready.code)
            out(f"Refused: #{n} can't be resumed: {ready[1]}. Nothing was logged or sent.")
            return 2
    for line in resume.describe(row, plan):
        out(line)
    if filecalls.build_call(row, plan.stopped):  # brief 28 (decision 18): the copy as it was before the stopped call
        copies.restore(filecalls.copy_id(row), f"before-{plan.stopped['call_id']}")  # brief 29: a piece's is its split's
        out(f"Files: the copy is back as it was before {plan.stopped['call_id']}; Claude makes the call again.")
    choice = _choice_for(view, sub, plan.call_id, plan.kind, plan.stage if plan.kind in log.STAGE_KINDS else None, role,
                         SimpleNamespace(roster=roster))  # brief 33.3 (decision 4): the task's choice holds on a resume
    if sub == "claude":
        chosen = functools.partial(worker, choice=choice)
        call = functools.partial(chosen, search=True) if searching == search.ALLOWED else chosen
        if filecalls.in_copy(view, plan.kind, role, "claude"):  # brief 28 (decision 3): in the copy
            call = filecalls.wrap(conn, view, plan.call_id, plan.kind, role, chosen, search=searching == search.ALLOWED,
                                  secrets=secrets, out=out)
    elif sub == "cursor":
        def call(text):  # the prompt the Claude worker would get for the role, opened as every Cursor prompt is
            try:
                found = cursor(cursor_worker.wrap(text), call_id=plan.call_id, **_cursor_model(choice))
            except cursor_worker.WorkerError as e:
                _keep_stream(task_id, plan.call_id, e, secrets)
                raise
            _keep_stream(task_id, plan.call_id, found, secrets)
            return found
    else:
        call = functools.partial(chatgpt, web_search=web_search, choice=choice)
    answer = None
    reason_code = None
    rounds.keep_prompt(conn, task_id, plan.call_id, plan.kind, sub, prompt, secrets, role=role, stage=plan.stage,
                       preset=preset)  # brief 30: every call's prompt is kept
    try:
        answer = call(prompt, files=files, tag=task_id) if files else call(prompt)
        text, failed = safety.redact(answer, secrets), False
    except KeyboardInterrupt:
        out(f"Stopped during the resume (Ctrl+C). Nothing changed: #{n} is still stopped; run `sr resume {n}` again.")
        return 130
    except Exception as e:
        text, failed = safety.redact(_describe(e), secrets), True
        reason_code = getattr(e, "code", None) if isinstance(e, safety.SafeError) else None
        answer = e  # a Cursor failure keeps what answered (its served record) on the row
    stage_kind = plan.kind in log.STAGE_KINDS
    with _hold_interrupts() as held:  # the reopen and the row are written together
        try:
            log.reopen_for_resume(conn, task_id, agents=roster.names, agent=plan.agent, checker=plan.checker,
                                  check_state=plan.check_state, check_note=plan.check_note)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} changed while the resume ran (it is {_status_text(log.get_task(conn, task_id))}), "
                "so this answer was not saved:")
            out(safety.for_terminal(text, secrets))
            return 1
        verdict = (checking.verdict_for(plan.kind, text, log.calls_for(conn, task_id))
                   if not failed and plan.kind in ("check", "recheck") else None)
        log.add_call(conn, plan.call_id, task_id, plan.kind, sub, status="failed" if failed else "done", text=text,
                     verdict=verdict, stage=plan.stage if stage_kind else None, role=plan.role if stage_kind else None,
                     reason_code=reason_code, resume_of=plan.stopped["call_id"],
                     search=_search_record(searching, None if failed else answer), context=record, memory=mem,
                     served=getattr(answer, "served", None),  # rules v2.28: a Cursor call's served record
                     tests=None if failed else getattr(answer, "tests", None),  # brief 28: a build call's tests
                     **_choice_columns(choice))  # brief 33.3 (decision 7)
        if failed and plan.kind == "do":
            log.set_failed(conn, task_id, text)
    if failed and plan.kind == "do":
        out(f"{task_id} failed: {safety.for_terminal(text, secrets)}")
        _project_entry(conn, task_id, out)
        deps = SimpleNamespace(presets=loaded, live=roster.live)
        line = _plan_limit_line(conn, task_id, deps)
        if line:
            out(line)
        return 1
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=True if sub == "chatgpt" else None, fetch=fetch, close=close, sleep=sleep,
                           clock=clock, wait=wait, presets=loaded, live=roster.live, claude_ready=claude_ready, hindsight=hindsight,
                           cursor=cursor, cursor_ready=cursor_ready, cursor_ok=(True, None) if sub == "cursor" else None,
                           available=available, chatgpt_ready=chatgpt_ready, roster=roster,
                           codex_probe_ok=(True, None) if sub == "chatgpt" else None)
    if held.pressed:
        out(f"Stopped (Ctrl+C). {sub}'s call was saved and #{n} is open again; run `sr check` to finish it.")
        return 130
    code = run_relay(conn, task_id, deps, secrets, out)
    went = _go_on(conn, log.get_task(conn, task_id), deps, secrets, out, environ=environ,
                  settings_paths=settings_paths)  # brief 29 (decision 11): a resumed piece goes on with its split
    return went if went == 130 else code


@_releases_its_runs
def cmd_fallback(words, *, conn, config, roster, loaded, environ, settings_paths, post, worker, chatgpt=None,
                 codex_login=None, fetch=None, close=None, sleep=None, clock=None, wait=False, claude_ready=None,
                 hindsight=None, available=None, chatgpt_ready=None, out=print):
    """`sr fallback <n>` (rules v2.17, Fallback): redo task n after its result failed its check twice. The
    task's checker redoes it from what the original doer was sent plus the stored final fix list, never the
    failed result; the original doer checks the redo with the usual loop (collab: as the check stage).
    router/fallback.py decides from the log alone; a refusal says why, writes nothing and exits 2. The owner's
    command is the consent; there is no y/N. Nothing is written until the redo's call returns: then the task
    is reopened with the swapped pair and the redo's row names the original doer's call in `fallback_of`. A
    redo stopped by a plan limit or an error is logged and does not count; a Ctrl+C changes nothing."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    row = _task_target(conn, words, out, "fallback")
    if row is None:
        return 2
    task_id, n = row["task_id"], row["n"]
    if not _take_run(conn, row, out, "fall back"):
        return 2
    calls = log.calls_for(conn, task_id)
    preset = presets.for_task(row, loaded)[0] if _mode(row) == "relay" else None  # rules v2.21: the filled preset
    if _mode(row) == "split":  # rules v2.18: ChatGPT integrates from the same pieces; Claude checks
        preset = split.PRESET
    plan = fallback.decide(row, calls, live=roster.live, preset=preset)
    if not plan.ok:
        receipt.mark(out, code=plan.code)
        out(f"Refused: #{n} can't fall back: {plan.reason}. Nothing was logged or sent.")
        return 2
    secrets = _secrets(config)
    try:
        prompt, web_search, files, searching = _fallback_call(row, calls, plan, preset, claude_ready)
        # rules v2.25: the handoff, last; rules v2.27: the block the replaced call got; both before any call
        prompt, record, mem = context.attach(prompt, row, plan.doer, secrets, conn=conn, hindsight=hindsight,
                                             reuse=plan.replaces, kind="stage" if plan.stage is not None else "do",
                                             role=plan.role if plan.stage is not None else None)
    except (ValueError, context.ContextRefused, projects.ProjectError, notes.Refused) as e:
        receipt.mark(out, code=_attach_refusal_code(e))
        out(f"Refused: #{n} can't fall back: {safety.one_line(e)}. Nothing was logged or sent.")
        return 2
    problem = _recall_memory_problem(row, mem, hindsight, plan.replaces)  # rules v2.29: never a recall call without memory
    if problem:
        receipt.mark(out, code="memory_down")
        out(f"Refused: #{n} can't fall back: {routing.no_store_for_recall(settings.memory_mode())}. Nothing was logged or sent.")
        if problem == "record":
            out(_recall_redo_line())
        return 2
    _say_memory_unavailable(conn, task_id, mem, out)
    if plan.doer == "chatgpt":
        if chatgpt is None:
            receipt.mark(out, code="not_configured")
            out(f"Refused: #{n} can't fall back: ChatGPT isn't configured (no model in config/agents.json). "
                "Nothing was logged or sent.")
            return 2
        if not (codex_login() if codex_login is not None else False):
            receipt.mark(out, code="signed_out")
            out(f"Refused: #{n} can't fall back: Codex isn't signed in with ChatGPT: run `codex login` in Terminal "
                "(never an API key). Nothing was logged or sent.")
            return 2
        probed, why = tuple(chatgpt_ready()) if chatgpt_ready is not None else (True, None)  # brief 24 (decision 10)
        if not probed:
            receipt.mark(out, code="probe_failed")
            out(f"Refused: #{n} can't fall back: {why}. Nothing was logged or sent.")
            return 2
    for line in fallback.describe(row, plan):
        out(line)
    choice = _choice_for(row, plan.doer, plan.call_id, "stage" if plan.stage is not None else "do", plan.stage,
                         plan.role if plan.stage is not None else None, SimpleNamespace(roster=roster))  # brief 33.3
    if plan.doer == "claude":
        chosen = functools.partial(worker, choice=choice)
        call = functools.partial(chosen, search=True) if searching == search.ALLOWED else chosen
    else:
        call = functools.partial(chatgpt, web_search=web_search, choice=choice)
    answer, reason_code = None, None
    rounds.keep_prompt(conn, task_id, plan.call_id, "stage" if plan.stage is not None else "do", plan.doer, prompt,
                       secrets, role=plan.role if plan.stage is not None else None, stage=plan.stage,
                       preset=preset)  # brief 30: every call's prompt is kept
    try:
        answer = call(prompt, files=files, tag=task_id) if files else call(prompt)
        text, failed = safety.redact(answer, secrets), False
    except KeyboardInterrupt:
        out(f"Stopped during the redo (Ctrl+C). Nothing changed and it doesn't count: run `sr fallback {n}` again.")
        return 130
    except Exception as e:
        text, failed = safety.redact(_describe(e), secrets), True
        reason_code = getattr(e, "code", None) if isinstance(e, safety.SafeError) else None
    relay_stage = plan.stage is not None
    kind = "stage" if relay_stage else "do"
    with _hold_interrupts() as held:  # the reopen and the row are written together
        if not failed:
            check_state = "pending" if plan.checker else "unchecked"
            note = None if plan.checker else f"{plan.original}, the original doer, isn't live"
            try:
                log.reopen_for_fallback(conn, task_id, agents=roster.names, agent=plan.doer, checker=plan.checker,
                                        check_state=check_state, check_note=note)
            except log.StateError:
                receipt.mark(out, code="state_changed")
                out(f"{task_id} changed while the redo ran (it is {_status_text(log.get_task(conn, task_id))}), "
                    "so this answer was not saved:")
                out(safety.for_terminal(text, secrets))
                return 1
        log.add_call(conn, plan.call_id, task_id, kind, plan.doer, status="failed" if failed else "done", text=text,
                     stage=plan.stage if relay_stage else None, role=plan.role if relay_stage else None,
                     reason_code=reason_code, fallback_of=plan.replaces["call_id"],
                     search=_search_record(searching, answer), context=record, memory=mem,
                     served=getattr(answer, "served", None), **_choice_columns(choice))  # brief 33.3 (decision 7)
    if failed:
        out(f"{plan.doer}'s redo failed: {safety.for_terminal(text, secrets)}")
        line = _plan_limit_line(conn, task_id, SimpleNamespace(presets=loaded, live=roster.live))
        out(line or f"#{n} is as it was. It doesn't count: run `sr fallback {n}` again.")
        return 1
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=True if plan.doer == "chatgpt" else None, fetch=fetch, close=close, sleep=sleep,
                           clock=clock, wait=wait, presets=loaded, live=roster.live, claude_ready=claude_ready, hindsight=hindsight,
                           available=available, chatgpt_ready=chatgpt_ready, roster=roster,
                           codex_probe_ok=(True, None) if plan.doer == "chatgpt" else None)
    if held.pressed:
        out(f"Stopped (Ctrl+C). {plan.doer}'s redo was saved and #{n} is open again; run `sr check` to finish it.")
        return 130
    code = run_relay(conn, task_id, deps, secrets, out)
    after = log.get_task(conn, task_id)
    if after["status"] == "done" and after["check_state"] == "failed":
        for line in _both_attempts_lines(after, log.calls_for(conn, task_id), preset, secrets):
            out(line)
    went = _go_on(conn, after, deps, secrets, out, environ=environ,
                  settings_paths=settings_paths)  # brief 29 (decision 11): a piece's fallback goes on with its split
    return went if went == 130 else code


def _fallback_call(row, calls, plan, preset, claude_ready=None):
    """The redo's call: what the original doer was sent, rebuilt by the same prompt builders with the
    fallback doer as the doer, then the paragraph and the stored final fix list. Returns (prompt,
    web_search, files, search state). Raises ValueError when the prompt would carry the failed result."""
    view = {**dict(row), "status": "queued", "agent": plan.doer, "checker": plan.checker, "check_state": "pending",
            "check_note": None, "result": None, "failed_stage": None,
            "route_reason": checking.FALLBACK_VIEW}  # brief 24: a redo's prompt never carries decision 9's line
    ready = _ready_once(SimpleNamespace(claude_ready=claude_ready))
    allowed = [row["task"], plan.fix_list]
    if plan.stage is None:
        step = checking.Step("do")
        searching = _call_search(view, step, ready)
        _, _, _, base, web_search = _plan_call(view, step, (), searching=searching)
        files = _delivery(view, step)
    elif getattr(preset, "revise_stage", None) is not None and plan.stage == preset.revise_stage.n:
        # rules v2.23, decision 12: the check agent builds from the task and the same attack list, never stage 1 or
        # the revision; the attack is not run again
        attacks = relay.attacks_for(row, log.fallback_view(calls))  # brief 32 (decision 10): the same lists, labeled
        allowed += ([text for l in attacks for text in (l.text, relay.labeled_text(l.text, l.letter))]
                    if isinstance(attacks, tuple) else [attacks])
        searching = search.state(view, kind="stage", role="revise", agent=plan.doer, files=(), ready=ready)
        on = searching == search.ALLOWED
        base = relay.redo_prompt(row["task"], attacks, search=on, handoff=context.needs_handoff(view, plan.doer))
        web_search, files = "live" if on else "disabled", ()
    else:
        prior = relay.accepted(log.fallback_view(calls), plan.input_stage)["text"] if plan.input_stage else None
        allowed.append(prior)
        if _mode(row) == "split":  # the redo gets the same pieces block; a piece's own text is not a failed result
            plan_ = log.split_plan_of(row)
            allowed.append(split.pieces_text(plan_["inputs"], plan_["join"]))
        step = relay.StageStep("stage", row["task_id"], plan.stage, preset.stage(plan.stage), prior=prior,
                               agent=plan.doer, handoff=context.needs_handoff(view, plan.doer))  # the redo is the build
        base, _, web_search, searching = _stage_call(view, step, ready)
        files = ()
    base = base.replace(f"\n\n{checking.NEXT_LINE}", "")  # brief 33 (decision 5): said once, after the fix list
    prompt = fallback.prompt(base, plan.fix_list)
    prompt += _drafts(view, "redo")  # the connector brief (row 9)
    if nextsteps.asks_next(view, "redo"):
        prompt = f"{prompt}\n\n{checking.NEXT_LINE}"
    fallback.assert_clean(prompt, plan.failed_texts, allowed=allowed)
    return prompt, web_search, files, searching


def _both_attempts_lines(row, calls, preset, secrets):
    """After a redo also failed its check twice (rules v2.17): the original result and its final fix
    list, then the redo and its final fix list, original first."""
    attempts = fallback.attempts(row, calls, preset)
    if len(attempts) != 2:
        return []
    lines = ["", "Both attempts failed their checks twice."]
    for title, attempt in zip(("Original result", "Redo"), attempts):
        lines += [f"{title} ({attempt.doer}):", safety.for_terminal(attempt.result or "", secrets),
                  f"Its final fix list ({attempt.checker}):", safety.for_terminal(attempt.fix_list or "", secrets)]
    return lines


def _take_run(conn, row, out, doing):
    """Build brief 22 (decision 4): hold the task's run for this command, or refuse (nothing logged or sent) when another
    process's run holds it, alive or ended (`sr check` marks an ended one first)."""
    why = runs.refusal(row)
    if why is None and runs.claim(conn, row["task_id"]):
        return True
    receipt.mark(out, code="wrong_state")
    out(f"Refused: #{row['n']} can't {doing}: {why or 'another command took it a moment ago'}. Nothing was logged or sent.")
    return False


def _task_target(conn, words, out, command):
    """The task a command names: a number from `sr log` (#n too), a task_id, or a unique prefix of one (rules v2.30,
    ids everywhere: log.find_task). None, with the reason printed, when there is no such task or more than one."""
    row, missing, code = log.find_task(conn, " ".join(words))
    if code == "usage":
        receipt.mark(out, code="usage")
        out(f"Refused: give a task number from `sr log` (for example `sr {command} 5`) or a task_id. "
            "Nothing was logged or sent.")
        return None
    if row is None:
        receipt.mark(out, code=code)
        out(f"Refused: {safety.for_terminal(missing)} Nothing was logged or sent.")
        return None
    receipt.mark(out, task_id=row["task_id"])
    return row


def _resume_target(conn, words, out):
    """The task `sr resume` names, as _task_target finds it."""
    return _task_target(conn, words, out, "resume")


def _attach_refusal_code(e):
    """Brief 21: the reason_code of a resume or fallback refused while its context was attached."""
    if isinstance(e, context.ContextRefused):
        return "handoff_key"
    if isinstance(e, notes.Refused):  # brief 30 (decision 4): the router notes' scan on the send
        return e.code
    return "handoff_unreadable" if isinstance(e, projects.ProjectError) else "stuck"


def _resume_call(view, calls, plan, preset, claude_ready=None, menu=None):
    """What the stopped agent was sent, rebuilt by the same prompt builders from the rows before the
    stop, with the task row as it will be after the reopen (`view`: the substitute is its doer or
    checker). Returns (prompt, web_search, files, search state); search follows the call's preset
    and role, whichever agent does it (rules v2.15, Resume). A stopped re-ask is rebuilt as a fresh stage
    (the owner's D8). ValueError when the rows don't lead to the stopped call (never expected)."""
    stopped = plan.stopped
    before = [c for c in calls if c["call_id"] != stopped["call_id"]]
    if stopped["kind"] in log.STAGE_KINDS:
        if stopped["kind"] == "reask":
            before = [c for c in before if not (c["kind"] in log.STAGE_KINDS and c["stage"] == stopped["stage"])]
        step = relay.next_stage(view, before, preset, checks=split.stored_checks(view))
        if step.action != "stage" or step.n != stopped["stage"]:
            raise ValueError(f"the log does not lead to stage {stopped['stage']} (it leads to {step.action})")
        step = dataclasses.replace(step, agent=plan.substitute)
        prompt, _, web_search, searching = _stage_call(view, step, _ready_once(SimpleNamespace(claude_ready=claude_ready)),
                                                       menu=menu)  # brief 29: a split's plan call gets its TEAMS list
        return prompt, web_search, (), searching
    if stopped["kind"] == "fix" and checking.FIX_REASK in stopped["call_id"]:
        before = [c for c in before if c["kind"] != "fix"]  # a stopped fix re-ask is redone as a fresh fix (D8's shape)
    if stopped["kind"] == "do" and context.DO_REASK in stopped["call_id"]:
        before = [c for c in before if c["kind"] != "do"]  # rules v2.25: a stopped do re-ask is redone as a fresh first call
    step = checking.next_step(view, before)
    if step.action != plan.kind:
        raise ValueError(f"the log does not lead to the {plan.kind} (it leads to {step.action})")
    searching = _call_search(view, step, _ready_once(SimpleNamespace(claude_ready=claude_ready)))
    _, _, agent, prompt, web_search = _plan_call(view, step, before, searching=searching)
    if agent != plan.substitute:
        raise ValueError(f"the {plan.kind} would go to {agent}, not {plan.substitute}")
    return prompt, web_search, _delivery(view, step), searching


def _offer_drop(drop_folder, ask_attach, out, skip=()):
    """With a terminal: create the drop folder if missing, and when it holds files, name them and
    ask whether to attach them. Returns the files to attach (none on anything but y). A file `--file` already
    names (`skip`) is not offered, so it is never attached twice (build brief 23, decision 8)."""
    if drop_folder is None or ask_attach is None:
        return []
    drop.prepare(drop_folder)
    given = {_resolved(f) for f in skip}
    found = [p for p in drop.waiting(drop_folder) if _resolved(p) not in given]
    if not found:
        return []
    out(f"The drop folder has {len(found)} file(s):")
    for path in found:
        out(f"  {safety.one_line(path.name)} ({media.human_size(path.stat().st_size)})")
    answer = ask_attach(f"Attach these {len(found)} files? [y/N] ")
    if (answer or "").strip().lower() in drop.YES:
        return found
    out("Running with no files from the drop folder.")
    return []


def _resolved(path):
    try:
        return Path(path).resolve()
    except OSError:
        return Path(path)


def _convert_all(paths, temp, convert):
    """HEIC and HEIF become jpg (in a temp folder) before the checks; everything else passes
    through. Returns the sources for intake and, in the same order, the originals."""
    sources, originals = [], []
    for path in paths:
        path = Path(path)
        sources.append(convert(path, temp) if drop.needs_conversion(path) else path)
        originals.append(path)
    return sources, originals


def _take_in(task_id, files, frames, pages):
    """Copy the accepted files to media/in/<task-id>/, pull frames from a video and pages from a
    PDF. Returns the file records for the log. Raises media.MediaError when a pull fails."""
    records = []
    copies = media.copy_in(task_id, files)
    names = [c.name for c in copies]
    for copy in copies:
        k = media.kind(copy.name)
        if k == "video":
            pulled = frames(copy, media.frames_dir(task_id))
            records.append(media.record(copy, frames=len(pulled)))
        elif k == "pdf":  # brief 24 (decision 17): each PDF's pages in their own folder
            folder = media.pages_dir(task_id) / media.pages_folder(copy.name, names)
            folder.mkdir(parents=True, exist_ok=True)
            rendered, total = pages(copy, folder)
            records.append(media.record(copy, pages=len(rendered), total_pages=total))
        else:
            records.append(media.record(copy))
    return records


def _files_lines(row):
    lines, moved = [], None
    for f in log.files_of(row):
        tail = f", {f['frames']} frames" if f.get("frames") else ""
        if f.get("pages"):
            tail = f", {f['pages']} of {f['total_pages']} pages"
        was = f" (from {safety.one_line(f['original'])})" if f.get("original") else ""
        lines.append(f"  {f['name']} ({f['type']}, {media.human_size(f['size'])}{tail}){was}")
        moved = f.get("moved_to") or moved
    if moved:
        lines.append(f"  moved from the drop folder to {moved}/")
    return lines


# ---------- the check loop ----------

def _run_loop(conn, task_id, deps, secrets, out):
    """Repeat the next step until the task ends, or waits on a Grok call that we don't wait for.
    A relay task runs its stages first (router/relay.py), then the same check loop.
    When a plan limit stopped the task, the last line names `sr resume <n>` and the substitute, or
    says why it can't be resumed (rules v2.15). Returns the exit code."""
    code = _steps(conn, task_id, deps, secrets, out)
    line = _plan_limit_line(conn, task_id, deps)
    if line:
        out(line)
    line = _fallback_line(conn, task_id, deps)
    if line:
        out(line)
    return code


def _fallback_line(conn, task_id, deps):
    """The line after a task ended with its check failed twice (rules v2.17): `Run: sr fallback <n>  (…)`
    or `No fallback: <reason>`; None otherwise, and None when a stopped fallback is the last call (its
    plan-limit line already names the command)."""
    task = log.get_task(conn, task_id)
    if task is None:
        return None
    calls = log.calls_for(conn, task_id)
    if calls and log.fallback_of(calls[-1]) and calls[-1]["status"] == "failed":
        return None
    preset = _preset_for(task, deps)[0] if _mode(task) in ("relay", "split", "plan") else None
    if _mode(task) in ("relay", "split", "plan") and preset is None:
        return None
    return fallback.stop_line(task, calls, live=getattr(deps, "live", None), preset=preset)


def _plan_limit_line(conn, task_id, deps):
    """The stop line for a task a plan limit just stopped, or None (router/resume.py)."""
    task = log.get_task(conn, task_id)
    if task is None:
        return None
    preset = _preset_for(task, deps)[0] if _mode(task) in ("relay", "split", "plan") else None
    return resume.stop_line(task, log.calls_for(conn, task_id), live=getattr(deps, "live", None), preset=preset)


def _order_hold(conn, task_id, out):
    """Brief 29 (decision 13): a piece of a project split takes no step while an earlier piece is neither done nor
    skipped; checked before every step, here, since `sr check` steps every queued task. True when it held."""
    row = log.get_task(conn, task_id)
    holder = jsonview.order_holder(conn, row) if row is not None else None
    if holder is None:
        return False
    plan = log.split_plan_of(log.get_task(conn, row["parent"]))
    out(f"#{row['n']} {task_id} {split.order_words(plan, holder)}.")
    return True


def _steps(conn, task_id, deps, secrets, out):
    while True:
        if _order_hold(conn, task_id, out):  # brief 29 (decision 13): beside the Grok hold, before any step
            return 0
        code = _connector_round(conn, task_id, deps, secrets, out)  # the connector brief (rows 5 and 6): before the build
        if code is _TOOK:
            continue
        if code is not None:
            return code
        code = _take_over(conn, task_id, deps, secrets, out)  # brief 24 (decision 6): before any stop is written
        if code is _TOOK:
            continue
        if code is not None:
            return code
        task = log.get_task(conn, task_id)
        calls = log.fallback_view(log.calls_for(conn, task_id))  # rules v2.17: the redo's rows after a fallback
        if _mode(task) in ("relay", "split", "plan"):
            stepper = _split_step if _mode(task) == "split" else _relay_step  # brief 33.1: a plan is a relay chain
            code = stepper(conn, task, calls, deps, secrets, out)
            if code is None:
                continue
            if code is not _CHECK:
                return code
        step = checking.next_step(task, calls)
        if step.action == "finish" and step.ending is None and task["status"] in ("queued", "sent"):
            failed = checking._result_call(task, calls)  # brief 24: a first call nobody took over ends the task here
            if failed is not None and failed["status"] == "failed":
                return _fail(conn, task_id, _stopped_reason(failed, log.calls_for(conn, task_id)), secrets, out)
        if step.action == "finish":
            return _finish(conn, task, step, secrets, out, hindsight=getattr(deps, "hindsight", None))
        if step.action == "stop":  # rules v2.25: the doer missed its handoff contract after the one re-ask
            return _fail(conn, task_id, safety.redact(step.reason, secrets), secrets, out)
        if step.action == "wait":
            _note_grok(conn, task, step.call, deps)
            if not deps.wait:
                out(f"{_call_text(step.call)} is with grok. Not waiting; run `sr check` later for it.")
                return 0
            code = _wait_for_call(conn, task_id, step.call, deps, secrets, out)
            if code is not None:
                return code
            continue
        searching = _call_search(task, step, _ready_once(deps))
        call_id, kind, agent, prompt, web_search = _plan_call(task, step, calls, searching=searching)
        if step.action == "fix" and step.missing:
            out(f"The fix round by {agent} missed its contract; re-asked once for: " + "; ".join(step.missing) + ".")
        if step.action == "do" and step.missing:
            out(f"The first call by {agent} missed its contract; re-asked once for: " + "; ".join(step.missing) + ".")
        if agent == "grok":  # rules v2.19: at most one piece of a split out with Grok at a time
            holder = _grok_holder(conn, task)
            if holder is not None:
                out(f"#{task['n']} {task['task_id']} {split.held_words(holder)}.")
                return 0
        reuse = _reused_call(task, step, calls)  # rules v2.27: the check, fix and re-check get the block the doer got
        prompt, record, mem = _attach_context(conn, task, agent, prompt, secrets, out,
                                              hindsight=getattr(deps, "hindsight", None), reuse=reuse, kind=kind)
        if prompt is None:
            return record
        if agent == "chatgpt":  # lift brief 2, rows 4 and 7: its checks run first, so the blocks read its proof
            _chatgpt_builds(task, kind, None) or _chatgpt_judges(task, kind, None)
        prompt = filecalls.with_blocks(conn, task, kind, None, agent, prompt, secrets)  # brief 28 (decision 9)
        if agent == "grok" and kind in ("check", "recheck") and len(prompt) > settings.grok_prompt_limit()[0]:
            _skip_grok_check(conn, task, calls, len(prompt), deps, out)  # brief 24 (the owner's C11)
            continue
        rounds.keep_prompt(conn, task_id, call_id, kind, agent, prompt, secrets)  # brief 29.1 (decision 22)
        code = SENDERS[agent](conn, task, call_id, kind, prompt, deps, secrets=secrets, out=out, web_search=web_search,
                              files=_delivery(task, step), searching=searching,
                              limited=kind in ("check", "recheck") or _from_limited(record, kind, call_id),  # rules v2.21:
                              context=record, memory=mem)  # a fix round is exempt
        if code is not None:
            return code


def _takes_over(deps):
    """Brief 24 (decision 6): the router takes over a stopped call only in a command with a gate (main always has one;
    a direct call without one keeps today's stops)."""
    return getattr(deps, "available", None) is not None


def _take_over(conn, task_id, deps, secrets, out, own=False):
    """Brief 24 (decisions 6 and 7): when the task's newest call stopped for a covered reason, hand it to the next agent
    at once (router/takeover.py decides), once per task. The task row takes the new doer, checker and check state; the
    takeover's call is `<stopped>-takeover`, made with what the stopped agent was sent (its files, handoff and saved
    memory block; never its output), its row naming the stopped call in `resume_of`. Terminal gets the card's words on
    one line. Returns None when nothing was taken over (the caller goes on as today and writes the stop), _TOOK once the
    call was made, or an exit code from it. `own`: route's own wait may take over the Grok call this command sent;
    the loop's step never does (with the overdue hook, the next check is another command's, as the brief's key reads)."""
    if not _takes_over(deps):
        return None
    task = log.get_task(conn, task_id)
    calls = log.calls_for(conn, task_id) if task is not None else []
    stopped = takeover.pending(task, calls) if task is not None else None
    overdue = None
    if stopped is None and task is not None:
        overdue = _overdue(task, calls, deps, own)  # decision 6: a Grok call still out at 2N, read as a stop
        if overdue is None:
            return None
        stopped, calls = overdue, [overdue if c["call_id"] == overdue["call_id"] else c for c in calls]
    preset = _preset_for(task, deps)[0] if _mode(task) in ("relay", "split", "plan") else None
    if overdue is not None and takeover._optional_stage(overdue, preset):  # brief 32 (decision 11): an optional Grok
        with _hold_interrupts():  # stage still out at overdue is marked so, and the chain skips it; never taken over
            if log.mark_overdue(conn, overdue["call_id"]):
                log.set_grok_note(conn, task_id, None)
                if log.get_task(conn, task_id)["status"] == "sent":
                    log.set_open_status(conn, task_id, "queued")
        return None
    roster, gate = getattr(deps, "roster", None), deps.available
    if hasattr(gate, "of"):
        gate.of(["claude", "chatgpt", "grok"], fresh=True)  # side by side, asked again: the stop came minutes later
    if (filecalls.build_call(task, stopped) and stopped["agent"] == "claude" and takeover.code_of(stopped) in
            takeover.COVERED):  # lift brief 2, row 6: ChatGPT's build check may run first (one ChatGPT call)
        _chatgpt_builds(task, stopped["kind"], stopped["role"] if stopped["kind"] in log.STAGE_KINDS else None)
    table, exclude = routing._table(gate, roster), {}
    skills = {**roster.skills, routing.FOLLOW_UP: routing.FOLLOW_UP_ROW} if roster is not None else {}  # brief 29.1
    while True:
        plan = takeover.decide(task, calls, stopped, available=table, skills=skills, preset=preset, exclude=exclude)
        if not plan.ok:
            if plan.nobody and overdue is None:  # an overdue call nobody can take keeps waiting, as today, quietly
                out(f"No takeover: {safety.one_line(plan.reason, secrets)}.")
            return None
        view = {**dict(task), "agent": plan.agent, "checker": plan.checker, "check_state": plan.check_state,
                "check_note": plan.check_note}
        try:
            prompt, web_search, files, searching = _resume_call(
                view, _before_stop(calls, stopped), plan, preset, getattr(deps, "claude_ready", None),
                menu=_split_menu(task, deps) if _mode(task) == "split" else None)  # brief 29: the plan's TEAMS list
        except ValueError as e:  # the rows don't lead to the stopped call (never expected): the stop stands
            out(f"No takeover: {safety.one_line(str(e), secrets)}.")
            return None
        if plan.to == "grok" and plan.kind in ("check", "recheck") and len(prompt) > settings.grok_prompt_limit()[0]:
            exclude["grok"] = f"too long for Grok Bot ({len(prompt)} characters)"  # decision 6: past its limit
            continue
        if plan.to == "grok" and _grok_holder(conn, task) is not None:  # rules v2.19: one Grok piece of a split out
            exclude["grok"] = "Grok Bot is out on another piece of this split"
            continue
        break
    if overdue is not None:  # decision 7: the Grok row stays as stopped (overdue); its answer, if it comes, is late
        with _hold_interrupts():
            if not log.mark_overdue(conn, overdue["call_id"]):
                return None  # its answer was collected a moment ago: nothing to take over
            log.set_grok_note(conn, task_id, None)
            if log.get_task(conn, task_id)["status"] == "sent":
                log.set_open_status(conn, task_id, "queued")
    prompt, record, mem = _attach_context(conn, view, plan.to, prompt, secrets, out,
                                          hindsight=getattr(deps, "hindsight", None), reuse=stopped, kind=plan.kind,
                                          role=plan.role if plan.kind in log.STAGE_KINDS else None)  # brief 30: its own notes
    if prompt is None:
        return record
    file_build = filecalls.build_call(task, stopped)  # lift brief 2, row 6: ChatGPT builds in the same copy, put back
    if file_build:  # to its snapshot from before the stopped call, so it never sees Claude's partial work
        copies.restore(filecalls.copy_id(task), f"before-{stopped['call_id']}")
        prompt = filecalls.with_blocks(conn, view, plan.kind, plan.role if plan.kind in log.STAGE_KINDS else None,
                                       plan.to, prompt, secrets)
    with _hold_interrupts():
        try:
            log.set_takeover(conn, task_id, agents=roster.names if roster is not None else tuple(availability.NAMES),
                             agent=plan.agent, checker=plan.checker, check_state=plan.check_state,
                             check_note=plan.check_note)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
            return 1
    out(_takeover_line(plan, task))
    stage_kind = plan.kind in log.STAGE_KINDS
    rounds.keep_prompt(conn, task_id, plan.call_id, plan.kind, plan.to, prompt, secrets,  # brief 29.1 (decision 22)
                       role=plan.role if stage_kind else None, stage=plan.stage if stage_kind else None, preset=preset)
    code = SENDERS[plan.to](conn, log.get_task(conn, task_id), plan.call_id, plan.kind, prompt, deps, secrets=secrets,
                            out=out, web_search=web_search, files=files, stage=plan.stage if stage_kind else None,
                            role=plan.role if stage_kind else None, searching=searching,
                            limited=_from_limited(record, plan.kind, plan.call_id),  # brief 33 (decision 11)
                            context=record, memory=mem, resume_of=stopped["call_id"])
    return _TOOK if code is None else code


def _overdue(task, calls, deps, own=False):
    """Brief 24 (decision 6): the task's newest call when it is a Grok call still out at 2 × grok_timeout_minutes, as
    the stop the takeover reads (failed, code `overdue`), or None. The row changes only when the takeover goes ahead.
    A call this command sent itself counts only for route's own wait (`own`), and under the overdue hook (the owner after F:
    the sending command takes over its own backdated call at once, since Grok Bot can answer before any other check)."""
    if task["status"] not in ("queued", "sent") or not calls:
        return None
    last = calls[-1]
    if last["agent"] != "grok" or last["status"] != "sent":
        return None
    if not own and not BACKDATE_MINUTES and last["call_id"] in (getattr(deps, "sent_here", None) or ()):
        return None
    n = getattr(deps, "grok_timeout", None)
    n = settings.grok_timeout_minutes() if n is None else n
    if not n or log.minutes_since(last["sent_at"], getattr(deps, "now", None)) < 2 * n:
        return None
    return {**dict(last), "status": "failed", "reason_code": takeover.OVERDUE}


def _skip_grok_check(conn, task, calls, size, deps, out):
    """Brief 24 (the owner's C11): a Grok check or re-check whose prompt would pass its limit is skipped when the checker
    is chosen: no failed row, the task's one takeover is not used, and `Grok skipped: the check is too long for Grok
    (<n> characters)` goes in check_note and on the card. The next checker by decision 4 (on a relay task, the other of
    Claude and ChatGPT when it isn't the doer) checks; with nobody left the result is unchecked."""
    note = f"{GROK_SKIPPED}the check is too long for Grok ({size} characters)"
    roster = getattr(deps, "roster", None)
    table = routing._table(getattr(deps, "available", None), roster)
    stopped = takeover.stopped_agents(calls)
    stopped.pop("grok", None)
    if _mode(task) in ("route", "piece"):
        row = (roster.skills.get(task["skill"]) if roster is not None else None) or {}
        # Grok left out of the order altogether, so the reason given is the others' (decision 4)
        checker, why = routing.pick_checker({**row, "second": None if row.get("second") == "grok" else row.get("second")},
                                            task["agent"], table, stopped=stopped)
    else:
        candidates = [relay.other_builder(task["agent"])] if relay.other_builder(task["agent"]) else ["chatgpt", "claude"]
        checker, why = takeover._first(candidates + ["cursor"], stopped, table, False, skip=[task["agent"], "grok"],
                                       checker=True)  # lift brief 2, row 8: Cursor last in the relay check loop
        why = why or f"only {availability.name_of(task['agent'])} could"
    names = roster.names if roster is not None else tuple(availability.NAMES)
    with _hold_interrupts():
        if checker is not None:
            log.set_takeover(conn, task["task_id"], agents=names, agent=task["agent"], checker=checker,
                             check_state="pending", check_note=note)
        else:
            log.set_takeover(conn, task["task_id"], agents=names, agent=task["agent"], checker=None,
                             check_state="unchecked", check_note=f"{note}; {routing.NO_CHECKER} ({why})")
    then = (f"{availability.name_of(checker)} checks instead" if checker is not None
            else f"nobody else can check it ({why}), so the result is unchecked")
    out(f"{note}; {then}.")


def _before_stop(calls, stopped):
    """The rows the stopped call was built from: every row but those it replaced (a manual resume's stopped row before
    it). `_resume_call` leaves out the stopped row itself."""
    gone, at = set(), stopped
    while relay.resume_of(at):
        gone.add(relay.resume_of(at))
        at = next((c for c in calls if c["call_id"] == relay.resume_of(at)), None)
        if at is None:
            break
    return [c for c in calls if c["call_id"] not in gone]


def _takeover_line(plan, task):
    """Terminal's one line, the card's words: `ChatGPT took over the first call · Grok Bot was overdue · done without Meta`."""
    line = takeover.words(plan)
    own = models.models_of(task).get(plan.to) if plan.to in models.AGENTS else None  # brief 33.3 (decision 4)
    if own and (own.get("model") or own.get("effort")):
        line += f" · {availability.name_of(plan.to)} on its own defaults, not the task's choice"
    extra = cardline.note(task, plan.to) if plan.kind in ("do", "fix") else None
    return f"{line} · {extra}" if extra else line


def _after_takeover(call, calls):
    """`; it took over after Claude hit its plan limit` when `call` is a takeover's row that stopped too (decision 6: the
    task ends with both reasons), else an empty string."""
    before = takeover.replaced(call, calls) if call is not None and relay.is_takeover(call) else None
    return f"; it took over after {takeover.why_words(before)}" if before is not None else ""


def _stopped_reason(call, calls):
    """Why a first call that nobody took over ends the task: its own text, then the stop it took over, when it did."""
    return f"{call['text'] or 'the call failed'}{_after_takeover(call, calls)}"


def _reused_call(task, step, calls):
    """The earlier call row whose memory block this step's call gets again (rules v2.27; decision 11): the build call's
    for a check, fix or re-check (and a fix re-ask); the first `do` row's for the doer's re-ask; none for a first call,
    which recalls afresh."""
    if step.action in ("check", "recheck", "fix"):
        return _build_call(task, calls)
    if step.action == "do" and step.missing:
        return checking._result_call(task, calls)
    return None


# ---------- the relay chain (rules v2.12) ----------

def _preset_for(task, deps):
    """A relay task's preset from the loaded presets, or (None, why not). A split task's chain is the
    code's own (split.PRESET), never one from config/presets.json."""
    if _mode(task) == "split":
        return split.PRESET, None
    return presets.for_task(task, getattr(deps, "presets", None))  # rules v2.21: the task's slots, never the defaults


def _relay_step(conn, task, calls, deps, secrets, out):
    """One step of a relay task's chain. Returns None to go round again, _CHECK when every stage is
    done (the check loop takes over), or an exit code."""
    task_id = task["task_id"]
    preset, problem = _preset_for(task, deps)
    if preset is None:
        receipt.mark(out, code="stuck")
        out(f"#{task['n']} {task_id} can't go on: {problem}. It stays open; fix config/presets.json or cancel it.")
        return 1
    found = _one_step_answer(task, calls)  # brief 33.1 (decision 6): read before the contract, as `## No split` is
    if found is not None:
        return _one_step(conn, task, found, out)
    asked = _questions_answer(task, calls)  # brief 33.4 (decision 4): ends stage 1 as One step does
    if asked is not None:
        return _ask_questions(conn, task, asked, secrets, out)
    step = relay.next_stage(task, calls, preset)
    if step.action in ("check", "finish"):
        return _CHECK
    if step.action == "verdict":  # rules v2.13: the check stage replaces the checker loop; never both
        return _finish_by_stage(conn, task, step, secrets, out, hindsight=getattr(deps, "hindsight", None))
    if step.action == "pick":  # rules v2.16: every candidate reviewed; no check loop, no check stage
        return _await_pick(conn, task, preset, secrets, out)
    if step.action == "tally":  # rules v2.24: every vote is in; code counts; no checker, no fix round
        return _finish_by_tally(conn, task, preset, secrets, out, hindsight=getattr(deps, "hindsight", None))
    if step.action == "wait":
        _note_grok(conn, task, step.call, deps)
        if not deps.wait:
            out(f"{_call_text(step.call)} is with grok. Not waiting; run `sr check` later for it.")
            return 0
        return _wait_for_call(conn, task_id, step.call, deps, secrets, out)
    if step.action == "stop":
        return _stop_chain(conn, task, step, secrets, out, preset)
    if step.action == "skip":  # brief 32 (decision 11): the optional stage is skipped; the chain goes on without its list
        with _hold_interrupts():
            log.mark_skipped(conn, step.call["call_id"])
        out(f"Second attack skipped: {safety.for_terminal(step.reason, secrets)}")
        return None
    if (step.agent or step.stage.agent) == "grok":  # rules v2.19, brief 29: at most one piece of a split out with Grok
        holder = _grok_holder(conn, task)
        if holder is not None:
            out(f"#{task['n']} {task_id} {split.held_words(holder)}.")
            return 0
    return _send_stage(conn, task, step, deps, secrets, out)


def _send_stage(conn, task, step, deps, secrets, out):
    """Send a stage or its re-ask to the stage's agent. Returns None to go round again, or an exit code."""
    stage, agent = step.stage, step.agent or step.stage.agent
    if (getattr(deps, "inject_questions", False) and _mode(task) == "plan" and stage.role == plan_mod.PLAN_ROLE
            and step.action == "stage" and plan_mod.may_ask(plan_mod.record_of(task))):
        with _hold_interrupts():  # brief 33.4 (decision 17): three fixed questions in place of the model call
            log.add_call(conn, step.call_id, task["task_id"], "stage", agent, status="done",
                         text=plan_mod.INJECTED_QUESTIONS, stage=step.n, role=stage.role)
        return None
    if step.action == "reask":
        out(f"Stage {step.n} ({stage.role} by {agent}) missed its contract; re-asked once for: "
            + "; ".join(step.missing) + ".")
    menu = _split_menu(task, deps) if stage.role == split.PLAN_ROLE else None  # brief 29: the TEAMS list it is sent
    prompt, kind, web_search, searching = _stage_call(task, step, _ready_once(deps), menu=menu)
    reuse = None
    if step.action == "reask":  # rules v2.27: a re-ask gets the block its first row got
        reuse = relay.stage_rows(log.fallback_view(log.calls_for(conn, task["task_id"])), step.n)[0]
    prompt, record, mem = _attach_context(conn, task, agent, prompt, secrets, out,
                                          hindsight=getattr(deps, "hindsight", None), reuse=reuse, kind=kind,
                                          role=stage.role)  # brief 30: a review or attack judges; a split's plan plans
    if prompt is None:
        return record
    if versusfiles.active(task):  # brief 29.1 (decision 9): each stage works in, or judges, one candidate's copy
        if agent == "chatgpt":  # lift brief 2, rows 4 and 7: its checks run first, so the blocks read its proof
            _chatgpt_builds(task, kind, stage.role) or _chatgpt_judges(task, kind, stage.role)
        prompt = versusfiles.with_blocks(conn, task, _versus_preset(task, deps), step.n, agent, prompt, secrets)
    else:
        if agent == "chatgpt":  # lift brief 2, rows 4 and 7: its checks run first, so the blocks read its proof
            _chatgpt_builds(task, kind, stage.role) or _chatgpt_judges(task, kind, stage.role)
        prompt = filecalls.with_blocks(conn, task, kind, stage.role, agent, prompt, secrets)  # brief 28 (decision 9)
    rounds.keep_prompt(conn, task["task_id"], step.call_id, kind, agent, prompt, secrets, role=stage.role,
                       stage=step.n, preset=_preset_for(task, deps)[0])  # brief 30: every call's prompt is kept
    return SENDERS[agent](conn, task, step.call_id, kind, prompt, deps, secrets=secrets, out=out,
                          web_search=web_search, files=(), stage=step.n, role=stage.role, searching=searching,
                          limited=(step.action == "stage" and step.prior is not None) or _from_limited(record, kind, step.call_id),
                          context=record, memory=mem)


# ---------- split (rules v2.18, build brief 11) ----------

def _split_step(conn, task, calls, deps, secrets, out):
    """One step of a split task's own chain: the plan (stage 1, its contract and one re-ask), then, once
    the plan is stored, it waits with the owner; once every piece is delivered or skipped, the integration
    (stage 2); then the usual check loop with ChatGPT. Returns None to go round again, _CHECK, or an exit code."""
    line = _no_split_answer(task, calls)
    if line is not None:
        return _no_split(conn, task, line, out)
    step = relay.next_stage(task, calls, split.PRESET, checks=_split_checks(task, deps))
    if step.action in ("check", "finish"):
        return _CHECK
    if step.action == "stop":
        return _stop_chain(conn, task, step, secrets, out, split.PRESET)
    if step.action == "wait":
        _note_grok(conn, task, step.call, deps)
        if not deps.wait:
            out(f"{_call_text(step.call)} is out. Not waiting; run `sr check` later for it.")
            return 0
        return _wait_for_call(conn, task["task_id"], step.call, deps, secrets, out)
    if step.n == 2 and step.action == "stage":
        plan = log.split_plan_of(task)
        if plan is None:  # stage 1 met its contract: store the plan; it waits for the owner's approval
            return _plan_ready(conn, task, step.prior, deps, out)
        if plan.get("inputs") is None:
            receipt.mark(out, code="stuck")
            out(f"#{task['n']} {task['task_id']} can't integrate: its piece results were never frozen. It stays open.")
            return 1
    return _send_stage(conn, task, step, deps, secrets, out)


def _split_menu(task, deps):
    """Brief 29 (decisions 4 and 6): the teams a piece of this split may take now, from config/presets.json and this
    command's availability (its gate; without one, the live flags), only the project's teams on a project split."""
    loaded = getattr(deps, "presets", None) or _presets_quietly()
    roster = getattr(deps, "roster", None) or load_roster(send_paths=tuple(SENDERS))
    return teams.menu(loaded, roster, getattr(deps, "available", None), project=bool(log.project_of(task)),
                      send_paths=tuple(SENDERS))


def _split_checks(task, deps):
    """The planner's contract with the menu its answer is read against (decision 5): before the plan is stored, the
    menu as it stands now (this command's, which sent the call); once stored, the names stored with it
    (split.stored_checks)."""
    stored = split.stored_checks(task)
    if stored is not None or _mode(task) != "split":
        return stored
    return {split.PLAN_ROLE: functools.partial(split.split_plan, menu=teams.names(_split_menu(task, deps)))}


def _plan_project_paragraph(task, agent):
    """The planner's one added paragraph on a project split (decision 13): the copy's when Claude plans in it (file
    mode), else the handoff-only line (ChatGPT never runs in a copy)."""
    name = log.project_of(task)
    return split.project_paragraph(name, filecalls.active(task) and agent == "claude") if name else None


def _grok_holder(conn, task):
    """The piece of the same split that is out with Grok, or None (also None for any task that is not a piece)."""
    if not log.is_piece(task):  # brief 29: a piece of any team
        return None
    parent = log.get_task(conn, task["parent"])
    plan = log.split_plan_of(parent) if parent is not None else None
    if plan is None:
        return None
    return split.grok_holder(task, log.pieces_of(conn, parent["task_id"]),
                             lambda tid: log.calls_for(conn, tid), plan)


def _held_text(conn, row):
    """How a queued piece that waits reads (brief 29): `waits for piece <k>` when an earlier piece of its project split
    isn't done (the order hold), `queued (after #n with grok)` when its next call waits for another piece's Grok call;
    None when nothing holds it."""
    holder = jsonview.order_holder(conn, row)
    if holder is not None:
        return split.order_words(log.split_plan_of(log.get_task(conn, row["parent"])), holder)
    holder = _held_by(conn, row)
    return split.held_words(holder) if holder is not None else None


def _held_by(conn, row, loaded=None):
    """The piece a queued piece waits for, when its next call would go to Grok (E2, E3); else None."""
    if not log.is_piece(row) or row["status"] != "queued":
        return None
    agent = split.next_agent(row, log.fallback_view(log.calls_for(conn, row["task_id"])),
                             loaded if loaded is not None else _presets_quietly())
    return _grok_holder(conn, row) if agent == "grok" else None


def _no_split_answer(task, calls):
    """The planner's `## No split` line (rules v2.19), read before the contract on stage 1's latest answer (its
    re-ask when there is one), while the split is open and has no plan; else None."""
    if task["status"] not in ("queued", "sent") or log.split_plan_of(task) is not None:
        return None
    first, reask, _ = relay.stage_rows(log.fallback_view(calls), 1)
    latest = reask if reask is not None else first
    if latest is None or latest["status"] != "done":
        return None
    return split.no_split(latest["text"])


def _no_split(conn, task, line, out):
    """`## No split` is an answer: the split ends `failed` at stage 1 with `no split: <line>`. No piece, no Jev
    call, no re-ask. The owner routes the task instead (quoted for zsh: the owner's E4)."""
    with _hold_interrupts():
        try:
            log.set_failed(conn, task["task_id"], f"no split: {line}", failed_stage=1)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task['task_id']} is already {_status_text(log.get_task(conn, task['task_id']))}.")
            return 1
    _drop_split_copy(conn, task["task_id"], out)  # brief 29 (decision 12): no piece will build in it
    for text in _no_split_lines(task, line):
        out(text)
    return 1


def _drop_split_copy(conn, task_id, out):
    """Brief 29 (decision 12): a project split whose plan will never run (rejected, answered `## No split`, stopped
    before it was stored, cancelled) has its copy removed; the folder is as it was."""
    if filecalls.active(log.get_task(conn, task_id)):
        filecalls.remove_copy(conn, task_id)
        out("Its copy of the project is removed; the folder is as it was.")


def _no_split_lines(task, line):
    return [f"No split: {safety.for_terminal(line)}", f"Route it instead: sr route {shlex.quote(task['task'])}"]


# ---------- the plan (rules 2.47, build brief 33.1) ----------

def _one_step_answer(task, calls):
    """Brief 33.1 (decision 6): the planner's `## One step` (why, task, team), read before the contract on stage 1's
    latest answer while a plan task is open; else None."""
    if _mode(task) != "plan" or task["status"] not in ("queued", "sent"):
        return None
    if plan_mod.inherited_of(plan_mod.record_of(task)) is not None:  # brief 33.2 (decision 9): never on a revision
        return None
    first, reask, _ = relay.stage_rows(log.fallback_view(calls), 1)
    latest = reask if reask is not None else first
    if latest is None or latest["status"] != "done":
        return None
    return plan_mod.one_step_of(latest["text"], (plan_mod.record_of(task) or {}).get("menu"))


def _questions_answer(task, calls):
    """Brief 33.4 (decision 4): the planner's questions, read as `## One step` is, on stage 1's latest answer while a new
    plan with no answers yet is open; else None."""
    if _mode(task) != "plan" or task["status"] not in ("queued", "sent"):
        return None
    record = plan_mod.record_of(task)
    if not plan_mod.may_ask(record):  # decisions 2b and 3: a revision, and the call that carries the answers, never ask
        return None
    first, reask, _ = relay.stage_rows(log.fallback_view(calls), 1)
    latest = reask if reask is not None else first
    if latest is None or latest["status"] != "done":
        return None
    return plan_mod.questions_of(latest["text"], (record or {}).get("menu"))


def _ask_questions(conn, task, found, secrets, out):
    """Brief 33.4 (decisions 3 to 5): the plan waits for the owner's answers: nothing attacked or checked, its copy kept, no
    entry. Terminal prints the questions and the exact command, and never prompts. Exit 0."""
    record = {**(plan_mod.record_of(task) or {}), "questions": found}
    with _hold_interrupts():
        try:
            log.set_plan(conn, task["task_id"], record)
            log.set_awaiting_answers(conn, task["task_id"])
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task['task_id']} is already {_status_text(log.get_task(conn, task['task_id']))}.")
            return 1
    for line in plan_mod.question_lines(task, record, secrets):
        out(line)
    return 0


def _one_step(conn, task, found, out):
    """`## One step` is an answer, as a split's `## No split` is: the plan task ends `failed` at stage 1 with
    `one step: <why>`, nothing attacked, its copy removed, no handoff entry. Its card offers Build it."""
    with _hold_interrupts():
        try:
            log.set_failed(conn, task["task_id"], f"{plan_mod.ONE_STEP_REASON}{found['why']}", failed_stage=1)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task['task_id']} is already {_status_text(log.get_task(conn, task['task_id']))}.")
            return 1
    if filecalls.active(log.get_task(conn, task["task_id"])):
        filecalls.remove_copy(conn, task["task_id"])
    out(f"One step: {safety.for_terminal(found['why'])}")
    out(f"Build it: {plan_mod.build_it_command(task, found)}")
    return 1


def _tick_delivered(conn, task_id, out):
    """Brief 33.1 (decision 14): a step task delivered with no change is done; the router ticks it in its own commit,
    docs/PLAN.md alone, under the project's lock, by the same rules as a land's (uncommitted edits or a link: left out,
    and said; an outside commit: written over, and said). The tick counts whatever the commit does: it is derived."""
    row = log.get_task(conn, task_id)
    step = plan_mod.step_of(row) if row is not None else None
    if not step or not plan_mod.step_done(conn, row) or plan_mod.landed(row):
        return None
    plan_row = log.get_task(conn, step["plan"])
    folder = projects.folder_of(log.project_of(row))
    if plan_row is None or folder is None:
        return None
    why = plan_mod.no_longer_current(conn, plan_row)
    if why:
        note = plan_mod.note_of("dirty", f"{why}, so docs/PLAN.md was left as it is", kind="tick")
    else:
        case, words = plan_mod.folder_case(folder, plan_mod.record_of(plan_row))
        note = plan_mod.note_of(case, words, kind="tick")
        if case not in ("dirty", "link"):
            text = plan_mod.rendered(conn, plan_row)
            message = f"sr: step {step['step']} of plan #{plan_row['n']} done ({task_id})"
            try:
                with _project_lock(row["project"], task_id=task_id, conn=conn), _hold_interrupts():
                    done = landing.commit_files(conn, folder, {plan_mod.FILE: text.encode("utf-8")}, message,
                                                journal_dir=_journal_dir(), task_id=task_id)
                    found = gitops.blob_at(done.folder, done.commit, plan_mod.FILE)
                    if found is not None:
                        plan_mod.add_write(conn, plan_row, blob=found[1], commit=done.commit, task_id=task_id,
                                           kind="tick")
            except (landing.Refused, landing.Partial, gitops.GitError) as e:
                note = plan_mod.note_of("dirty", f"docs/PLAN.md not updated: {safety.one_line(e)}", kind="tick")
            else:
                out(f"Step {step['step']} of plan #{plan_row['n']} is done: docs/PLAN.md ticked as {done.short}.")
    if log.project_files_of(row):
        log.update_project_files(conn, task_id, plan_md=note)
    if note.get("why"):
        out(note["why"] + ".")
    return note


def _plan_written(conn, row, out):
    """Brief 33.1 (decision 9): when a plan's check ends (passed, fixed, unchecked or failed twice), the router keeps the
    plan on the task row and writes docs/PLAN.md into the task's copy from it, so the plan waits to land like any file-mode
    change (Approve is Land, Reject is Discard). The task's tests record says a plan runs no tests."""
    record = plan_mod.record_of(row) or plan_mod.new_record([])
    parsed, missing = plan_mod.read(row["result"] or "", record.get("menu"), one_step=False,
                                    examples=plan_mod.example_labels(record),  # brief 33.2 (decision 6): the covers
                                    revision=plan_mod.inherited_of(record))  # (decision 9): the steps after the done ones
    if missing or not parsed.steps:  # every plan result met the contract; this is only a guard
        out(f"docs/PLAN.md not written: the plan can't be read ({'; '.join(missing)[:200]}).")
        return None
    record = plan_mod.with_plan(record, parsed)
    found = plan_mod.write_into_copy(conn, row, record)
    out(f"docs/PLAN.md written into the copy: {len(parsed.steps)} step{'' if len(parsed.steps) == 1 else 's'}. "
        f"Approve lands it (sr land {row['n']}); Reject drops it (sr discard {row['n']}); "
        f"sr plan --edit {row['n']} --step <k> changes a step first.")
    return found


def _get_idea(task):
    try:
        return task["idea"]
    except (KeyError, IndexError):
        return None


def _plan_show_lines(conn, row, secrets):
    """Brief 33.2 (decision 11): `sr show` on a plan task prints its steps, each ticked or open with the task that did it,
    the inherited ones marked done; on a revision the plan it revises and the planner's `## Changed`."""
    record = plan_mod.record_of(row) if plan_mod.is_plan(row) else None
    if not record or not plan_mod.steps_of(record):
        return []
    done = plan_mod.ticks(conn, row)
    d = plan_mod.inherited_of(record) or 0
    lines = []
    if record.get("revises"):
        lines.append(f"Plan: revises #{record.get('revises_n')} · {d} step{'' if d == 1 else 's'} inherited")
    for k, step in enumerate(plan_mod.steps_of(record), 1):
        mark = "x" if k in done else " "
        by = f" · done by #{done[k]['n']}" if k in done else ""
        lines.append(f"  [{mark}] {k}. {safety.for_terminal(step.get('text') or '', secrets)} ({step.get('team') or '-'}){by}")
    for item in record.get("changed") or []:
        lines.append(f"Changed: step {item['step']}: {safety.for_terminal(item['why'], secrets)}")
    return lines


def _plan_menu(deps):
    """The plan's menu as it stands now (decision 3): a project split's, without vote."""
    loaded = getattr(deps, "presets", None) or _presets_quietly()
    roster = getattr(deps, "roster", None) or load_roster(send_paths=tuple(SENDERS))
    return plan_mod.menu(loaded, roster, getattr(deps, "available", None), send_paths=tuple(SENDERS))


def _plan_facts(task):
    """(lines, skeleton rule applies, has a test command) for the plan's prompts (decisions 3 and 5)."""
    return plan_mod.test_facts(log.project_of(task), runs.FOLDER or (DB_PATH.parent / runs.FOLDER_NAME))


def _plan_stage_call(task, step, ready):
    """The prompt, kind, web-search setting and search state of a plan task's stage or re-ask (decisions 3 to 8):
    the planner's prompt at stage 1, the attack on a plan, the plan's revise, and their re-asks with the plan's shape."""
    stage = step.stage
    kind = "reask" if step.action == "reask" else "stage"
    agent = step.agent or stage.agent
    searching = search.state(task, kind=kind, role=stage.role, agent=agent, files=(), ready=ready)
    on = searching == search.ALLOWED
    record = plan_mod.record_of(task) or {}
    menu_text = record.get("menu_text") or ""
    facts, skeleton, has_command = _plan_facts(task)
    covers = bool(plan_mod.example_labels(record))  # brief 33.2 (decision 6): the spec the plan read has examples
    revision = plan_mod.inherited_of(record)  # brief 33.2 (decision 9): d on a revision, None on a plan
    idea = _get_idea(task) is not None  # brief 33.2 (decision 12): the keep-unless words on a revision from an idea
    asks, answered = plan_mod.may_ask(record), bool(record.get("answers"))  # brief 33.4 (decisions 3 and 4)
    lists = len(step.against) if isinstance(getattr(step, "against", None), tuple) else None
    if step.action == "reask":
        shape = (plan_mod.reask_shape(menu_text, one_step=True, covers=covers, revision=revision, idea=idea, questions=asks,
                                      answered=answered) if stage.role == plan_mod.PLAN_ROLE
                 else plan_mod.reask_shape(menu_text, one_step=False, labels=lists, covers=covers, revision=revision, idea=idea)
                 if stage.role == "revise" else None)
        prompt = relay.reask_prompt(stage.role, task["task"], checking.without_next(step.result), step.missing,
                                    shape=shape, search=on)
    elif stage.role == plan_mod.PLAN_ROLE:
        prompt = plan_mod.planner_prompt(task["task"], name=log.project_of(task), menu_text=menu_text, facts=facts,
                                         skeleton=skeleton, has_command=has_command, search=on, covers=covers,
                                         revision=revision, idea=idea, questions=asks, answered=answered)
    elif stage.role == "attack":
        labels, examples = plan_mod.uncovered_of(step.prior, record)  # decision 6: the uncovered examples, named
        prompt = plan_mod.attack_prompt(task["task"], step.prior, facts=facts, skeleton=skeleton, search=on,
                                        uncovered=plan_mod.uncovered_line(labels, examples))
    else:
        prompt = plan_mod.revise_prompt(task["task"], step.prior, against=step.against, menu_text=menu_text,
                                        facts=facts, skeleton=skeleton, has_command=has_command, search=on, covers=covers,
                                        revision=revision, idea=idea)
    return prompt, kind, "live" if on else "disabled", searching


def _new_ids(conn, k):
    """k new task ids, none already in the log and no two the same (four can share a second)."""
    found = []
    while len(found) < k:
        candidate = ids.new_task_id()
        if candidate not in found and log.get_task(conn, candidate) is None:
            found.append(candidate)
    return found


def _plan_ready(conn, task, plan_text, deps, out):
    """Stage 1's accepted text met the contract: store the plan with a task id per piece and wait for
    the owner (`returned`, awaiting approval). No piece row is written here: only the approval writes one."""
    pieces, join = split.parse(plan_text)
    plan = split.new_plan(pieces, join, _new_ids(conn, len(pieces)), teams=split.parse_teams(plan_text),
                          menu=teams.names(_split_menu(task, deps)))  # brief 29: each piece's team and why
    with _hold_interrupts():
        log.set_split_plan(conn, task["task_id"], plan)
        log.set_split_returned(conn, task["task_id"], log.AWAITING_APPROVAL)
    # `sr split` asks for the approval next; any other command (`sr resume`, `sr check`) names the way to it
    go = "" if getattr(deps, "label", None) else f" Approve it: sr split --go {task['n']}"
    out(f"Plan ready: {len(pieces)} pieces.{go}")
    return 0


def _go_on(conn, row, deps, secrets, out, *, environ, settings_paths):
    """Brief 29 (decision 11): whatever ended a piece (its run, a resume, a pick, a skip, a fallback, a cancel) goes on
    with its split in the same command, under the split's run: the next queued piece starts (the holds in _steps decide),
    and when every piece is in, the join starts. First today's refusals (the billing switches and the setup) and Claude's
    gate, as `sr split --go` runs them; when one refuses, what the command did stands and the split waits, with the
    reason and `sr split --go <n>`. Never two joins: only the split's own run goes on. Returns an exit code, or None when
    there was nothing to go on with."""
    if row is None or not log.is_piece(row):
        return None
    parent = log.get_task(conn, row["parent"])
    if parent is None or not (parent["status"] == "returned"
                              and (parent["check_note"] or "").startswith(log.WAITING_PIECES)):
        return None
    n = parent["n"]
    problems = _refusals(getattr(deps, "config", None) or {}, environ or {}, settings_paths or ())
    claude = deps.available("claude") if getattr(deps, "available", None) is not None else None
    if problems or (claude is not None and not teams.split_ready(claude)[0]):
        why = problems[0] if problems else claude.why
        out(f"Split #{n} waits: {safety.one_line(why)}. When that is fixed: sr split --go {n}")
        return None
    with runs.held(conn, parent["task_id"]) as ok:
        if not ok:
            out(f"Split #{n} is running in another window; it goes on there.")
            return None
        if _run_pieces(conn, parent["task_id"], deps, secrets, out) == 130:
            return 130
        return _split_advance(conn, log.get_task(conn, parent["task_id"]), deps, secrets, out)


def _piece_route(answer, roster, choice=None, available=None, tagged=False):
    """Where the skill table would send a piece, for the approval screen: `writing · claude / chatgpt`,
    `ask` when Jev is below the floor (asked at the yes), or why it would come back. `available` (brief 24): the preview's
    availability, the parts that run nothing."""
    decision = routing.decide(answer, roster, answer=choice, can_ask=choice is None, available=available, tagged=tagged)
    if decision.action == "ask":
        return "ask"
    if decision.skill == routing.FOLLOW_UP and decision.action == "send":  # brief 29.1 (decision 24)
        return splitview.follow_up_words(decision)
    if decision.action == "return":
        return "comes back: " + decision.reason.removeprefix("returned: ")
    if decision.check_state == "not_needed":
        check = "no check"
    elif decision.check_state == "pending":
        check = decision.checker
    else:
        check = f"unchecked ({decision.check_note})"
    return f"{decision.skill} · {decision.agent} / {check}"


def _plan_screen(conn, row, plan, deps, secrets):
    """The approval screen (brief 29, decision 7): each piece's text, its team (marked when you changed it), the
    planner's why, where it goes, Jev's label and the pick it will need; the joining line, the project line, the call
    count and Jev's labels (router/splitview.py, which the JSON reads too). Text made safe to print."""
    lines, _ = splitview.screen(row, plan, conn=conn, roster=deps.roster, loaded=getattr(deps, "presets", None),
                                available=_preview(deps), send_paths=tuple(SENDERS), secrets=secrets,
                                safe=lambda text: safety.for_terminal(text, secrets))
    return lines


def _plan_refusal(conn, row, plan, deps):
    """Brief 29 (decision 7): the first piece whose own command would refuse it now, as (k, code, reason), or None. The
    one pure check (router/intake.py): no write, no copy, no Jev, no probe; availability as the preview reads it."""
    project = log.project_of(row)
    for k, piece in enumerate(plan["pieces"], 1):
        found = intake.piece_refusal(piece, project=project, conn=conn, roster=deps.roster,
                                     loaded=getattr(deps, "presets", None), available=_preview(deps),
                                     send_paths=tuple(SENDERS))
        if found is not None:
            return (k, *found)
    return None


def _asks_skill(piece, roster, tagged=False):
    """A route piece Jev left under the floor, with no skill chosen yet: it needs the owner's skill at the yes. A piece
    of another team never does (decision 9): its label routes nothing. On a project split (`tagged`) a piece under the
    0.4 floor is a follow-up (brief 29.1, decision 24), so it asks nothing either."""
    return (split.team_of(piece) == teams.ROUTE and piece.get("choice") is None
            and routing.decide(piece["label"], roster, can_ask=True, tagged=tagged).action == "ask")


def _split_tagged(conn, task_id):
    """Brief 29.1 (decision 24): a project split's pieces carry its project, so their labels are judged on the tagged
    floor."""
    return log.project_of(log.get_task(conn, task_id)) is not None


def _label_pieces(conn, task_id, plan, label, roster=None):
    """Jev labels each piece that has no stored label yet (its one Jev call; an edit clears the label, so
    the edited text is labeled again). The call is seeded by the piece's own task id. Its tokens go on the
    split row (the owner's D2); the label is stored in the plan and reused when the piece runs."""
    for piece in plan["pieces"]:
        if piece["label"] is not None:
            continue
        with _hold_interrupts():
            count = splitview.jev_labels(plan)
            answer = label(split.text_of(piece), task_id=piece["id"], tokens_this_month=log.jev_tokens_this_month(conn))
            if roster is not None:  # brief 29.1 (decision 24): judged on the piece's own floor
                answer = jev.judge(answer, roster, tagged=_split_tagged(conn, task_id))
            log.add_jev_tokens(conn, task_id, int(answer.get("tokens") or 0))
            piece["label"] = answer
            plan["jev_labels"] = count + 1  # brief 29 (decision 7): the approval counts Jev's labels apart
            log.set_split_plan(conn, task_id, plan)


def _edit_piece(conn, task_id, plan, deps, out):
    """`e` (brief 29, decision 8): the owner picks a piece, then its new text (Enter keeps it), then its team (Enter keeps
    it), and the change is the one `sr split --edit` makes (_apply_edit). Nothing changes on a refusal."""
    k = len(plan["pieces"])
    reply = (deps.ask(f"Edit which piece? [1-{k}] ") or "").strip()
    if not re.fullmatch(r"[0-9]+", reply) or not 1 <= int(reply) <= k:
        out(f"Not a piece number: {_one_line(reply, 20) or '(empty)'}. Nothing changed.")
        return
    i = int(reply)
    text = deps.ask(f"New text for piece {i} (Enter keeps it): ") or ""
    if not text.strip():
        text = None  # Enter keeps the text
    else:
        why = split.piece_problem(safety.redact(text, _secrets(deps.config)))
        if why:
            out(f"Not changed: the new text {why}.")
            return
    names = teams.names(_split_menu(log.get_task(conn, task_id), deps))
    current = split.team_of(plan["pieces"][i - 1])
    team = (deps.ask(f"Team for piece {i} ({', '.join(names)}) [{current}]: ") or "").strip() or None
    slots = []
    loaded = getattr(deps, "presets", None) or _presets_quietly()
    chosen = split.team_name(team) if team else current
    if loaded is not None and chosen in loaded.presets:  # brief 29.1 (decision 12): each slot after the team; Enter keeps it
        held = {} if chosen != current else (plan["pieces"][i - 1].get("slots") or {})
        for slot in loaded.presets[chosen].slots:
            allowed = list(deps.roster.live)  # lift brief 2, row 8: any live agent in any slot
            now = held.get(slot.name, slot.default)
            reply = (deps.ask(f"Slot {slot.name} for piece {i} ({', '.join(allowed)}) [{now}]: ") or "").strip()
            if reply:
                slots.append(f"{slot.name}={reply}")
    found = _apply_edit(conn, log.get_task(conn, task_id), plan, i, text, team, deps, out, slots=slots or None)
    if found is not None:
        out(f"Not changed: {found[1]}.")


def _slot_words(slots):
    """[(slot, agent or None for its default)] from `--slot <slot>=<agent>` words, or (None, why)."""
    found = []
    for word in slots or ():
        slot, eq, agent = str(word).partition("=")
        if not eq or not slot.strip() or not agent.strip():
            return None, f"a slot is given as <slot>=<agent> (not {safety.one_line(str(word))[:40]!r})"
        found.append((slot.strip(), None if agent.strip() == "default" else agent.strip()))
    return found, None


def _apply_edit(conn, row, plan, k, text, team, deps, out, slots=None):
    """Brief 29 (decision 8): change piece k's text and/or team on a plan that waits. A new text passes today's piece
    rules (split.piece_problem), clears the label, and Jev labels it in this command (one call, its tokens on the split
    row); the planner's text stays beside it. A new team must be on this split's menu now. Going back to the planner's
    text or team reads as unedited. Returns None when done, or (reason_code, why) with nothing written."""
    task_id, piece = row["task_id"], plan["pieces"][k - 1]
    if text is not None:
        text = safety.redact(text, _secrets(deps.config))  # brief 22 (decision 10): before it is stored
        why = split.piece_problem(text)
        if why:
            return "bad_task", f"the new text {why}"
    if team is not None:
        team = split.team_name(team)
        problem = teams.team_problem(team, _split_menu(row, deps))
        if problem:
            return "bad_preset", problem
    changed_text = text is not None and text != split.text_of(piece)
    changed_team = team is not None and team != split.team_of(piece)
    new_slots, said_slots = None, []
    if slots:  # brief 29.1 (decision 12): the owner's agents on a preset piece, as `sr relay <team> --<slot>` takes them
        words, why = _slot_words(slots)
        if why:
            return "usage", why
        after = team if changed_team else split.team_of(piece)
        if after == teams.ROUTE:
            return "slot_refused", f"piece {k} is a route piece: slots go on a preset's piece"
        loaded = getattr(deps, "presets", None) or _presets_quietly()
        defaults = {s.name: s.default for s in loaded.presets[after].slots} if loaded and after in loaded.presets else {}
        new_slots = {} if changed_team else dict(piece.get("slots") or {})
        for slot, agent in words:
            if agent is None or agent == defaults.get(slot):
                new_slots.pop(slot, None)
                said_slots.append(f"slot {slot} is {defaults.get(slot, 'its default')} again (its default)")
            else:
                new_slots[slot] = agent
                said_slots.append(f"slot {slot} is {agent} (you set it)")
        trial = {**piece, "team": after, "slots": new_slots}
        found = intake.piece_slots_refusal(trial, project=log.project_of(row), conn=conn, roster=deps.roster,
                                           loaded=loaded, available=_preview(deps), send_paths=tuple(SENDERS))
        if found:
            return found
    changed_slots = new_slots is not None and new_slots != (piece.get("slots") or {})
    if not changed_text and not changed_team and not changed_slots:
        out(f"Piece {k} already reads that; nothing changed.")
        return None
    if changed_text:
        piece.update(edited_text=None if text == piece["planner_text"] else text, label=None, choice=None)
    if changed_team:
        planner = piece.get("planner_team") or teams.ROUTE
        piece.update(team=team, team_source="planner" if team == planner else "owner")
        piece.pop("slots", None)  # brief 29.1 (decision 12): a team change clears the owner's slots
        if team != teams.ROUTE:
            piece["choice"] = None  # a skill answered for a route piece routes nothing on another team
    if new_slots is not None:
        if new_slots:
            piece["slots"] = new_slots
        else:
            piece.pop("slots", None)
    with _hold_interrupts():
        log.set_split_plan(conn, task_id, plan)
    if changed_text:
        _label_pieces(conn, task_id, plan, deps.label, deps.roster)
    said = []
    if changed_text:
        said.append("its text changed, labeled again by Jev" if piece.get("edited_text") is not None
                    else "its text is the planner's again")
    if changed_team:
        said.append(f"its team is {team}" + (f" (you changed it from {piece['planner_team']})"
                                             if piece.get("team_source") == "owner" else " (the planner's)"))
    said += said_slots
    out(f"Piece {k}: {'; '.join(said)}.")
    return None


def _approval(conn, row, deps, secrets, out):
    """The plan waits for the owner (rules v2.18): label what has no label, show the screen, ask y/N/e. Without
    a terminal, stop at the plan; `sr split --go <n>` asks later. `y` makes the pieces; anything else but `e`
    cancels the split with the plan kept; no answer at all leaves it waiting."""
    task_id, n = row["task_id"], row["n"]
    plan = log.split_plan_of(row)
    _label_pieces(conn, task_id, plan, deps.label, deps.roster)
    while True:
        for line in _plan_screen(conn, row, plan, deps, secrets):
            out(line)
        if deps.ask is None:  # brief 29 (decision 3): the page, or Claude Code, answers by flag
            out(f"The plan waits for your approval: sr split --go {n} --answer y|n")
            return 0
        try:
            reply = (deps.ask(f"Run these {len(plan['pieces'])} pieces? [y/N/e] ") or "").strip().lower()
            if reply in ("e", "edit"):
                _edit_piece(conn, task_id, plan, deps, out)
                continue
        except EOFError:
            out("")
            out(f"No answer. The plan waits: sr split --go {n}")
            return 0
        if reply in drop.YES:
            return _approve(conn, task_id, plan, deps, secrets, out)
        with _hold_interrupts():
            log.set_cancelled(conn, task_id, allowed_from=("returned",))
        out(f"Cancelled: no piece was made. The plan is kept: sr show {n}.")
        _drop_split_copy(conn, task_id, out)  # brief 29 (decision 12)
        return 0


NO_WORDS = ("n", "no")
PIECE_SKILL = re.compile(r"([0-9]+)=([a-z_]+)")


def _answer_plan(conn, row, deps, secrets, out, answer, skills):
    """Brief 22 (decisions 2 and 9; Phase 0 choice 9): `sr split --go <n> --answer y|n [--skill <k>=<key> ...]`, the
    plan's y/N without a terminal. A piece is changed with `sr split --edit` (brief 29). A piece Jev left under the floor needs its
    `--skill`; without one `--answer y` is refused before any piece row (`needs_label`). `n` cancels with the plan kept."""
    task_id, n, roster = row["task_id"], row["n"], deps.roster
    word = (answer or "").strip().lower()
    if word in ("e", "edit"):  # brief 29 (decision 8): editing has its own command now
        receipt.mark(out, code="usage")
        out(f"Refused: --answer is y or n; to change a piece: sr split --edit {n} --piece <k> [--team <team>] [-- <text>]. "
            "Nothing was logged or sent.")
        return 2
    if word not in drop.YES + NO_WORDS:
        receipt.mark(out, code="usage")
        out(f"Refused: --answer is y or n (sr split --go {n} --answer y). Nothing was logged or sent.")
        return 2
    plan = log.split_plan_of(row)
    _label_pieces(conn, task_id, plan, deps.label, roster)  # as the screen does: a piece without a label is labeled first
    choices, problem = _piece_skills(plan, skills, roster, _split_tagged(conn, task_id))
    if problem is None and word in NO_WORDS and choices:
        problem = "--skill goes with --answer y"
    if problem is not None:
        receipt.mark(out, code="usage")
        out(f"Refused: {problem}. Nothing was logged or sent.")
        return 2
    if word in NO_WORDS:
        with _hold_interrupts():
            log.set_cancelled(conn, task_id, allowed_from=("returned",))
        out(f"Cancelled: no piece was made. The plan is kept: sr show {n}.")
        _drop_split_copy(conn, task_id, out)  # brief 29 (decision 12)
        return 0
    under = [(k, piece) for k, piece in enumerate(plan["pieces"], 1)
             if _asks_skill(piece, roster, _split_tagged(conn, task_id)) and k not in choices]  # route pieces only
    if under:
        receipt.mark(out, code="needs_label")
        named = "; ".join(f"piece {k} ({_jev_text(piece['label'], roster).rstrip('.')})" for k, piece in under)
        add = " ".join(f"--skill {k}=<key>" for k, _ in under)
        out(f"Refused: Jev was unsure: {named}. Add {add} to approve. Nothing was logged or sent.")
        return 2
    for line in _plan_screen(conn, row, plan, deps, secrets):
        out(line)
    for k, key in choices.items():
        plan["pieces"][k - 1]["choice"] = key
    return _approve(conn, task_id, plan, deps, secrets, out)


def _piece_skills(plan, skills, roster, tagged=False):
    """({piece number: skill}, None) from `--skill <k>=<key>`, or (None, why not): each a piece of the plan Jev left under
    the floor, a skill in the table, once."""
    found = {}
    for given in skills or ():
        m = PIECE_SKILL.fullmatch((given or "").strip())
        if not m:
            return None, f"--skill on a split is <piece>=<skill>, such as 2=writing (not {safety.one_line(given)!r})"
        k, key = int(m.group(1)), m.group(2)
        if not 1 <= k <= len(plan["pieces"]):
            return None, f"the plan has {len(plan['pieces'])} pieces; there is no piece {k}"
        if key not in roster.skills:
            return None, f"no skill {key}. Skills: {', '.join(roster.skill_order)}"
        if k in found:
            return None, f"piece {k} is named twice"
        team = split.team_of(plan["pieces"][k - 1])
        if team != teams.ROUTE:  # brief 29 (decision 8): a piece of another team's label routes nothing
            return None, f"piece {k} runs as {team}, which names its own agents; --skill is for a route piece"
        found_route = routing.decide(plan["pieces"][k - 1]["label"], roster, can_ask=True, tagged=tagged)
        if found_route.skill == routing.FOLLOW_UP:  # brief 29.1 (decision 24): no skill question, so no skill to give
            return None, f"piece {k} runs as a follow-up (Claude, with memory): there is no skill to give"
        if found_route.action != "ask":
            return None, (f"piece {k} has Jev's label ({_jev_text(plan['pieces'][k - 1]['label'], roster).rstrip('.')});"
                          " --skill is for a piece Jev left under the floor")
        found[k] = key
    return found, None


def _approve(conn, task_id, plan, deps, secrets, out):
    """The owner said yes. Each piece passes its own command's intake first (brief 29, decision 7); a route piece Jev
    labeled below the floor gets the skill question, naming the piece. Then, and only here, the piece rows, the approved
    text byte for byte, the split's project: a route piece is mode piece with Jev's stored label (its tokens already on
    the split row), routed by the skill table; a piece of another team is a relay task with the split as its parent, its
    slots filled as at intake (decision 9). The split then waits for its pieces (`waiting: pieces #a, #b`)."""
    roster = deps.roster
    refused = _plan_refusal(conn, log.get_task(conn, task_id), plan, deps)  # brief 29 (decision 7): before any row
    if refused is not None:
        k, code, reason = refused
        receipt.mark(out, code=code)
        out(f"Refused: piece {k} can't run: {safety.for_terminal(reason, secrets)}. No piece was made; the plan waits: "
            f"sr split --go {log.get_task(conn, task_id)['n']}. Nothing was logged or sent.")
        return 2
    for k, piece in enumerate(plan["pieces"], 1):
        if _asks_skill(piece, roster, _split_tagged(conn, task_id)):  # brief 29: only a route piece asks
            out(f"Piece {k}: {_jev_text(piece['label'], roster)}")
            piece["choice"] = _ask_for_skill(deps.ask, roster, out)
    numbers, project = [], log.project_of(log.get_task(conn, task_id))
    copy = log.project_files_of(log.get_task(conn, task_id))  # brief 29 (decision 13): the split's copy, if any
    copy = copy if filecalls.active(log.get_task(conn, task_id)) else None
    fills = {k: _team_fill(piece, deps) for k, piece in enumerate(plan["pieces"], 1)
             if split.team_of(piece) != teams.ROUTE}  # brief 29 (decision 9): each team's slots, filled as at intake
    with _hold_interrupts():
        for k, piece in enumerate(plan["pieces"], 1):
            if k in fills:  # a piece of another team: a relay task with a parent, its label kept in the plan
                filled, filling = fills[k]
                log.add_task(conn, piece["id"], split.text_of(piece), "split", {"status": "not_asked", "tokens": 0},
                             mode="relay", preset=split.team_of(piece), parent=task_id, slots=presets.slot_map(filled),
                             project=project, subagents=log.subagents_of(log.get_task(conn, task_id)))  # lift brief 3
                log.set_route(conn, piece["id"], agents=roster.names, agent=filled.doer,
                              route_reason=presets.fills_reason(filling), checker=filled.check_agent,
                              check_state="pending")
                if copy is not None:  # its build stages are Claude's (the approval's check): it builds in the copy
                    log.set_project_files(conn, piece["id"], filecalls.piece_record(task_id, k, copy))
                numbers.append(log.get_task(conn, piece["id"])["n"])
                continue
            answer = {**piece["label"], "tokens": 0}
            log.add_task(conn, piece["id"], split.text_of(piece), "split", answer, mode="piece", parent=task_id,
                         project=project, subagents=log.subagents_of(log.get_task(conn, task_id)))  # lift brief 3
            decision = routing.decide(answer, roster, answer=piece["choice"], can_ask=False,
                                      available=_routing_table(getattr(deps, "available", None), roster,
                                                               piece["choice"] or answer.get("label")),
                                      tagged=project is not None)
            if decision.action == "return":
                log.set_returned(conn, piece["id"], decision.reason, reason_code=decision.code, skill=decision.skill,
                                 skill_source=decision.skill_source)
            else:
                _set_route(conn, piece["id"], decision, roster)
                if copy is not None:  # brief 29 (decision 13): Claude builds in the split's copy; another doer can't
                    log.set_project_files(conn, piece["id"], filecalls.piece_record(task_id, k, copy)
                                          if decision.agent in filecalls.COPY_AGENTS else
                                          {"mode": "off", "owner": task_id, "state": "none", "copy": False,
                                           "why": f"{availability.name_of(decision.agent)} can't change project files: "
                                                  "its result is text the join uses"})
            numbers.append(log.get_task(conn, piece["id"])["n"])
        plan["approved"] = True
        log.set_split_plan(conn, task_id, plan)
        log.set_split_returned(conn, task_id, f"{log.WAITING_PIECES} " + ", ".join(f"#{x}" for x in numbers))
    out(f"Approved: {len(numbers)} pieces, " + ", ".join(f"#{x}" for x in numbers) + ".")
    if _run_pieces(conn, task_id, deps, secrets, out) == 130:
        return 130
    return _split_advance(conn, log.get_task(conn, task_id), deps, secrets, out)


def _team_fill(piece, deps):
    """Brief 29 (decision 9): (filled preset, fills) for a piece of a team other than route, its slots as intake fills
    them now (presets.fill_unavailable with this command's availability), no slot flag."""
    loaded = getattr(deps, "presets", None) or _presets_quietly()
    preset = loaded.presets[split.team_of(piece)]
    flags = intake.piece_flags(piece)  # brief 29.1 (decision 12): the owner's slots on this piece, never refilled
    table = _relay_table(getattr(deps, "available", None), preset, flags) or routing._table(None, deps.roster)
    filled, fills, why = presets.fill_unavailable(preset, flags, deps.roster, table, send_paths=tuple(SENDERS),
                                                  contracts=relay.CONTRACTS, roles=relay.ROLES, verdicts=relay.VERDICTS)
    if filled is None:  # the approval's check refused this already; never expected here
        raise ValueError(why)
    return filled, fills


def _piece_words(row):
    """A piece's line when it starts: a route piece's skill and doer, or its team."""
    if log.runs_preset(row):
        return f"{row['preset']} · {row['agent']} builds"
    return f"{row['skill'] or '-'} -> {row['agent']}"


def _run_pieces(conn, task_id, deps, secrets, out):
    """Each open piece, one after another in plan order (rules v2.18, 2.41 D16): a route piece through the usual routed
    loop (its own doer, check and fix round), a piece of another team through its preset's chain, as `sr relay <team>`
    runs it (brief 29, decision 9). A Grok piece that isn't waited for (D5), or a versus or vote piece waiting for the
    owner's pick (decision 10), leaves the next piece free to start. A Ctrl+C stops here (130); the pieces not yet run
    stay queued for `sr check`."""
    rows = log.pieces_of(conn, task_id)
    for k, row in enumerate(rows, 1):
        if row["status"] not in ("queued", "sent"):
            continue
        out(f"Piece {k} of {len(rows)}: #{row['n']} {row['task_id']} · {_piece_words(row)}")
        with runs.held(conn, row["task_id"]) as ok:  # brief 22 (decision 4): the piece's own run, cleared when it ends
            if not ok:
                out(f"#{row['n']} {row['task_id']} is running in another window; not run here.")
                continue
            if run_relay(conn, row["task_id"], deps, secrets, out) == 130:
                return 130
    return 0


BLOCKED_LINE = "Piece {id} blocked: {why}. Resolve it (sr resume / sr fallback / sr route again) or: sr split --skip {id}"


def _split_advance(conn, row, deps, secrets, out):
    """The split's wait (rules v2.18): print each piece as done, waiting, blocked or skipped, and a line per
    blocked piece. When every piece is delivered or skipped, freeze the inputs (each piece's approved text and
    result, in plan order) and integrate: stage 2, then the usual check loop. Returns an exit code."""
    plan, rows = log.split_plan_of(row), log.pieces_of(conn, row["task_id"])
    by_id = {r["task_id"]: r for r in rows}
    states, lines, blocked = [], [], []
    for k, piece in enumerate(plan["pieces"], 1):
        r = by_id.get(piece["id"])
        state, words = ("skipped", None) if piece["skipped"] else split.piece_state(r, log.calls_for(conn, r["task_id"]))
        states.append(state)
        held = _held_text(conn, r) if state == "waiting" else None
        if held is not None:
            lines.append(f"  piece {k} #{r['n']}: {held}")
        else:
            lines.append(f"  piece {k} #{r['n']}: {state}" + (f" ({words})" if state == "waiting" else "")
                         + (f": {words}" if state == "blocked" else ""))
        if state == "blocked":
            blocked.append((r["task_id"], words))
    done, skipped = states.count("done"), states.count("skipped")
    out(f"Split #{row['n']}: {done} of {len(states)} pieces done." + (f" {skipped} skipped." if skipped else ""))
    for line in lines:
        out(line)
    for task_id, why in blocked:
        out(BLOCKED_LINE.format(id=task_id, why=why))
    if any(state not in ("done", "skipped") for state in states):
        return 0
    plan["inputs"] = split.frozen_inputs(plan, rows)
    roster = getattr(deps, "roster", None)
    if roster is not None:  # brief 24 (decision 4): the integration's checker as it stands now
        checker, state, note = _split_checker(getattr(deps, "available", None), roster)
    else:  # a caller that hands no roster keeps the row's checker
        checker, state, note = row["checker"], None, None
    with _hold_interrupts():
        log.set_split_plan(conn, row["task_id"], plan)
        log.reopen_split(conn, row["task_id"], agents=roster.names if roster is not None else None, checker=checker,
                         check_state=state, check_note=note)
    joined = f"{split.CHECKER} checks" if checker else f"unchecked: {note}"
    out(f"All pieces are in. {split.PLANNER} joins them; {joined}.")
    return run_relay(conn, row["task_id"], deps, secrets, out)


@_releases_its_runs
def cmd_split_skip(words, *, conn, config, roster, environ, settings_paths, label=None, ask=None, post=None,
                   worker=None, chatgpt=None, codex_login=None, fetch=None, close=None, sleep=None, clock=None,
                   wait=False, claude_ready=None, hindsight=None, available=None, chatgpt_ready=None, loaded=None,
                   cursor=None, cursor_ready=None, out=print):
    """`sr split --skip <piece>` (rules v2.18): the owner tells a split to go on without one piece. The piece row is
    untouched; the plan marks it skipped, and the integration prompt says it is missing. Refused: not a piece,
    a split not waiting for its pieces, a piece already skipped or delivered, the last piece not skipped."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if not " ".join(words).strip():
        receipt.mark(out, code="usage")
        out("Refused: name the piece: sr split --skip <piece> (its # in `sr log`, or its task_id). "
            "Nothing was logged or sent.")
        return 2
    row = _task_target(conn, words, out, "split --skip")
    if row is None:
        return 2
    if not log.is_piece(row):  # brief 29: a piece of any team
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is not a piece of a split. Nothing was logged or sent.")
        return 2
    parent = log.get_task(conn, row["parent"])
    if not _take_run(conn, parent, out, "go on"):
        return 2
    if not (parent["status"] == "returned" and (parent["check_note"] or "").startswith(log.WAITING_PIECES)):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: its split #{parent['n']} is not waiting for its pieces (it is {_status_word(parent)}). "
            "Nothing was logged or sent.")
        return 2
    plan = log.split_plan_of(parent)
    k = split.piece_index(plan, row["task_id"])
    piece = plan["pieces"][k - 1]
    if piece["skipped"]:
        receipt.mark(out, code="already_used")
        out(f"Refused: #{row['n']} is already skipped. Nothing was logged or sent.")
        return 2
    if split.piece_state(row)[0] == "done":
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is delivered; nothing to skip. Nothing was logged or sent.")
        return 2
    if all(p["skipped"] for p in plan["pieces"] if p is not piece):
        receipt.mark(out, code="wrong_state")
        out("Refused: at least one piece must be delivered for the split to join anything. Nothing was logged or sent.")
        return 2
    if not _take_run(conn, row, out, "be skipped"):  # brief 29 (decision 14): never under a running call
        return 2
    found = filecalls.record(row)
    if filecalls.is_piece(row) and (found or {}).get("mode") == "on":  # brief 29 (decision 14): its edits go first
        owner, start = filecalls.copy_id(row), found.get("start")
        if start and copies.has_snapshot(owner, start):  # a piece that never started has none: nothing to put back
            copies.restore(owner, start)
            out(f"Files: the copy is back as it was before piece {k}; its changes are gone.")
        with _hold_interrupts():
            log.update_project_files(conn, row["task_id"], changed=[], diff=None, latest=None)
    piece["skipped"] = True
    with _hold_interrupts():
        log.set_split_plan(conn, parent["task_id"], plan)
    out(f"Skipped piece {k} (#{row['n']}) of split #{parent['n']}: the integration will say it is missing.")
    deps = _split_deps(config, roster, label=label, ask=ask, post=post, worker=worker, chatgpt=chatgpt,
                       codex_login=codex_login, fetch=fetch, close=close, sleep=sleep, clock=clock, wait=wait,
                       claude_ready=claude_ready, hindsight=hindsight, available=available, chatgpt_ready=chatgpt_ready,
                       loaded=loaded, cursor=cursor, cursor_ready=cursor_ready)
    if available is not None and not teams.split_ready(available("claude"))[0]:  # brief 29 (decision 11)
        out(f"Split #{parent['n']} waits: {available('claude').why}. When that is fixed: sr split --go {parent['n']}")
        return 0
    if _run_pieces(conn, parent["task_id"], deps, _secrets(config), out) == 130:  # brief 29: the next piece starts
        return 130
    return _split_advance(conn, log.get_task(conn, parent["task_id"]), deps, _secrets(config), out)


def _split_checker(available, roster):
    """Brief 24 (decision 4): a split's integration (Claude's) is checked by ChatGPT, as today; without ChatGPT it is
    delivered unchecked. (checker, check_state, check_note), asked at intake and again when the integration starts."""
    table = routing._table(available, roster)
    found = table(split.CHECKER)
    if found.available:
        return split.CHECKER, "pending", None
    return None, "unchecked", f"{routing.NO_CHECKER} ({found.why})"


def _preview(deps):
    """Brief 24: availability from what runs nothing (live, set up, the probe records), for a preview such as the plan
    screen; None without a gate (today's table)."""
    if getattr(deps, "available", None) is None:
        return None
    return preview_availability(deps.roster, deps.config)


def preview_availability(roster, config):
    """{agent: Availability} from the roster, the .env names present, the settings and probe_state.json: no check runs."""
    return availability.agents(roster, names=availability.env_names(config), doc=settings.read(),
                               probe_data=probes._read(PROBE_STATE))


def _split_deps(config, roster, *, label, ask, post, worker, chatgpt, codex_login, fetch, close, sleep, clock, wait,
                claude_ready, hindsight=None, available=None, chatgpt_ready=None, loaded=None, cursor=None,
                cursor_ready=None):
    # brief 29.1 (D's issue D6): Cursor's worker and its readiness check, as route and relay hand them, so a piece
    # with Cursor in a slot reaches Cursor (`_send_cursor` asks the check once per command, kept in cursor_ok)
    return SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=None, fetch=fetch,
                           close=close, sleep=sleep, clock=clock, wait=wait,
                           presets=loaded or _presets_quietly(),  # brief 29: the menu, and each team piece's preset
                           live=roster.live, claude_ready=claude_ready, label=label, ask=ask, roster=roster,
                           hindsight=hindsight, available=available, chatgpt_ready=chatgpt_ready)


@_releases_its_runs
def cmd_split(task, *, conn, config, roster, environ, settings_paths, label, ask, post, worker, chatgpt=None,
              codex_login=None, fetch=None, close=None, sleep=None, clock=None, wait=False, source="cli", files=(),
              preset=None, claude_ready=None, hindsight=None, available=None, chatgpt_ready=None, loaded=None,
              project=None, files_ready=None, cursor=None, cursor_ready=None, model_flags=(), effort_flags=(), out=print):
    """`sr split "task"` (rules v2.18): Claude plans 2 to 4 standalone pieces and a joining line; the owner
    approves the plan (y/N/e); each piece runs as its own routed task. Refused before any log row: a file, a
    preset, an override prefix, an empty task, a task starting with /. Jev is never asked about the split
    itself; it labels each piece. `ask` is None without a terminal: then the split stops at the plan."""
    if files:
        receipt.mark(out, code="flag_refused")
        out("Refused: a split task carries no files (rules v2.18). Nothing was logged or sent.")
        return 2
    if preset:
        receipt.mark(out, code="flag_refused")
        out("Refused: a split task takes no preset; its pieces are routed tasks (rules v2.18). "
            "Nothing was logged or sent.")
        return 2
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if available is not None and not teams.split_ready(available("claude"))[0]:  # brief 29 (decision 2): status's own
        _claude_refusal(available, out)  # reading; the refusal's words and code as brief 24 gave them
        return 2
    kept_notes = _notes_at_intake(config, out)  # brief 30 (decision 4): read once, before any row; the pieces use it
    if kept_notes is None:
        return 2
    tag, clean = routing.parse_override(task, roster.names)
    clean = safety.redact(clean, _secrets(config))  # brief 22 (decision 10): before the row
    if tag:
        receipt.mark(out, code="override_refused")
        out(f"Refused: an override prefix on a split task is refused (@{tag}); the skill table routes each piece. "
            "Nothing was logged or sent.")
        return 2
    if not clean.strip():
        receipt.mark(out, code="bad_task")
        out("Refused: the task is empty. Nothing was logged or sent.")
        return 2
    if clean.lstrip().startswith("/"):
        receipt.mark(out, code="bad_task")
        out("Refused: a task can't start with / (claude could read it as a slash command). Nothing was logged or sent.")
        return 2
    if split.PLANNER not in roster.live:  # without a gate (direct calls): Claude plans every split
        receipt.mark(out, code="not_live")
        out(f"Refused: a split needs {split.PLANNER} live. Nothing was logged or sent.")
        return 2
    if project is not None:  # brief 29 (decision 12): taken as `sr route --project` is, every refusal before any row
        refused = _project_refusal(conn, project)
        if refused:
            receipt.mark(out, code=refused[0])
            out(f"Refused: {refused[1]}. Nothing was logged or sent.")
            return 2
    kept_spec = _spec_at_intake(project, config, out)  # brief 33.2 (decision 2): the split's copy, its pieces' too
    if kept_spec is False:
        return 2
    kept_instructions = _instructions_at_intake(project, config, out)  # lift brief 1, row 9: read once, before any row
    if kept_instructions is False:
        return 2
    kept_playbooks = _playbooks_at_intake(project, out)  # lift brief 1, row 10: before Jev
    if kept_playbooks is False:
        return 2
    choices = _model_choices(model_flags, effort_flags, _split_models_allowed, out)  # brief 33.3 (decision 4)
    if choices is False:
        return 2
    checker, state, note = _split_checker(available, roster)  # brief 24 (decision 4)
    task_id = ids.new_task_id()
    receipt.mark(out, task_id=task_id)
    secrets = _secrets(config)
    deps = _split_deps(config, roster, label=label, ask=ask, post=post, worker=worker, chatgpt=chatgpt,
                       codex_login=codex_login, fetch=fetch, close=close, sleep=sleep, clock=clock, wait=wait,
                       claude_ready=claude_ready, hindsight=hindsight, available=available, chatgpt_ready=chatgpt_ready,
                       loaded=loaded, cursor=cursor, cursor_ready=cursor_ready)
    with _hold_interrupts():  # the row is written whole, with its route, before anything is sent
        log.add_task(conn, task_id, clean, source, {"status": "not_asked", "tokens": 0}, mode="split", run=runs.me(),
                     project=project, models=choices or None,  # brief 33.3: the plan's and the join's choice
                     subagents=_subagents_snapshot())  # lift brief 3, row 4: the join's, and its pieces' below
        runs.adopt(task_id)  # brief 22 (decision 4): born with its run
        _keep_notes(conn, task_id, kept_notes, out)  # brief 30 (decision 4): the split's copy, its pieces' too
        _keep_spec(conn, task_id, kept_spec, out)  # brief 33.2 (decision 2.1): the split's copy, its pieces' too
        _keep_instructions(conn, task_id, kept_instructions, out)  # lift brief 1, row 9
        _keep_playbooks(conn, task_id, kept_playbooks, out)  # lift brief 1, row 10
        log.set_route(conn, task_id, agents=roster.names, agent=split.PLANNER, route_reason="split",
                      checker=checker, check_state=state, check_note=note)
    joined = f"{split.CHECKER} checks" if checker else f"unchecked: {note}"
    out(f"{task_id}: split: {split.PLANNER} plans 2 to 4 pieces, each with its team; you approve them; they run one "
        f"at a time; {split.PLANNER} joins the results; {joined}.")  # brief 29: a team per piece
    if project is not None:  # brief 29 (decision 12): file mode decided at intake, with Claude (the planner) as the agent;
        _file_mode_start(conn, task_id, project, split.PLANNER, files_ready, out)  # the copy is the split's own
    code = run_relay(conn, task_id, deps, secrets, out)
    row = log.get_task(conn, task_id)
    if row["status"] == "returned" and row["check_note"] == log.AWAITING_APPROVAL:
        return _approval(conn, row, deps, secrets, out)
    return code


@_releases_its_runs
def cmd_split_edit(words, *, piece, team=None, text=None, slots=None, conn, config, roster, environ, settings_paths, label,
                   ask=None,
                   post=None, worker=None, chatgpt=None, codex_login=None, fetch=None, close=None, sleep=None, clock=None,
                   wait=False, claude_ready=None, hindsight=None, available=None, chatgpt_ready=None, loaded=None,
                   cursor=None, cursor_ready=None, out=print):
    """`sr split --edit <n> --piece <k> [--team <team>] [-- <text>]` (brief 29, decision 8): change one piece of a plan
    that waits, with `--json` as every action. It takes the split's run, as `--go` does, so an edit and an approval
    never write the plan at once. Refusals write nothing: `wrong_state` (not at its plan, or another process holds it),
    `bad_task` (the text), `bad_preset` (a team not on this split's menu), `usage`."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    row = _task_target(conn, words, out, "split --edit")
    if row is None:
        return 2
    if _mode(row) != "split":
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is not a split task. Nothing was logged or sent.")
        return 2
    if not _take_run(conn, row, out, "be edited"):
        return 2
    if not (row["status"] == "returned" and row["check_note"] == log.AWAITING_APPROVAL):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} isn't waiting at its plan (it is {_status_word(row)}); a piece changes only before "
            "the approval. Nothing was logged or sent.")
        return 2
    plan = log.split_plan_of(row)
    if not re.fullmatch(r"[0-9]+", str(piece or "").strip()) or not 1 <= int(piece) <= len(plan["pieces"]):
        receipt.mark(out, code="usage")
        out(f"Refused: the plan has {len(plan['pieces'])} pieces; --piece is 1 to {len(plan['pieces'])}. Nothing was "
            "logged or sent.")
        return 2
    if team is None and text is None and not slots:
        receipt.mark(out, code="usage")
        out("Refused: give --team <team>, --slot <slot>=<agent>, or the new text after --. Nothing was logged or sent.")
        return 2
    deps = _split_deps(config, roster, label=label, ask=ask, post=post, worker=worker, chatgpt=chatgpt,
                       codex_login=codex_login, fetch=fetch, close=close, sleep=sleep, clock=clock, wait=wait,
                       claude_ready=claude_ready, hindsight=hindsight, available=available, chatgpt_ready=chatgpt_ready,
                       loaded=loaded, cursor=cursor, cursor_ready=cursor_ready)
    found = _apply_edit(conn, row, plan, int(piece), text, team, deps, out, slots=slots)
    if found is not None:
        receipt.mark(out, code=found[0])
        out(f"Refused: {found[1]}. Nothing was logged or sent.")
        return 2
    for line in _plan_screen(conn, log.get_task(conn, row["task_id"]), plan, deps, _secrets(config)):
        out(line)
    return 0


@_releases_its_runs
def cmd_split_go(words, *, conn, config, roster, environ, settings_paths, label, ask, post, worker, chatgpt=None,
                 codex_login=None, fetch=None, close=None, sleep=None, clock=None, wait=False, claude_ready=None,
                 hindsight=None, answer=None, skills=(), available=None, chatgpt_ready=None, loaded=None, cursor=None,
                 cursor_ready=None, out=print):
    """`sr split --go <n>`: a split waiting at its plan gets the approval (y/N/e, in a terminal); a split
    waiting for its pieces prints them and, once every piece is delivered or skipped, integrates."""
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    if not " ".join(words).strip():
        receipt.mark(out, code="usage")
        out("Refused: name the split: sr split --go <n> (the # in `sr log`). Nothing was logged or sent.")
        return 2
    row = _task_target(conn, words, out, "split --go")
    if row is None:
        return 2
    if _mode(row) == "split" and not _take_run(conn, row, out, "go on"):
        return 2
    if _mode(row) != "split":
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is not a split task. Nothing was logged or sent.")
        return 2
    if _claude_refusal(available, out):  # brief 29 (decision 11): Claude joins every split; --go gates as route does
        return 2
    secrets = _secrets(config)
    deps = _split_deps(config, roster, label=label, ask=ask, post=post, worker=worker, chatgpt=chatgpt,
                       codex_login=codex_login, fetch=fetch, close=close, sleep=sleep, clock=clock, wait=wait,
                       claude_ready=claude_ready, hindsight=hindsight, available=available, chatgpt_ready=chatgpt_ready,
                       loaded=loaded, cursor=cursor, cursor_ready=cursor_ready)
    if answer is not None or skills:  # brief 22 (decision 9): the approval by flag
        if not (row["status"] == "returned" and row["check_note"] == log.AWAITING_APPROVAL):
            receipt.mark(out, code="wrong_state")
            out(f"Refused: #{row['n']} isn't waiting at its plan (it is {_status_word(row)}). Nothing was logged or sent.")
            return 2
        return _answer_plan(conn, row, deps, secrets, out, answer, skills)
    if row["status"] == "returned" and row["check_note"] == log.AWAITING_APPROVAL:
        return _approval(conn, row, deps, secrets, out)
    if row["status"] == "returned" and (row["check_note"] or "").startswith(log.WAITING_PIECES):
        if _run_pieces(conn, row["task_id"], deps, secrets, out) == 130:  # brief 29 (decision 11): queued pieces first
            return 130
        return _split_advance(conn, log.get_task(conn, row["task_id"]), deps, secrets, out)
    receipt.mark(out, code="wrong_state")
    out(f"Refused: #{row['n']} is {_status_word(row)}; it isn't waiting for your approval or for its pieces. "
        "Nothing was logged or sent.")
    return 2


def _stage_call(task, step, ready=lambda: False, menu=None):
    """The prompt, call kind, web-search setting and search state for a stage or re-ask step. Search is decided
    by router/search.py (rules v2.22): on for Claude (behind the probe gate, `ready()`) and ChatGPT on every
    stage, since a relay stage carries no file; the prompt then carries the search line."""
    if _mode(task) == "plan":  # brief 33.1: the plan's own prompts on redteam's chain
        return _plan_stage_call(task, step, ready)
    stage = step.stage
    kind = "reask" if step.action == "reask" else "stage"
    agent = step.agent or stage.agent
    searching = search.state(task, kind=kind, role=stage.role, agent=agent, files=(), ready=ready)
    on = searching == search.ALLOWED
    deliverable_shape = getattr(stage, "input", None) == "task" and getattr(stage, "contract", None) == "deliverable"  # redteam's stage 1
    handoff = getattr(step, "handoff", False)  # rules v2.25: the build call on a project task
    view_build = versusfiles.builds_from_view(task, stage, agent)  # brief 29.1 (decision 9)
    if step.action == "reask" and view_build:  # the file contract asked for again, with the file view
        shape = f"{fileview.REASK_SHAPE}\n\n{context.HANDOFF_LINE}"
        prompt = relay.reask_prompt(stage.role, task["task"], step.result, step.missing, shape=shape, search=on)
        slot = versusfiles.slot_of(_versus_preset(task), step.n)
        prompt += "\n\n" + fileview.view_paragraph(log.project_of(task), filecalls._tests_words(task)) + "\n\n" + \
            fileview.render(versusfiles.view_facts(task, slot))
        return prompt, kind, "live" if on else "disabled", searching
    if view_build:
        slot = versusfiles.slot_of(_versus_preset(task), step.n)
        prompt = relay.file_view_build_prompt(task["task"], fileview.render(versusfiles.view_facts(task, slot)),
                                              project=log.project_of(task), tests_words=filecalls._tests_words(task),
                                              search=on)
        return prompt, kind, "live" if on else "disabled", searching
    if step.action == "reask":
        shape = (split.reask_shape(teams.menu_block(menu or [])) if stage.role == split.PLAN_ROLE
                 else relay.TASK_DELIVERABLE_LINE if deliverable_shape
                 else checking.label_example(relay.REVISE_REPLY_LABELED, len(step.against))
                 if stage.role == "revise" and isinstance(getattr(step, "against", None), tuple)
                 else None)  # brief 32 (decision 9): a lettered revise stage answers by label
        if handoff and stage.role == "execute":  # brief 29.1 (decision 8): collab's build on a project
            shape = f"{relay.EXECUTE_SHAPE_PROJECT}\n\n{context.HANDOFF_LINE}"
        elif handoff:  # the handoff shape is asked for again, after the stage's own
            shape = f"{shape if shape is not None else relay.INSTRUCTIONS.get(stage.role, '')}\n\n{context.HANDOFF_LINE}".strip()
        prompt = relay.reask_prompt(stage.role, task["task"], checking.without_next(step.result), step.missing,
                                    shape=shape, search=on)  # brief 33 (decision 6)
    elif stage.role == split.PLAN_ROLE:  # brief 29: the TEAMS list `menu` (router/teams.py) and, on a project, one paragraph
        prompt = split.plan_prompt(task["task"], teams.menu_block(menu or []), search=on,
                                   project=_plan_project_paragraph(task, agent))
    elif stage.role == split.INTEGRATE_ROLE:  # the pieces block from the stored plan, never stage 1's text
        prompt = split.integrate_prompt(task["task"], log.split_plan_of(task), search=on, handoff=handoff,
                                        project=log.project_of(task) is not None)
    else:
        prior = relay.without_file_blocks(step.prior) if stage.role == "review" and step.prior else step.prior
        prompt = relay.prompt_for(stage.role, task["task"], prior, search=on,
                                  task_alone=getattr(stage, "input", None) == "task",
                                  deliverable_shape=deliverable_shape, against=getattr(step, "against", None),
                                  handoff=handoff)
    prompt += _drafts(task, kind, stage.role)  # the connector brief (row 9)
    if nextsteps.asks_next(task, kind, role=stage.role):  # brief 33 (decision 5): a stage whose result is delivered
        prompt = f"{prompt}\n\n{checking.NEXT_LINE}"
    # `web_search` is ChatGPT's setting only; Claude's search comes from `searching` alone. Before rules v2.22 a
    # ChatGPT research, review or check stage searched; now every ChatGPT stage does, through the same state.
    return prompt, kind, "live" if on else "disabled", searching


def _versus_preset(task, deps=None):
    """A versus task's filled preset (its slots), for which copy a stage works in."""
    return presets.for_task(task, getattr(deps, "presets", None) or _presets_quietly())[0]


def _ready_once(deps):
    """The probe gate for this command, asked at most once (it runs `claude --version`). Without a
    gate (tests, or a command that has none) Claude's search stays off."""
    def ready(mode=None):  # mode search.WEB_FILES: the --web file probe's pass (D9)
        cache = getattr(deps, "claude_search_ok", None)
        if not isinstance(cache, dict):
            cache = {}
            try:
                deps.claude_search_ok = cache
            except AttributeError:
                pass
        if mode not in cache:
            check = getattr(deps, "claude_ready", None)
            cache[mode] = (bool(check(mode)) if mode else bool(check())) if check is not None else False
        return cache[mode]
    return ready


def _stop_chain(conn, task, step, secrets, out, preset=None):
    """The chain failed at stage n: the task is `failed` with the stage, and the owner gets every
    stage result so far (rules v2.12). When the stage that failed is the check stage, the result of
    the stage before is marked unchecked (rules v2.13). Exit 1."""
    task_id, stage, agent = task["task_id"], step.stage, step.agent or step.stage.agent
    calls = log.calls_for(conn, task_id)
    reason = safety.redact(step.reason + _after_takeover(calls[-1] if calls else None, calls), secrets)
    what = "split" if _mode(task) == "split" else "plan" if _mode(task) == "plan" else "relay"
    error = f"{what} failed at stage {step.n} ({stage.role} by {agent}): {reason}"
    at_check = preset is not None and preset.check_stage is not None and step.n == preset.check_stage.n
    revise = getattr(preset, "revise_stage", None) if preset is not None else None
    at_revise = revise is not None and step.n == revise.n  # rules v2.23: stage 1's build goes to the owner unchecked
    with _hold_interrupts():
        try:
            if at_check:
                log.set_check_state(conn, task_id, "unchecked", note=_check_stage_note(conn, task_id, step.n, agent))
            if at_revise:
                log.set_check_state(conn, task_id, "unchecked", note=_revise_stage_note(conn, task_id, revise))
            log.set_failed(conn, task_id, error, failed_stage=step.n)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
            return 1
    out(f"{what.upper()} FAILED at stage {step.n} ({stage.role} by {agent}): {safety.for_terminal(reason, secrets)}")
    if at_check:
        out(f"Stage {step.n - 1}'s result is unchecked.")
    if at_revise:
        out(f"Stage {revise.revise_of}'s result is unchecked.")
    _print_stages(conn, task_id, secrets, out)
    if what == "split" and step.n == 1:  # brief 29 (decision 12): a plan that stopped never runs; its copy goes
        _drop_split_copy(conn, task_id, out)
    if versusfiles.remove_all(conn, task_id):  # brief 29.1 (decision 9): a stopped versus is never resumed; both copies go
        out("Both candidates' copies are removed; the folder is as it was.")
    if what == "plan":  # brief 33.2 (decision 15, 33.1's D3): a failed plan's copy goes unless Resume can use it
        _plan_copy_after_stop(conn, task_id, preset, out)
    if what == "relay":  # Cleanup 3, row 2: the same rule as a routed task's fail (versus's copies are gone above)
        filecalls.after_fail(conn, task_id, preset, out)
    _project_entry(conn, task_id, out)  # rules v2.25: the stopped line
    return 1


def _plan_copy_after_stop(conn, task_id, preset, out):
    """Brief 33.2 (decision 15, 33.1's D3): a plan task that failed at a stage keeps its copy only when its newest call is
    a stopped Claude call Resume can make again in that copy (filecalls.build_call, through resume.decide); after a
    contract still missing past the re-ask, or a failed attack or check round nothing could take, the copy is removed
    and said. Discard stays available for a kept one."""
    row = log.get_task(conn, task_id)
    if row is None or not filecalls.active(row):
        return
    decided = resume.decide(row, log.calls_for(conn, task_id), live=None, preset=preset)
    if decided.ok and decided.substitute == "claude":
        out(f"Files: the copy is kept for sr resume {row['n']} (sr discard {row['n']} drops it).")
        return
    filecalls.remove_copy(conn, task_id)
    out("Files: the copy is removed; the folder is as it was.")


def _revise_stage_note(conn, task_id, revise):
    """Why the build is unchecked when the revise stage stopped (rules v2.23): only its builder could revise it."""
    calls = log.calls_for(conn, task_id)
    last = calls[-1] if calls else None
    built = relay.accepted(log.fallback_view(calls), revise.revise_of)
    who = built["agent"] if built is not None else "the builder"
    if last is not None and last["reason_code"] == plan_limit.CODE:
        return (f"revise stage {revise.n} stopped on {last['agent']}'s plan limit; only {who}, which built stage "
                f"{revise.revise_of}, can revise it; stage {revise.revise_of}'s result is unchecked")
    return f"revise stage {revise.n} gave no revision; stage {revise.revise_of}'s result is unchecked"


def _check_stage_note(conn, task_id, n, agent):
    """Why stage n-1's result is unchecked when check stage n stopped. On a plan limit whose other
    builder made the stage before, the resume is refused, and the note says so (rules v2.15)."""
    calls = log.calls_for(conn, task_id)
    last = calls[-1] if calls else None
    other = relay.other_builder(agent)
    before = relay.accepted(calls, n - 1)
    if (last is not None and last["reason_code"] == plan_limit.CODE and other is not None and before is not None
            and before["agent"] == other):
        return (f"check stage {n} stopped on {agent}'s plan limit; {other} made stage {n - 1}, so it can't take the "
                f"check; stage {n - 1}'s result stays unchecked")
    return f"check stage {n} gave no verdict; stage {n - 1}'s result is unchecked"


def _await_pick(conn, task, preset, secrets, out):
    """A review preset's chain is done: the task comes back to the owner awaiting their pick (the owner's D2),
    with no result chosen, and the owner sees each candidate with its reviewer's verdict and notes. Nothing
    more is sent to anyone. Exit 0."""
    task_id = task["task_id"]
    with _hold_interrupts():
        try:
            log.set_awaiting_pick(conn, task_id)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
            return 1
    row = log.get_task(conn, task_id)
    for line in _versus_lines(row, log.calls_for(conn, task_id), preset, secrets):
        out(line)
    return 0


def _versus_lines(row, calls, preset, secrets):
    """The candidates block (brief 9, phase E): each candidate with its reviewer's verdict and notes, A
    first, then the pick line: how to pick while it waits, or what the owner picked. Text made safe."""
    n, choice = row["n"], relay.picked(row)
    head = "awaiting your pick" if choice is None else f"picked {'none' if choice == 'none' else choice.upper()}"
    lines = [f"Task {n} · {row['preset']} · {head}", ""]
    found = relay.candidates(calls, preset)
    for c in found:
        lines += [f"{c.letter.upper()} — {c.agent} · reviewed by {c.reviewer}: {c.verdict.upper()}",
                  safety.for_terminal(c.text, secrets)]
        if c.missing:  # the build's `## Missing` section, under the deliverable, never part of it
            lines += [f"missing ({c.agent}):", safety.for_terminal(c.missing, secrets)]
        lines += [f"notes ({c.reviewer}):", safety.for_terminal(c.notes or "(none)", secrets), ""]
    if choice is None:
        lines.append(f"Pick: sr pick {n} a | b | none")
    elif choice == "none":
        lines.append("Picked: none. The task failed (no pick); both candidates are kept.")
    else:
        c = next(c for c in found if c.letter == choice)
        anyway = " (picked anyway)" if c.verdict == "fail" else ""
        lines.append(f"Picked: {choice.upper()} ({c.agent}), reviewed by {c.reviewer}: {c.verdict.upper()}{anyway}. "
                     "It is the task's result.")
    return lines


def _finish_by_tally(conn, task, preset, secrets, out, hindsight=None):
    """A vote chain's three answers are in (rules v2.24, decision 6): code counts them. A majority: the task is
    `done` and `passed`, its result byte for byte the first agreeing stage's stored text, its doer that stage's agent,
    no checker, check note `checked-by-vote <for>/<against>`. No majority: it waits for the owner's pick, as versus
    does (the same `returned` + `awaiting pick`). Every voter is shown, the dissent first. Nothing is sent. Exit 0."""
    task_id = task["task_id"]
    calls = log.calls_for(conn, task_id)
    counted = relay.tally([(s.n, relay.accepted(calls, s.n)["text"]) for s in preset.stages])
    with _hold_interrupts():
        try:
            if counted.winner is None:
                log.set_awaiting_pick(conn, task_id)
            else:
                won = relay.accepted(calls, counted.winner)
                log.set_tally(conn, task_id, agents=tuple({c["agent"] for c in calls}), agent=won["agent"],
                              result=won["text"], note=counted.note)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
            return 1
    row = log.get_task(conn, task_id)
    out("")
    for line in _vote_lines(row, log.calls_for(conn, task_id), preset, secrets):
        out(line)
    _project_entry(conn, task_id, out)  # brief 29.1 (decision 10): a vote on a project gets the router's one line
    _memory_store(conn, task_id, out, hindsight=hindsight, secrets=secrets)
    return 0


VOTE_PICKED = re.compile(r"picked (a|b|c|none); no majority")


def _vote_lines(row, calls, preset, secrets):
    """The vote block (decision 11): the answer and how it was decided, then every voter with its answer line,
    confidence when given, and `## Why`, the dissent first when there is a majority; then how to pick while it
    waits. Text made safe; nothing here was written by a model except the quoted answers and reasons."""
    n, found = row["n"], relay.voters(calls, preset)
    by_stage = {v.stage: v for v in found}
    picked = VOTE_PICKED.fullmatch(row["check_note"] or "")
    counted = relay.tally([(v.stage, v.text) for v in found]) if len(found) == len(preset.stages) else None
    if picked:
        head = f"picked {picked.group(1).upper() if picked.group(1) != 'none' else 'none'}; no majority"
    elif relay.awaiting_pick(row):
        head = "awaiting your pick (no majority)"
    elif counted is not None and counted.winner is not None:
        head = counted.note
    else:
        head = row["status"]
    lines = [f"Task {n} · {row['preset']} · {head}"]
    if picked and picked.group(1) != "none":
        v = next(v for v in found if v.letter == picked.group(1))
        lines.append(f"Answer: {safety.for_terminal(v.answer or '', secrets)} (picked {v.letter.upper()}; "
                     "no majority, unchecked)")
    elif picked:
        lines.append("Answer: none (picked none; no majority). Every answer is kept.")
    elif relay.awaiting_pick(row):
        lines.append("Answer: awaiting pick")
    elif counted is not None and counted.winner is not None:
        lines.append(f"Answer: {safety.for_terminal(by_stage[counted.winner].answer or '', secrets)} ({counted.note})")
    dissent = counted.dissent if counted is not None and counted.winner is not None else ()
    order = [by_stage[s] for s in dissent] + [v for v in found if v.stage not in dissent]
    for v in order:
        mark = " (dissent)" if v.stage in dissent else ""
        conf = f" · confidence {v.confidence}" if v.confidence is not None else ""
        lines += ["", f"{v.letter.upper()} — {v.agent}{mark}: {safety.for_terminal(v.answer or '(no answer line)', secrets)}"
                      f"{conf}",
                  f"why ({v.agent}):", safety.for_terminal(v.why or "(none)", secrets)]
    if relay.awaiting_pick(row):
        letters = " | ".join(v.letter for v in found)
        lines += ["", f"Pick: sr pick {n} {letters} | none"]
    return lines


def _pick_words(row, loaded):
    """`a|b|none` on versus, `a|b|c|none` on a three-voter tally (the letters a pick takes on this task)."""
    preset = presets.for_task(row, loaded)[0] if loaded is not None else None
    count = len(preset.stages) if preset is not None and preset.tallies else 2
    return "|".join([chr(ord("a") + i) for i in range(count)] + ["none"])


def _finish_by_stage(conn, task, step, secrets, out, hindsight=None):
    """The check stage met its contract: code reads the verdict from its `## Unresolved` (rules
    v2.13). The task's result is that stage's `## Deliverable` alone; the check is
    `checked-by-stage n` with the verdict in check_state, passed or failed. No fix round, and
    nothing is sent to anyone. Exit 0 on passed, 5 on failed, as for any check."""
    task_id = task["task_id"]
    verdict = relay.VERDICTS[step.stage.contract](step.result)
    deliverable = safety.redact(relay.check_parts(step.result)[0], secrets)
    with _hold_interrupts():
        try:
            log.set_done(conn, task_id, deliverable, None, check_state=verdict,
                         check_note=fallback.with_note(f"checked-by-stage {step.n}", log.calls_for(conn, task_id)))
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}, so this result was not saved.")
            return 1
    row = log.get_task(conn, task_id)
    out(f"{task_id} done, checked by stage {step.n} ({step.agent or step.stage.agent}):")
    _print_done(conn, row, secrets, out)
    _project_entry(conn, task_id, out)
    _memory_store(conn, task_id, out, hindsight=hindsight, secrets=secrets)  # rules v2.27
    return 5 if verdict == "failed" else 0


def _print_stages(conn, task_id, secrets, out):
    """Every stage result so far, oldest first: the heading, then the text."""
    described = relay.describe_calls(log.calls_for(conn, task_id))
    if not described:
        out("No stage produced a result.")
        return
    out("Every stage result so far:")
    for head, text in described:
        out(head)
        if text:
            out(safety.for_terminal(text, secrets))


def run_relay(conn, task_id, deps, secrets, out):
    """Run or continue a relay task's chain and its check, with Ctrl+C handled by the task's
    real state in the log, as `route` does."""
    _STAGE.update(task_id=None, kind=None, agent=None, stage=None, role=None)
    try:
        return _run_loop(conn, task_id, deps, secrets, out)
    except KeyboardInterrupt:
        return _after_interrupt(conn, task_id, secrets, out, hindsight=getattr(deps, "hindsight", None))


def _delivery(task, step):
    """The files this call gets: (source, relative name) pairs, from the task's copies, frames and
    pages (a PDF goes to ChatGPT as page images), plus, for the checker of make_media, the images
    Grok made. Empty when there is nothing."""
    if step.action in ("check", "recheck"):
        return _check_items(task)
    records = log.files_of(task)
    return media.layout(task["task_id"], records, agent=task["agent"]) if records else []


def _check_items(task):
    """What the checker of a task gets: the doer's files, and Grok's images for make_media."""
    outputs = media.outputs(task["task_id"]) if task["skill"] == "make_media" else []
    records = log.files_of(task)
    if not records and not outputs:
        return []
    return media.layout(task["task_id"], records, outputs=outputs, agent=task["checker"])


def _call_search(task, step, ready=lambda: False):
    """The search state of the call a check-loop step asks for (router/search.py): on research-build's
    fix round, by preset and role, whichever agent fixes; None everywhere else."""
    agent = task["agent"] if step.action in ("do", "fix") else task["checker"]
    return search.state(task, kind=step.action, role=None, agent=agent, files=_delivery(task, step), ready=ready)


def _plan_call(task, step, calls=(), searching=None):
    """The id, kind, agent, prompt and web-search setting of the call a step asks for. A task
    with files adds the files paragraph: where the copies are, that they are data, and which
    ones this agent cannot open (then its check is a sanity check only). On a relay task the
    check and re-check run with web search on (the result cites sources; the owner's choice 6) and
    the fix round also carries the result of the stage before, as data (rules v2.12). `searching` is
    the call's search state (_call_search): when allowed, a ChatGPT call runs with its search live."""
    task_id, text, skill = task["task_id"], task["task"], task["skill"]
    result = checking.without_next(step.result)  # brief 33 (decision 6): `## Next` never goes on to another call
    base = log.fallback_base(task_id, calls)  # after `sr fallback` the redo's rounds are <task>-fb1-c1, …
    is_relay = _mode(task) in ("relay", "split", "plan")  # a split's integration is checked like a relay result (D7)
    agent = task["agent"] if step.action in ("do", "fix") else task["checker"]
    on = searching == search.ALLOWED  # rules v2.22: from the call's search state alone, never the skill or the role
    web_search = "live" if on else "disabled"   # ChatGPT's setting; Grok ignores it, Claude's comes from `searching`
    no_tools = agent == "claude" and not on     # Claude without search: no tools beyond Read on a call with files
    claude_search = agent == "claude" and on
    can_browse = agent == "grok" or (agent == "chatgpt" and on)
    files_text = media.files_paragraph(agent, _delivery(task, step), notes=media.page_notes(log.files_of(task), agent))
    imagine = skill == "make_media" and agent == "grok"  # Grok makes the image and commits it
    prior = _prior_result(calls) if is_relay and step.action == "fix" else None
    prior_label, prior_lines = relay.NOTE_LABEL, None
    attacks = relay.attacks_for(task, calls) if is_relay else None  # redteam (rules v2.23): the checker gets it too
    priors = None  # brief 32 (decision 10): on a lettered task each labeled list is a block of its own
    if isinstance(attacks, tuple) and step.action == "fix":
        priors, prior_lines = relay.list_blocks(attacks), [checking.label_example(relay.REDTEAM_FIX_LINE_LABELED, len(attacks))]
    elif attacks is not None and step.action == "fix":  # decision 8: the attack list is the stage before
        prior, prior_label, prior_lines = attacks, relay.ATTACK_LIST_LABEL, [relay.REDTEAM_FIX_LINE]
    if _mode(task) == "split" and step.action == "fix":  # D8: the pieces block is the stage before
        plan = log.split_plan_of(task)
        prior, prior_label = split.pieces_text(plan["inputs"], plan["join"]), split.PIECES_LABEL
        prior_lines = [split.FIX_LINE]
    plan_lines = ()
    if _mode(task) == "plan":  # brief 33.1 (decisions 5 and 8): the plan's check line and facts; the fix keeps its shape
        facts, skeleton, has_command = _plan_facts(task)
        plan_record = plan_mod.record_of(task) or {}
        covers = bool(plan_mod.example_labels(plan_record))  # brief 33.2 (decision 6)
        revision = plan_mod.inherited_of(plan_record)  # brief 33.2 (decision 9)
        uncovered = plan_mod.uncovered_check_line(plan_mod.uncovered_of(result, plan_record)[0])
        plan_lines = (plan_mod.check_line(skeleton), *([uncovered] if uncovered else []), " ".join(facts))
        if step.action == "fix":
            keep = [plan_mod.KEEP_UNLESS_LINE] if revision is not None and _get_idea(task) is not None else []  # decision 12
            prior_lines = list(prior_lines or []) + [
                plan_mod.FIX_LINE, *keep, plan_mod.plan_form(covers, revision), plan_record.get("menu_text") or "",
                plan_mod.rules(skeleton, has_command, covers), " ".join(facts)]
    handoff = context.needs_handoff(task, agent)  # rules v2.25: the build call on a project task (never Grok)
    no_feed = checking.no_feed(task, agent, calls) and step.action in ("do", "fix")  # brief 24 (decision 9)
    # brief 24, the owner after F: the check and re-check of that work get the checker's line
    feed_check = checking.no_feed(task, task["agent"], calls) and step.action in ("check", "recheck")
    if step.action == "do" and step.missing:  # the doer's one contract re-ask: the task, its own result, the items
        prompt = relay.reask_prompt("build", text, result, step.missing, shape=context.HANDOFF_LINE, search=on)
        if files_text:
            prompt = f"{prompt}\n\n{files_text}"
        if no_feed:
            prompt = f"{prompt}\n\n{checking.NO_FEED_LINE}"
        prompt += _drafts(task, "do")  # the connector brief (row 9)
        if nextsteps.asks_next(task, "do"):  # brief 33 (decision 5): the re-ask's result is delivered as the doer's
            prompt = f"{prompt}\n\n{checking.NEXT_LINE}"
        return f"{base}{context.DO_REASK}", "do", agent, prompt, web_search
    if step.action == "do":
        prompt = f"{text}\n\n{files_text}" if files_text else text
        if skill == routing.FOLLOW_UP:  # brief 29.1 (decision 24): the follow-up's one line, before the deliverable line
            prompt = f"{prompt}\n\n{checking.FOLLOW_UP_LINE}"
        prompt = f"{prompt}\n\n{checking.DELIVERABLE_LINE}"  # brief 29.1 (decision 20): right after the task
        if on:  # D7: the general search line after the task
            prompt = f"{prompt}\n\n{checking.SEARCH_LINE_GENERAL}"
        if no_feed:  # brief 24 (decision 9): after the search line, before the image and handoff lines
            prompt = f"{prompt}\n\n{checking.NO_FEED_LINE}"
        if imagine:
            prompt = grok.make_media_prompt(task_id, prompt)
        if handoff:
            prompt = f"{prompt}\n\n{context.HANDOFF_LINE}"
        prompt += _drafts(task, "do")  # the connector brief (row 9): the form, before `## Next`
        if nextsteps.asks_next(task, "do"):  # brief 33 (decision 5): last of the doer's lines, off a project
            prompt = f"{prompt}\n\n{checking.NEXT_LINE}"
        return task_id, "do", agent, prompt, web_search
    judges_handoff = context.needs_handoff(task, task["agent"])  # rules v2.25: the build agent's result has the section
    judges_memory = _build_carried_memory(task, calls)  # rules v2.27: the build call got a memory block
    copy = _with_commands(filecalls.copy_kind(task), calls)  # brief 29.1 (decision 16): the doer had a copy of the project's files (brief 33.2
    # fix 1: "read", a read-only one)
    skipped = (split.skipped_check_line(log.split_plan_of(task))  # brief 29.1 (decision 7h): the join's checker is told
               if _mode(task) == "split" and log.project_of(task) else None)
    research_note = _preset_name(task) == RESEARCH_BUILD  # Proof 2's round 2: the note it was built from, unseen
    made = task["created_at"] if "created_at" in task.keys() else None
    sent_on = memory.sent_on(made) if made else None  # Proof 2's round 2: the task's own date; lift 1 rider 30: its zone
    if step.action == "check":
        prompt = checking.checker_prompt(text, result, no_tools=no_tools, can_browse=can_browse, files_text=files_text,
                                         relay=is_relay, claude_search=claude_search, search=on, attacks=attacks,
                                         handoff=judges_handoff, memory=judges_memory, no_feed=feed_check,
                                         could_search=_could_search(checking._result_call(task, log.fallback_view(calls))),
                                         copy=copy, skipped=skipped, research_note=research_note, sent_on=sent_on,
                                         plan_lines=plan_lines)
        return f"{base}-c1", "check", agent, prompt, web_search
    if step.action == "fix" and step.missing:  # a fix's one contract re-ask: the task, its own fix, the items
        shape = (plan_mod.reask_shape((plan_mod.record_of(task) or {}).get("menu_text") or "", one_step=False,
                                      labels=len(attacks) if isinstance(attacks, tuple) else None,
                                      covers=bool(plan_mod.example_labels(plan_mod.record_of(task))),
                                      revision=plan_mod.inherited_of(plan_mod.record_of(task)),
                                      idea=_get_idea(task) is not None)
                 if _mode(task) == "plan"  # brief 33.1: a plan's fix keeps the plan's shape
                 else checking.label_example(relay.REVISE_REPLY_LABELED, len(attacks)) if isinstance(attacks, tuple)
                 else relay.REVISE_REPLY if attacks is not None
                 else "")  # redteam keeps `## Answered` (brief 32: by label on a lettered task)
        if handoff:  # rules v2.25: the handoff shape too (alone on a routed project task)
            shape = f"{shape}\n\n{context.HANDOFF_LINE}".strip()
        prompt = relay.reask_prompt("revise", text, result, step.missing, shape=shape or None,
                                    search=searching == search.ALLOWED)
        prompt += _drafts(task, "fix")  # the connector brief (row 9)
        if nextsteps.asks_next(task, "fix"):  # brief 33 (decision 5)
            prompt = f"{prompt}\n\n{checking.NEXT_LINE}"
        return f"{base}{checking.FIX_REASK}", "fix", agent, prompt, web_search
    if step.action == "fix":
        reading = step.reading or checking.read_check(f"FIX\n{step.fix_list or ''}")  # brief 29.1 (decision 15)
        prompt = checking.fix_prompt(text, result, step.fix_list, files_text=files_text, prior=prior,
                                     prior_label=prior_label, search=searching == search.ALLOWED,
                                     prior_lines=prior_lines, count=True,
                                     after_notes=grok.imagine_instructions(task_id) if imagine else None,
                                     handoff=handoff, no_feed=no_feed, reading=reading,
                                     could_search=on or agent == "grok", copy=copy,
                                     unfinished=_preset_name(task) == "collab", priors=priors)
        prompt += _drafts(task, "fix")  # the connector brief (row 9)
        if nextsteps.asks_next(task, "fix"):  # brief 33 (decision 5): the fix round's result is delivered
            prompt = f"{prompt}\n\n{checking.NEXT_LINE}"
        return f"{base}-f1", "fix", agent, prompt, web_search
    view = log.fallback_view(calls)
    first = step.reading or checking.read_check((checking.first_check_row(calls) or {"text": ""})["text"])
    earlier = checking._by_kind(view, "recheck") if step.missing else None  # decision 15: its one re-ask
    prompt = checking.checker_prompt(text, result, no_tools=no_tools, can_browse=can_browse, files_text=files_text,
                                     relay=is_relay, claude_search=claude_search, search=on, attacks=attacks,
                                     handoff=judges_handoff, memory=judges_memory, no_feed=feed_check,
                                     could_search=_could_search(checking._by_kind(view, "fix")), copy=copy, first=first,
                                     reask=(step.missing, earlier["text"]) if earlier is not None else None,
                                     skipped=skipped, research_note=research_note, sent_on=sent_on, plan_lines=plan_lines)
    if earlier is not None:
        return f"{base}{checking.RECHECK_REASK}", "recheck", agent, prompt, web_search
    return f"{base}-c2", "recheck", agent, prompt, web_search


def _could_search(call):
    """Brief 29.1 (decision 16): whether the doer of the result being checked could search the web, from its call row:
    Grok always can; Claude or ChatGPT when the row's search state was allowed; Cursor never (no tools)."""
    if call is None:
        return False
    if call["agent"] == "grok":
        return True
    return (log.search_of(call) or {}).get("state") == search.ALLOWED


RESEARCH_BUILD = "research-build"  # Proof 2's round 2: its check and re-check get the research note line


def _preset_name(task):
    """The relay preset's name on a relay task, else None."""
    return task["preset"] if _mode(task) == "relay" and "preset" in task.keys() else None


def _build_carried_memory(task, calls):
    """Whether the build call's row says a memory block went with it (`sent` at least 1): then the checker gets the
    memory line (rules v2.27, Checking) and the same block, from that row, through context.attach."""
    if not log.tag_of(task) or not calls:
        return False
    build = _build_call(task, calls)
    record = log.call_memory_of(build) if build is not None else None
    return bool(record and record.get("sent"))


def _prior_result(calls):
    """On a relay task, the accepted result of the stage before the last one (what the last stage
    was built from), or None when there was no stage before."""
    results = relay.stage_results(calls)
    if not results:
        return None
    return results.get(max(results) - 1)


def _call_text(call):
    if call["kind"] in log.STAGE_KINDS:
        what = f"stage {call['stage']} re-ask" if call["kind"] == "reask" else f"stage {call['stage']}"
        return f"{call['call_id']} ({what}, {call['role']} by {call['agent']})"
    return f"{call['call_id']} ({call['kind']} by {call['agent']})"


def _search_record(searching, answer=None):
    """The search record a call row keeps: its state, and the queries Claude ran when its tool log
    reported them (more than search.MAX_SEARCHES is kept as it is: logged, never refused)."""
    if searching is None:
        return None
    record = {"state": searching}
    queries = getattr(answer, "queries", None)
    if queries is not None:
        record.update(queries=list(queries), count=len(queries))
    return record


def _send_local(conn, task, call_id, kind, prompt, deps, agent, call, *, secrets, out, files=(), stage=None, role=None,
                searching=None, context=None, memory=None, resume_of=None, choice=None):
    """Brief 22 (Phase 0 choice 1): the note of the call in flight beside the log, written before the call and removed once
    its row is written (or the call ends without one), so a process that dies during the call leaves `sr check` what it
    needs to write the process-ended stop. Then the call itself (_send_local_call)."""
    runs.note_call(task["task_id"], {"call_id": call_id, "kind": kind, "agent": agent, "stage": stage, "role": role,
                                     "search": _search_record(searching), "context": context, "memory": memory,
                                     "resume_of": resume_of})
    try:
        return _send_local_call(conn, task, call_id, kind, prompt, deps, agent, call, secrets=secrets, out=out,
                                files=files, stage=stage, role=role, searching=searching, context=context, memory=memory,
                                resume_of=resume_of, sent_at=log.stamp(), choice=choice)  # brief 29.1 (issue 8): when sent
    finally:
        runs.clear_call(task["task_id"], call_id)


def _send_local_call(conn, task, call_id, kind, prompt, deps, agent, call, *, secrets, out, files=(), stage=None, role=None,
                     searching=None, context=None, memory=None, resume_of=None, sent_at=None, choice=None):
    """One call to an agent that answers at once (Claude or ChatGPT), written to the log already
    finished. A Ctrl+C during a check, fix or re-check (or a relay stage after the first) leaves no
    row, so `sr check` runs that step again. `files` (media.layout pairs) go to the worker as copies
    for this call only; `stage` and `role` are set on a relay stage call.
    Returns None to continue the loop, or an exit code."""
    task_id = task["task_id"]
    abilities = _abilities_of(task, kind, agent, role, searching)  # lift brief 1, row 3: as of this call, kept on its row
    _STAGE.update(task_id=task_id, kind=kind, agent=agent, stage=stage, role=role)
    try:
        answer = call(prompt, files=files, tag=task_id) if files else call(prompt)
        text = safety.redact(answer, secrets)
    except KeyboardInterrupt:
        raise
    except Exception as e:
        abilities = _with_subagents(abilities, getattr(e, "answer", None))  # lift brief 3, row 5
        _STAGE.update(task_id=None, kind=None, agent=None, stage=None, role=None)
        # brief 24 (C5): every agent's failure reaches here as a SafeError (the workers wrap them); anything else is an
        # error in the router's own code, `internal_error`, never taken over
        code = getattr(e, "code", None) if isinstance(e, safety.SafeError) else takeover.INTERNAL
        return _call_failed(conn, task_id, call_id, kind, agent, safety.redact(_describe(e), secrets), secrets, out,
                            stage=stage, role=role, reason_code=code, searching=searching, context=context, memory=memory,
                            served=getattr(e, "served", None) or getattr(getattr(e, "answer", None), "served", None),
                            resume_of=resume_of, sent_at=sent_at,
                            deps=deps, choice=choice, abilities=abilities,  # rules v2.28: a Cursor failure keeps what answered
                            answer=getattr(e, "answer", None))  # lift brief 1, L1: a refused change keeps its commands
    _STAGE.update(task_id=None, kind=None, agent=None, stage=None, role=None)
    abilities = _with_subagents(abilities, answer)  # lift brief 3, row 5
    with _hold_interrupts() as held:  # the row is written whole
        row = log.get_task(conn, task_id)
        if row["status"] not in ("queued", "sent"):
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(row)}, so this answer was not saved:")
            out(safety.for_terminal(text, secrets))
            return 1
        verdict = checking.verdict_for(kind, text, log.calls_for(conn, task_id)) if kind in ("check", "recheck") else None
        if getattr(answer, "cwd", None) and context is not None:  # brief 29.1 (issue 2): a call in the copy says so
            context = {**context, "cwd": answer.cwd, "tools": getattr(answer, "tools", None)}
        if getattr(answer, "file_outcome", None) is not None and context is not None:  # brief 29.1 (decision 9)
            context = {**context, "files": answer.file_outcome}
        log.add_call(conn, call_id, task_id, kind, agent, status="done", text=text, verdict=verdict, stage=stage, role=role,
                     search=_search_record(searching, answer), context=context, memory=memory, resume_of=resume_of,
                     served=getattr(answer, "served", None),  # rules v2.28: a Cursor answer carries its served record
                     tests=getattr(answer, "tests", None), sent_at=sent_at,  # brief 28: a file-mode build call's tests
                     abilities=abilities,  # lift brief 1, row 3
                     commands=_commands_record(conn, task_id, answer, secrets, agent),  # lift brief 1, row 4
                     page_reads=_page_reads_record(answer, secrets),  # lift brief 1, row 6
                     **_choice_columns(choice))  # brief 33.3 (decision 7): the model asked, its effort and time limit
    if held.pressed:
        raise KeyboardInterrupt
    return None


def _installed_versions():
    """The installed agents' versions the abilities are judged on (lift brief 1, row 3), read at each call (Claude Code
    updates itself between calls): Claude Code's from `claude --version`; "unknown" when it can't be read."""
    found = {}
    for agent in ("claude", "chatgpt"):  # lift brief 2, row 2: ChatGPT's abilities read the installed Codex
        try:
            found[agent] = probes.agent_version(agent)
        except Exception:  # noqa: BLE001 (a version that can't be read is "unknown", never a stopped call)
            found[agent] = "unknown"
    return found


def _probe_data():
    try:
        data = json.loads(PROBE_STATE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _abilities_of(task, kind, agent, role=None, searching=None):
    """Lift brief 1, row 3 (2.60, Roles and abilities): this call's role, the abilities it asks, those on and why the
    others are off, as of now: the role table, the agent's proof on its installed version, and the task's own rules."""
    if agent not in ("claude", "chatgpt", "cursor"):
        return None
    facts = {"project": log.project_of(task), "file_mode": filecalls.active(task), "no_files": filecalls.read_only(task),
             "web": bool(task["web"]) if "web" in task.keys() else False,
             "subagents": log.subagents_of(task)}  # lift brief 3, row 4: asked only when the task's snapshot is on
    found = roles.abilities_for(agent, kind, role, mode=_mode(task), task=facts, state=_probe_data(),
                                versions=_installed_versions())
    if searching is not None and "search" in found["asked"]:  # the call's own search decision (router/search.py) wins
        found["on"] = [a for a in found["on"] if a != "search"]
        found["off"].pop("search", None)
        if searching == search.ALLOWED:
            found["on"].append("search")
        elif searching == search.OFF_FILE:
            found["off"]["search"] = "a file call without --web has no search"
        else:  # a probe not passed: said in the card's words
            found["off"]["search"] = {search.OFF_PROBE: "Claude's search check hasn't passed on this Claude Code",
                                      search.OFF_WEB_FILES: "Claude's --web file check hasn't passed on this Claude Code",
                                      }.get(searching, searching)
    return found


COMMANDS_READY = None  # lift brief 1, row 4: main sets the commands check's gate; None keeps commands off (tests, reads)
CODEX_BUILD_READY = None  # lift brief 2, row 4: ChatGPT's build check's gate, the same way
CODEX_JUDGE_READY = None  # lift brief 2, row 7: ChatGPT's read-only check's gate, the same way
PAGES_READY = None     # lift brief 1, row 6: the page-read check's gate, the same way
SUBAGENTS_READY = None  # lift brief 3, row 3: Claude's sub-agent check's gate, the same way


def _commands_gate(out):
    """Lift brief 1, row 4: the commands check a command's builder calls ask; it runs itself (one Claude call) when the
    installed Claude Code has no pass, one Claude probe at a time by the lock beside the log."""
    return probes.key_gate(PROBE_STATE, commands_probe.KEY, commands_probe.WORDS, folder=DB_PATH.parent / runs.FOLDER_NAME,
                           out=out, check=lambda: commands_probe.probe(environ=os.environ))


def _pages_gate(out):
    """Lift brief 1, row 6: the page-read check a command's builder calls ask, as the commands check's."""
    return probes.key_gate(PROBE_STATE, pages_probe.KEY, pages_probe.WORDS, folder=DB_PATH.parent / runs.FOLDER_NAME,
                           out=out, check=lambda: pages_probe.probe(environ=os.environ))


def _subagents_gate(out):
    """Lift brief 3, row 3: the sub-agent check a builder call with helpers on asks, as the commands check's."""
    return probes.key_gate(PROBE_STATE, subagents_probe.KEY, subagents_probe.WORDS,
                           folder=DB_PATH.parent / runs.FOLDER_NAME, out=out,
                           check=lambda: subagents_probe.probe(environ=os.environ))


def _codex_build_gate(out, model):
    """Lift brief 2, row 4: ChatGPT's build check a command's ChatGPT builder calls ask; it runs itself (one ChatGPT call)
    when the installed Codex has no pass, one ChatGPT probe at a time by its own lock."""
    return probes.key_gate(PROBE_STATE, codex_build_probe.KEY, codex_build_probe.WORDS, agent="chatgpt",
                           folder=DB_PATH.parent / runs.FOLDER_NAME, out=out,
                           check=lambda: codex_build_probe.probe(model=model, environ=os.environ))


def _codex_judge_gate(out, model):
    """Lift brief 2, row 7 (C2): ChatGPT's read-only check, as its build check's gate."""
    return probes.key_gate(PROBE_STATE, codex_judge_probe.KEY, codex_judge_probe.WORDS, agent="chatgpt",
                           folder=DB_PATH.parent / runs.FOLDER_NAME, out=out,
                           check=lambda: codex_judge_probe.probe(model=model, environ=os.environ))


def _reads_copy(agent):
    """`filecalls.READERS` (lift brief 2, row 7): whether `agent` judges in its copy now, from the proof on record:
    ChatGPT once its read-only check passed on the installed Codex."""
    return agent == "chatgpt" and roles.proven("chatgpt", "files_read", _probe_data(), _installed_versions(),
                                                role="judge")[0]


def _chatgpt_judges(task, kind, role):
    """Lift brief 2, row 7: before a ChatGPT judge call's prompt is put together, whether it reads its copy with its
    read-only shell; its check runs first through the gate when this Codex has none."""
    if not filecalls.active(task) or filecalls.read_only(task) or not filecalls.judges(kind, role):
        return False
    return _ability_on(task, kind, role, "files_read", CODEX_JUDGE_READY, agent="chatgpt")


def _writes_copy(agent):
    """`filecalls.WRITERS` (lift brief 2, row 4): whether `agent` writes its copy now, from the proof on record (never a
    probe run): ChatGPT once its build check passed on the installed Codex."""
    return agent == "chatgpt" and roles.proven("chatgpt", "files_write", _probe_data(), _installed_versions())[0]


def _chatgpt_builds(task, kind, role):
    """Lift brief 2, row 4: before a ChatGPT call's prompt is put together, whether it builds in its copy: a builder call
    on a file-mode task (never `--no-files`, a plan's or a split's join), its build check run first through the gate
    when this Codex has none. The prompt's blocks and the call's wrap read the same answer from the proof on record."""
    if not filecalls.active(task) or filecalls.read_only(task) or _mode(task) == "plan":
        return False
    if not (kind in ("do", "fix") or (kind in log.STAGE_KINDS and role in filecalls.BUILD_ROLES)):
        return False
    return _ability_on(task, kind, role, "files_write", CODEX_BUILD_READY, agent="chatgpt")


def _ability_on(task, kind, role, ability, gate, agent="claude"):
    """Whether this call gets `ability` (lift brief 1): its role asks it, the task allows it, and the agent proved it on
    the installed version; a proof not yet run is run now through `gate` (None: off)."""
    record = _abilities_of(task, kind, agent, role)
    if record is None or ability not in record["asked"]:
        return False
    if ability in record["on"]:
        return True
    why = record["off"].get(ability) or ""
    if gate is None or why in roles.TASK_WHYS:
        return False
    ok, _ = gate()
    return bool(ok)


def _with_subagents(abilities, answer):
    """Lift brief 3, row 5 (Q14): a call that asked for sub-agents keeps `subagents {used, max, refused}` beside the
    ability, from what its watcher counted (None when they were off for it: its check, the task's rules)."""
    if not abilities or "subagents" not in abilities.get("asked", []):
        return abilities
    found = getattr(answer, "subagents", None) if "subagents" in abilities.get("on", []) else None
    return {**abilities, "subagents": found}


def _subagents_for(task, kind, role):
    """Lift brief 3, row 4: the most this Claude call may start (its task's snapshot), or None: a builder call in a copy
    whose task turned helpers on, once Claude's sub-agent check passed (run first through its gate when this Claude Code
    has none). A check failed or not run means the builder runs without them, never a refusal."""
    found = log.subagents_of(task)
    if not roles.subagents_on({"subagents": found}):
        return None
    if not _ability_on(task, kind, role, "subagents", SUBAGENTS_READY):
        return None
    most = found.get("max") if isinstance(found, dict) else None
    return most if isinstance(most, int) and most >= 1 else settings.SUBAGENTS_DEFAULT_MAX


def _task_domains(conn, task):
    """The task's command_domains: read at its first commands call and kept on its file record [my call], so a change made
    while it runs never changes it."""
    found = filecalls.record(task) or {}
    if isinstance(found.get("domains"), list):
        return tuple(found["domains"])
    domains = sandbox_settings.domains()
    try:
        log.update_project_files(conn, task["task_id"], domains=domains)
    except log.StateError:
        pass
    return tuple(domains)


def _commands_record(conn, task_id, answer, secrets, agent="claude"):
    """Lift brief 1, row 4: a builder call's commands file and its row's record ({ran, failed, file}); a process that
    outlived its sweep turns commands off on this Claude Code version. None for a call that had no commands. Lift brief
    2, rows 4 and 7: ChatGPT's builder and judge calls too (`<NN>-commands-chatgpt.txt`); a ChatGPT survivor turns its
    build check off on that Codex version."""
    found = getattr(answer, "commands", None)
    if getattr(answer, "survivors", None):
        if agent == "chatgpt":
            probes.record_failure(PROBE_STATE, codex_build_probe.KEY, _installed_versions().get("chatgpt", "unknown"),
                                  probes.RAN_FAILED, "a process outlived the call's sweep")
            search.clear(PROBE_STATE, key=codex_build_probe.KEY)
        else:
            probes.record_survivor(PROBE_STATE, _installed_versions()["claude"])
    if found is None:
        return None
    folder = rounds.log_folder(conn)
    order = len(log.calls_for(conn, task_id)) + 1
    name = (commandlog.write(folder, task_id, order, commandlog.render(found, secrets), agent=agent)
            if folder is not None else None)
    record = commandlog.record(found, name)
    if getattr(answer, "survivors", None):
        record["survivors"] = len(answer.survivors)
    return record


def _page_reads_record(answer, secrets):
    """Lift brief 1, row 6: each page a builder call read (its address, redacted, and the size that came back)."""
    found = getattr(answer, "page_reads", None)
    if found is None:
        return None
    return [{"url": safety.redact(p["url"], secrets), "chars": p["chars"], "error": p["error"]} for p in found]


def _with_commands(copy, calls):
    """Lift brief 1, row 4: "commands" for the checker's facts line when a build call of the task ran with commands on
    (its abilities, as it ran); else the copy kind as it was."""
    if copy is True and any("commands" in ((log.call_abilities_of(c) or {}).get("on") or []) for c in calls):
        return "commands"
    return copy


def cmd_commands(words, *, add=None, remove=None, out=print):
    """`sr commands domains [--add <host> | --remove <host>] [--json]` (lift brief 1, row 4; rules 2.60, Commands): the
    sites a builder's commands may reach, with each change kept with its time. Exit 0 (listed, or changed as asked), or 2
    refused with nothing written: `bad_domain` (a scheme, a port, a path, `*`, an IP address, `localhost`, no dot) or
    `usage`."""
    if words != ["domains"] or (add is not None and remove is not None):
        receipt.mark(out, code="usage")
        out("Usage: sr commands domains [--add <host> | --remove <host>] [--json]")
        return 2
    if add is not None or remove is not None:
        try:
            found, changed = sandbox_settings.change(add=add, remove=remove)
        except ValueError as e:
            receipt.mark(out, code="bad_domain")
            out(f"Refused: {add if add is not None else remove}: {e}. Nothing was written.")
            return 2
        except settings.SettingsError as e:
            receipt.mark(out, code="setup")
            out(f"Refused: {e}. Nothing was written.")
            return 2
        verb = "added" if add is not None else "removed"
        out(f"{add if add is not None else remove} {verb}." if changed else "Already as asked; nothing was written.")
    found = sandbox_settings.domains()
    changes = settings.read().get(sandbox_settings.CHANGES_KEY) or []
    receipt.attach(out, domains=found, changes=changes)
    out("Commands may reach: " + (", ".join(found) if found else "no site"))
    return 0


def _auto_commands_words():
    """Lift brief 1, row 4 (the grill's Q4): Auto's dry run says whether its steps' builds run commands, read from the
    proof as it stands (the dry run never runs a check): "commands on", "commands on once …", or "commands off: <why>"."""
    ok, why = roles.proven("claude", "commands", _probe_data(), _installed_versions())
    if ok:
        return "commands on"
    if why.endswith("hasn't run yet"):
        return "commands on once Claude's commands check passes (it runs itself before the first step's build)"
    return f"commands off: {why}"


def _less_line_for(call):
    """`sr show`'s line for a call that ran with less than its role allows (lift brief 1, row 3), or None."""
    return roles.less_line(log.call_abilities_of(call))


def _choice_columns(choice):
    """Brief 33.3 (decision 7): the call row's model, effort and time limit from its choice; nothing without one."""
    if choice is None:
        return {}
    return {"model": choice.model, "effort": choice.effort, "time_limit": choice.timeout}


def _call_failed(conn, task_id, call_id, kind, agent, error, secrets, out, *, stage=None, role=None,
                 reason_code=None, searching=None, context=None, memory=None, served=None, resume_of=None, deps=None,
                 sent_at=None, choice=None, abilities=None, answer=None):
    """A call that failed or couldn't be made, logged as a failed call row with its reason code
    (plan_limit, or none). The task fails when it was the first call; otherwise the row lets the
    loop (or the relay runner) end in the right row. Since build brief 7 a failed first call leaves
    its row too, so a plan limit there can be resumed. Build brief 24 (decision 6): with a gate, a failed first call
    leaves the task open, so the loop asks the takeover first; nobody taking it over fails the task there."""
    with _hold_interrupts():
        log.add_call(conn, call_id, task_id, kind, agent, status="failed", text=error, stage=stage, role=role,
                     reason_code=reason_code, search=_search_record(searching), context=context, memory=memory, served=served,
                     resume_of=resume_of, sent_at=sent_at, abilities=abilities, **_choice_columns(choice),
                     commands=_commands_record(conn, task_id, answer, secrets, agent) if answer is not None else None,
                     page_reads=_page_reads_record(answer, secrets) if answer is not None else None)
    if reason_code == models.CREDITS:  # brief 33.3 (decision 6): the stop that turns Fable off
        _credits_stop(task_id, out)
    if kind == "do" and not _takes_over(deps):
        return _fail(conn, task_id, error, secrets, out)
    return None


# ---------- connectors (the connector brief, rows 5 and 6): intake, the plan call, the read round ----------

def _connector_limits():
    return {"calls": settings.connector_setting("connector_calls_max")[0],
            "data": settings.connector_setting("connector_data_max")[0],
            "code": settings.connector_setting("connector_code_max")[0]}


def _connectors_at_intake(names, config, out):
    """The task's connectors as of intake ({name: {"tools": {tool: snapshot}}}), None without `--connector`, or False
    refused with nothing written: a name twice (`usage`), unknown (`bad_connector`), down (`connector_down`, its check
    run now, never cached), or with no tool allowed (`connector_refused`). Each allowed tool keeps its kind, its
    description and its hash as allowed, the server's read-only mark, its input schema and an auto tool's pins, so a
    mid-task change in the file never changes a running task."""
    if not names:
        return None
    names = list(names)
    if len(set(names)) != len(names):
        receipt.mark(out, code="usage")
        out("Refused: a connector goes once per task (--connector <name> once each). Nothing was logged or sent.")
        return False
    secrets, found = _secrets(config), {}
    for name in names:
        try:
            record = connectors.check(name, env_path=ENV_PATH, run_folder=DB_PATH.parent / runs.FOLDER_NAME)
            entry = connectors.load()["connectors"][name]
        except connectors.Refused as e:
            receipt.mark(out, code=e.code)
            out(f"Refused: {safety.one_line(e.why)}. Nothing was logged or sent.")
            return False
        if record["state"] == "down":
            receipt.mark(out, code="connector_down")
            out(f"Refused: the connector {name} is down: {safety.one_line(record['why'], secrets)}. Nothing was logged or "
                "sent.")
            return False
        if record.get("drift"):
            out(f"{name}: its tools changed since they were allowed ({'; '.join(record['drift'])}); a changed tool stays "
                f"off until `sr connectors tools {name} --allow` again.")
        live = {t["name"]: t for t in record.get("live") or []}
        tools = {}
        for tool_name, t in sorted((entry.get("tools") or {}).items()):
            if t.get("kind") == "off" or tool_name not in live:
                continue
            tools[tool_name] = {"kind": t["kind"], "description_sha256": t.get("description_sha256"),
                                "read_only": bool(t.get("read_only")),
                                "description": safety.redact(live[tool_name].get("description") or "", secrets),
                                "input_schema": live[tool_name].get("inputSchema") or {},
                                **({"pins": t["pins"]} if t.get("pins") else {})}
        if not tools:
            receipt.mark(out, code="connector_refused")
            out(f"Refused: the connector {name} has no tool allowed (sr connectors tools {name} --allow <tool>=read). "
                "Nothing was logged or sent.")
            return False
        found[name] = {"tools": tools}
    return found


def _chatgpt_can(deps):
    found = getattr(deps, "available", None)
    return getattr(deps, "chatgpt", None) is not None and (found is None or found("chatgpt").available)


def _connector_plan_call(conn, task, call_id, agent, deps, secrets, out, *, resume_of=None, reask=False):
    """One plan call (kind `tools`): the router notes, the task, the allowed tools and the form; nothing else."""
    snap = log.connectors_of(task)
    lead, record = notes.for_call(rounds.log_folder(conn), task, agent, kind=toolplan.CALL_KIND)
    builder = toolplan.reask_prompt if reask else toolplan.prompt
    prompt = builder(task["task"], snap, _connector_limits(), lead=lead)
    rounds.keep_prompt(conn, task["task_id"], call_id, toolplan.CALL_KIND, agent, prompt, secrets)
    sender = _send_claude if agent == "claude" else _send_chatgpt
    return sender(conn, task, call_id, toolplan.CALL_KIND, prompt, deps, secrets=secrets, out=out,
                  context={"notes": record} if lead else None, resume_of=resume_of)


def _connector_round(conn, task_id, deps, secrets, out):
    """Before the build (the connector brief, rows 5 and 6): whatever of the plan round is missing, never a part twice.
    The plan call (Claude), its one contract re-ask, its one takeover by ChatGPT when it stops; then the planned calls
    logged (allowed, refused, left out) and the reads run. None: the build goes on; `_TOOK`: a call was made and the
    loop goes round; an exit code: the task ended or came back here."""
    task = log.get_task(conn, task_id)
    if task is None or task["status"] not in ("queued", "sent"):
        return None
    snap = log.connectors_of(task)
    if not snap:
        return None
    if log.connector_calls_for(conn, task_id):  # the plan was read and logged once: only reads may be left
        return _connector_reads(conn, task, deps, secrets, out)
    calls = log.calls_for(conn, task_id)
    tools_calls = [c for c in calls if c["kind"] == toolplan.CALL_KIND]
    last = tools_calls[-1] if tools_calls else None
    if last is None:
        code = _connector_plan_call(conn, task, f"{task_id}-tools", "claude", deps, secrets, out)
        return _TOOK if code is None else code
    if last["status"] != "done":
        why = safety.one_line((last["text"] or "the call failed").strip(), secrets)[:300]
        if (takeover.code_of(last) in takeover.COVERED and not takeover.is_takeover(last) and not takeover.used(calls)
                and last["agent"] == "claude" and _chatgpt_can(deps)):
            out(f"Tools · Claude stopped ({why}); ChatGPT takes the plan call over, once.")
            code = _connector_plan_call(conn, task, takeover.call_id(last["call_id"]), "chatgpt", deps, secrets, out,
                                        resume_of=last["call_id"])
            return _TOOK if code is None else code
        if last["reason_code"] == state.PROCESS_ENDED:
            return None
        return _fail(conn, task_id, f"the connector plan call stopped: {why}", secrets, out)
    reading = toolplan.read(last["text"], snap, _connector_limits())
    if not reading.ok:
        if not any(c["call_id"].endswith(toolplan.REASK) for c in tools_calls):
            out(f"The plan call missed its contract ({reading.why}); re-asked once.")
            code = _connector_plan_call(conn, task, f"{task_id}{toolplan.REASK}", last["agent"], deps, secrets, out,
                                        reask=True)
            return _TOOK if code is None else code
        why = f"returned: the connector plan call missed its contract after the re-ask ({reading.why}); nothing was fetched"
        with _hold_interrupts():
            log.set_returned(conn, task_id, why, reason_code="contract_miss")
        receipt.mark(out, code="contract_miss")
        out(f"{task_id} {why}. Send it again.")
        return 4
    if reading.none:
        return None
    with _hold_interrupts():
        for p in reading.planned:
            log.add_connector_call(conn, task_id, p.connector, p.tool, p.kind, p.args, state=p.state, why=p.why)
    allowed = sum(1 for p in reading.planned if p.state == "allowed")
    out(f"Connectors: {allowed} call(s) planned" + "".join(
        f"; {p.connector} {p.tool} {p.state.replace('_', ' ')}: {p.why}" for p in reading.planned if p.state != "allowed"))
    return _connector_reads(conn, log.get_task(conn, task_id), deps, secrets, out)


def _drafts(task, kind, role=None):
    """The connector brief (row 9): the `## Drafts` form line on a prompt whose result can be delivered, on a task with a
    write or auto tool; "" on every other prompt, so a task with no connector is byte for byte as before."""
    return f"\n\n{connread.DRAFTS_LINE}" if connread.asks_drafts(task, kind, role) else ""


def _connector_writes(conn, task_id, secrets, out):
    """Row 9: the one write round, after a passed or fixed check (connread.writes). A failed write never fails the task."""
    task = log.get_task(conn, task_id)
    if task is None or not log.connectors_of(task):
        return
    connread.writes(conn, task, env_path=ENV_PATH, secrets=secrets, out=out)


def cmd_connectors_write(conn, words, *, run=None, skip=None, secrets=(), out=print):
    """`sr connectors write <task> --run <k> | --skip <k>` (row 9): the owner's click on one waiting write, the exact
    call as it was built and logged. Exit 0, or 2 refused (`wrong_state`, `usage`) with nothing sent."""
    if len(words) != 1 or (run is None) == (skip is None):
        receipt.mark(out, code="usage")
        out("Refused: sr connectors write <task> --run <k> | --skip <k>. Nothing was sent.")
        return 2
    row, why, code = log.find_task(conn, str(words[0]))
    if row is None:
        receipt.mark(out, code=code or "unknown_task")
        out(f"Refused: {safety.one_line(why or 'no such task')}. Nothing was sent.")
        return 2
    receipt.mark(out, task_id=row["task_id"])
    k = run if run is not None else skip
    found = next((r for r in log.connector_calls_for(conn, row["task_id"]) if r["k"] == k), None)
    if found is None or found["state"] != "waiting":
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} has no write {k} waiting (it is {found['state'] if found else 'not there'}). "
            "Nothing was sent.")
        return 2
    if skip is not None:
        log.finish_connector_call(conn, row["task_id"], k, state="skipped", why="skipped by you")
        out(f"#{row['n']}: write {k} skipped.")
        return 0
    connread.make_write(conn, row, found, env_path=ENV_PATH, secrets=secrets, out=out)
    done = next(r for r in log.connector_calls_for(conn, row["task_id"]) if r["k"] == k)
    out(f"#{row['n']}: write {k} {done['state']}" + (f" ({done['result_id']})" if done["result_id"] else "")
        + (f": {done['why']}" if done["why"] else "") + ".")
    out(connread.RISK_LINE)
    return 0


def _connector_reads(conn, task, deps, secrets, out):
    """Row 6: the read round (connread.run_reads): each allowed read, once, in plan order. A Grok doer whose prompt the
    block would push past its limit comes back `too_long`, as a task built from an earlier result does: the block is
    never cut."""
    if any(r["state"] == "allowed" and r["kind"] == "read" for r in log.connector_calls_for(conn, task["task_id"])):
        connread.run_reads(conn, task, env_path=ENV_PATH, secrets=secrets, out=out)
    if task["agent"] == "grok" and not any(c["kind"] == "do" for c in log.calls_for(conn, task["task_id"])):
        prompt = _plan_call(task, checking.Step("do"))[3]
        block = connread.render(conn, task)
        most = settings.grok_prompt_limit()[0]
        if block and len(prompt) + 2 + len(block) > most:
            why = (f"returned: too long for grok: with the connector data its prompt would be "
                   f"{len(prompt) + 2 + len(block):,} characters ({len(prompt):,} without it); grok's limit is {most:,}, "
                   "and connector data is never cut to fit")
            with _hold_interrupts():
                log.set_returned(conn, task["task_id"], why, reason_code="too_long")
            receipt.mark(out, code="too_long")
            out(f"{task['task_id']} {why}.")
            return 4
    return None


def _swap_sentence(conn, task, call_id, kind, role, agent, prompt, versus=False):
    """Cleanup 3, row 3 (L2-2): (the prompt with its build paragraph's commands form, None), or (the prompt as built, the
    FileCallError) when the paragraph wasn't found once (`filecalls.with_commands`): never silent."""
    try:
        return filecalls.with_commands(conn, task, call_id, kind, role, agent, prompt, versus=versus), None
    except filecalls.FileCallError as e:
        return prompt, e


def _as_sent(conn, task, call_id, original, prompt, refused, call, secrets):
    """Cleanup 3, row 3: a swap that missed makes the call one that fails before anything is sent, so the task stops as
    any failed call does; otherwise (Q-A) the prompt as sent, when the sender added a line, is written over the file its
    first save wrote (`rounds.rekeep_prompt`)."""
    if refused is not None:
        def never_sent(*args, **kwargs):
            raise refused
        return never_sent
    if prompt != original:
        rounds.rekeep_prompt(conn, task["task_id"], call_id, prompt, secrets)
    return call


def _send_claude(conn, task, call_id, kind, prompt, deps, *, secrets, out, web_search="disabled", files=(),
                 stage=None, role=None, searching=None, limited=False, context=None, memory=None, resume_of=None):
    """One Claude call. Claude's search comes only from router/search.py's state (`search`), never from
    `web_search`, which is ChatGPT's setting (a relay check is `live` for ChatGPT; a Claude checker
    never searches)."""
    choice = _choice_for(task, "claude", call_id, kind, stage, role, deps)  # brief 33.3 (decision 1): the model
    worker = functools.partial(deps.worker, choice=choice)
    call = functools.partial(worker, search=True) if searching == search.ALLOWED else worker
    original, refused = prompt, None  # Cleanup 3, row 3: the prompt as built, and a sentence swap that missed
    if versusfiles.active(task) and kind in log.STAGE_KINDS:  # brief 29.1 (decision 9): its candidate's copy
        preset = _versus_preset(task, deps)
        build = preset.stage(stage).review_of is None
        commands = build and _ability_on(task, kind, role, "commands", COMMANDS_READY)  # lift brief 1: a candidate builds
        pages = build and _ability_on(task, kind, role, "pages", PAGES_READY)
        domains = _task_domains(conn, task) if commands else ()
        if commands:
            prompt, refused = _swap_sentence(conn, task, call_id, kind, role, "claude", prompt, versus=True)
            prompt = f"{prompt}\n\n{checking.commands_line(domains)}"
        if pages:  # lift brief 1, row 6
            prompt = f"{prompt}\n\n{checking.PAGES_LINE}"
        call = versusfiles.claude_wrap(conn, task, call_id, versusfiles.slot_of(preset, stage), worker, write=build,
                                       search=searching == search.ALLOWED, secrets=secrets, out=out, commands=commands,
                                       pages=pages, domains=domains)
    elif filecalls.in_copy(task, kind, role, "claude"):  # brief 28 (decision 3): in the copy, its file tools
        # lift brief 1, rows 4 and 6: a builder's commands and page reads, each on only when its proof holds (the check
        # runs itself first when this Claude Code has none)
        commands = _ability_on(task, kind, role, "commands", COMMANDS_READY)
        pages = _ability_on(task, kind, role, "pages", PAGES_READY)
        helpers = _subagents_for(task, kind, role)  # lift brief 3, row 4
        domains = _task_domains(conn, task) if commands else ()
        if commands:
            prompt, refused = _swap_sentence(conn, task, call_id, kind, role, "claude", prompt)
            prompt = f"{prompt}\n\n{checking.commands_line(domains)}"
        if pages:  # lift brief 1, row 6
            prompt = f"{prompt}\n\n{checking.PAGES_LINE}"
        if helpers:
            prompt = f"{prompt}\n\n{checking.subagents_line(helpers)}"
        call = filecalls.wrap(conn, task, call_id, kind, role, worker, search=searching == search.ALLOWED,
                              secrets=secrets, out=out, commands=commands, pages=pages, domains=domains,
                              subagents=helpers)
    call = _as_sent(conn, task, call_id, original, prompt, refused, call, secrets)
    return _send_local(conn, task, call_id, kind, prompt, deps, "claude", call, secrets=secrets, out=out,
                       files=files, stage=stage, role=role, searching=searching, context=context, memory=memory,
                       resume_of=resume_of, choice=choice)


def _send_chatgpt(conn, task, call_id, kind, prompt, deps, *, secrets, out, web_search="disabled", files=(),
                  stage=None, role=None, searching=None, limited=False, context=None, memory=None, resume_of=None):
    """One ChatGPT call through Codex. Before the first one in a command, `codex login status`
    must report a ChatGPT login; otherwise no call is made and the round fails with the reason,
    so nothing can fall back to an API key."""
    task_id = task["task_id"]
    if deps.chatgpt is None:
        return _call_failed(conn, task_id, call_id, kind, "chatgpt",
                            "ChatGPT isn't configured (no model in config/agents.json, or the config didn't load)",
                            secrets, out, stage=stage, role=role, searching=searching, context=context, memory=memory,
                            resume_of=resume_of, deps=deps)
    if deps.codex_ok is None:
        deps.codex_ok = bool(deps.codex_login()) if deps.codex_login is not None else False
    if not deps.codex_ok:
        return _call_failed(conn, task_id, call_id, kind, "chatgpt",
                            "Codex isn't signed in with ChatGPT: run `codex login` in Terminal (never an API key)",
                            secrets, out, stage=stage, role=role, searching=searching, context=context, memory=memory,
                            resume_of=resume_of, deps=deps)
    if getattr(deps, "codex_probe_ok", None) is None:  # brief 24 (decision 10): once per command, before the first call
        ready = getattr(deps, "chatgpt_ready", None)
        try:
            deps.codex_probe_ok = tuple(ready()) if ready is not None else (True, None)
        except AttributeError:
            pass
    ok, why = getattr(deps, "codex_probe_ok", None) or (True, None)
    if not ok:
        return _call_failed(conn, task_id, call_id, kind, "chatgpt", why, secrets, out, stage=stage, role=role,
                            searching=searching, context=context, memory=memory, resume_of=resume_of, deps=deps)
    choice = _choice_for(task, "chatgpt", call_id, kind, stage, role, deps)  # brief 33.3 (decision 1): the model
    call = functools.partial(deps.chatgpt, web_search=web_search, choice=choice)
    original, refused = prompt, None  # Cleanup 3, row 3: the prompt as built, and a sentence swap that missed
    if not versusfiles.active(task) and filecalls.reads(kind, role, "chatgpt") and filecalls.active(task):
        prompt = f"{prompt}\n\n{checking.JUDGE_SHELL_LINE}"  # lift brief 2, row 7 (C2): its read-only shell in the copy
        worker = _codex_streamed(conn, task_id, functools.partial(getattr(deps, "chatgpt_copy", None)
                                                                  or chatgpt_worker.in_copy, model=choice.model,
                                                                  choice=choice), secrets)
        call = filecalls.wrap(conn, task, call_id, kind, role, worker, search=False, secrets=secrets, out=out,
                              agent="chatgpt")
    elif not versusfiles.active(task) and filecalls.in_copy(task, kind, role, "chatgpt"):  # lift brief 2, row 4: in its
        domains = _task_domains(conn, task)  # copy, under Codex's sandbox, once its build check passed (the prompt's
        prompt, refused = _swap_sentence(conn, task, call_id, kind, role, "chatgpt", prompt)  # blocks read the same
        prompt = f"{prompt}\n\n{checking.codex_commands_line(domains)}"  # proof); its commands are always on
        worker = _codex_streamed(conn, task_id, functools.partial(getattr(deps, "chatgpt_copy", None)
                                                                  or chatgpt_worker.in_copy, model=choice.model,
                                                                  choice=choice), secrets)
        call = filecalls.wrap(conn, task, call_id, kind, role, worker,
                              search=web_search == "live" and "web" in task.keys() and bool(task["web"]),
                              secrets=secrets, out=out, commands=True, domains=domains, agent="chatgpt")
    elif not versusfiles.active(task) and filecalls.active(task) and filecalls.views(kind, role, "chatgpt"):
        call = filecalls.wrap(conn, task, call_id, kind, role, call, secrets=secrets, out=out, agent="chatgpt",
                              view=True)  # lift brief 2, row 5: before its build check passed, from the file view
    if kind in log.STAGE_KINDS and versusfiles.active(task):  # brief 29.1 (decision 9): the router writes its files
        preset = _versus_preset(task, deps)
        if versusfiles.builds_from_view(task, preset.stage(stage), "chatgpt"):
            call = versusfiles.view_wrap(conn, task, call_id, versusfiles.slot_of(preset, stage), call, secrets=secrets,
                                         out=out)
        elif preset.stage(stage).review_of is not None and filecalls.reads(kind, role, "chatgpt"):  # lift brief 2, row 7:
            prompt = f"{prompt}\n\n{checking.JUDGE_SHELL_LINE}"  # its review reads the reviewed candidate's copy
            worker = _codex_streamed(conn, task_id, functools.partial(getattr(deps, "chatgpt_copy", None)
                                                                      or chatgpt_worker.in_copy, model=choice.model,
                                                                      choice=choice), secrets)
            call = versusfiles.claude_wrap(conn, task, call_id, versusfiles.slot_of(preset, stage), worker, write=False,
                                           secrets=secrets, out=out)
        elif versusfiles.builds_in_copy(task, preset.stage(stage), "chatgpt"):  # lift brief 2, row 4: its own copy
            domains = _task_domains(conn, task)
            prompt, refused = _swap_sentence(conn, task, call_id, kind, role, "chatgpt", prompt, versus=True)
            prompt = f"{prompt}\n\n{checking.codex_commands_line(domains)}"
            worker = _codex_streamed(conn, task_id, functools.partial(getattr(deps, "chatgpt_copy", None)
                                                                      or chatgpt_worker.in_copy, model=choice.model,
                                                                      choice=choice), secrets)
            call = versusfiles.claude_wrap(conn, task, call_id, versusfiles.slot_of(preset, stage), worker, write=True,
                                           secrets=secrets, out=out, commands=True, domains=domains, agent="chatgpt")
    call = _as_sent(conn, task, call_id, original, prompt, refused, call, secrets)
    return _send_local(conn, task, call_id, kind, prompt, deps, "chatgpt", call, secrets=secrets, out=out, files=files,
                       stage=stage, role=role, searching=searching, context=context, memory=memory, resume_of=resume_of,
                       choice=choice)


STREAM_NAME = "{order:02d}-stream-chatgpt.ndjson"


def _keep_codex_stream(conn, task_id, found, secrets):
    """Lift brief 3, row 2 (the owner's decision 2): a ChatGPT call in its copy, done or failed, keeps Codex's raw
    `--json` stream, redacted, beside the call's commands file (`tasks/<task_id>/<NN>-stream-chatgpt.ndjson`, the same
    <NN>, owner-only), and its served record names it, as Cursor's is kept. Nothing when Codex never ran (no stream: a
    refusal, a process that couldn't start) or the call has no served record; a text call never has one (no --json).
    Returns the name, or None."""
    stream, served = getattr(found, "stream", None), getattr(found, "served", None)
    if not stream or not isinstance(served, dict) or conn is None:
        return None
    folder = rounds.log_folder(conn)
    if folder is None:
        return None
    target = folder / rounds.FOLDER / task_id
    for d in (target.parent, target):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    name = STREAM_NAME.format(order=len(log.calls_for(conn, task_id)) + 1)
    fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(safety.redact(stream, secrets))
    served["stream"] = f"{rounds.FOLDER}/{task_id}/{name}"
    return served["stream"]


def _codex_streamed(conn, task_id, worker, secrets):
    """`worker` (a ChatGPT call in its copy) with its stream kept, done or failed (`_keep_codex_stream`)."""
    def call(*args, **kwargs):
        try:
            answer = worker(*args, **kwargs)
        except Exception as e:
            _keep_codex_stream(conn, task_id, e, secrets)
            raise
        _keep_codex_stream(conn, task_id, answer, secrets)
        return answer
    return call


def _keep_stream(task_id, call_id, found, secrets):
    """Choice 3 (build brief 20): a Cursor call's raw stream, redacted, under media/cursor/<task-id>/<call-id>.ndjson,
    owner-only; the served record names it. Nothing is kept when the command never ran (no stream) or no record came."""
    stream, served = getattr(found, "stream", None), getattr(found, "served", None)
    if stream is None or served is None:
        return
    folder = media.MEDIA_ROOT / "cursor" / task_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{call_id}.ndjson"
    path.write_text(safety.redact(stream, secrets))
    os.chmod(path, 0o600)
    served["stream"] = f"media/cursor/{task_id}/{call_id}.ndjson"


def _send_cursor(conn, task, call_id, kind, prompt, deps, *, secrets, out, web_search="disabled", files=(), stage=None,
                 role=None, searching=None, limited=False, context=None, memory=None, resume_of=None):
    """One Cursor call (rules v2.28, Cursor; build brief 20) through the Cursor worker: the prompt the Claude worker
    would get for the role, opened by the scope paragraph and the no-tools sentence (cursor_worker.wrap). Before the
    first one in a command, `cursor_ready` must say the sandbox probe's pass is on the installed agent and the command
    is signed in (asked once, kept in `deps.cursor_ok`); otherwise no call is made and the round fails with the reason.
    The served record rides on the row, done or failed; the raw stream is kept under media/cursor/. Cursor never
    searches and never takes a file."""
    task_id = task["task_id"]
    worker = getattr(deps, "cursor", None)
    if worker is None:
        return _call_failed(conn, task_id, call_id, kind, "cursor",
                            "Cursor isn't configured (no model in config/agents.json, or the config didn't load)",
                            secrets, out, stage=stage, role=role, context=context, memory=memory)
    if getattr(deps, "cursor_ok", None) is None:
        check = getattr(deps, "cursor_ready", None)
        deps.cursor_ok = tuple(check()) if check is not None else (False, "cursor: readiness unknown (no check given)")
    ok, reason = deps.cursor_ok
    if not ok:
        return _call_failed(conn, task_id, call_id, kind, "cursor", reason, secrets, out, stage=stage, role=role,
                            context=context, memory=memory)
    choice = _choice_for(task, "cursor", call_id, kind, stage, role, deps)  # brief 33.3 (decision 1): the pin, or the choice

    def call(text):
        try:
            found = worker(cursor_worker.wrap(text), call_id=call_id, **_cursor_model(choice))
        except cursor_worker.WorkerError as e:
            _keep_stream(task_id, call_id, e, secrets)
            raise
        _keep_stream(task_id, call_id, found, secrets)
        return found

    if filecalls.active(task) and not versusfiles.active(task) and filecalls.views(kind, role, "cursor"):
        call = filecalls.wrap(conn, task, call_id, kind, role, call, secrets=secrets, out=out, agent="cursor",
                              view=True)  # lift brief 2, row 5: Cursor builds from the file view, the router writes
    elif kind in log.STAGE_KINDS and versusfiles.active(task):
        preset = _versus_preset(task, deps)
        if versusfiles.builds_from_view(task, preset.stage(stage), "cursor"):
            call = versusfiles.view_wrap(conn, task, call_id, versusfiles.slot_of(preset, stage), call, secrets=secrets,
                                         out=out, agent="cursor")
    return _send_local(conn, task, call_id, kind, prompt, deps, "cursor", call, secrets=secrets, out=out, files=(),
                       stage=stage, role=role, searching=None, context=context, memory=memory, choice=choice)


def _send_grok(conn, task, call_id, kind, prompt, deps, *, secrets, out, web_search="disabled", files=(),
               stage=None, role=None, searching=None, limited=False, context=None, memory=None, resume_of=None):
    """One Grok call through the webhook, logged as sent and collected later by its id (the
    issue's title). `files` are never sent: Grok gets no file, ever (rules v2.10).
    `limited` (rules v2.21): the call hands Grok an earlier result to judge or build on (a check, a re-check, a
    review, a stage given an earlier stage's result); past `grok_prompt_limit` it is never sent and the round or
    stage fails with `too long for Grok (<n> characters)`. The prompt is never trimmed.
    Returns None to continue the loop, or an exit code."""
    task_id = task["task_id"]
    if limited:
        most, _ = settings.grok_prompt_limit()
        if len(prompt) > most:
            reason = f"too long for Grok ({len(prompt)} characters)"
            with _hold_interrupts():
                log.add_call(conn, call_id, task_id, kind, "grok", status="failed", text=reason, stage=stage, role=role,
                             reason_code=takeover.TOO_LONG, context=context, memory=memory, resume_of=resume_of)
            out(f"{call_id} not sent: {reason}; the limit is {most}. Run the task again with another agent there.")
            return None
    sent_at = None
    if BACKDATE_MINUTES:  # brief 24 (C8): test-only, on a scratch log; the next check reads the call overdue
        sent_at = datetime.now(timezone.utc) - timedelta(minutes=BACKDATE_MINUTES)
    with _hold_interrupts() as held:  # a Ctrl+C here waits until the send is logged
        try:
            missing = [n for n in availability.WEBHOOK_NAMES if not (deps.config.get(n) or "").strip()]
            if missing:  # brief 24 (decision 12): Grok Bot isn't set up; nothing is sent
                raise grok.DispatchError(f"Grok Bot isn't set up: no {' or '.join(missing)} in .env")
            run_uuid = grok.send(call_id, prompt, deps.config["GROK_WEBHOOK_URL"], deps.config["GROK_WEBHOOK_KEY"],
                                 deps.post)
        except Exception as e:
            error = safety.redact(_describe(e), secrets)
            if kind == "do" and not _takes_over(deps):
                return _fail(conn, task_id, error, secrets, out)
            log.add_call(conn, call_id, task_id, kind, "grok", status="failed", text=error, stage=stage, role=role,
                         context=context, memory=memory, resume_of=resume_of)  # brief 24: a failed first send leaves its row
            return None
        try:
            if kind == "do" and call_id == task_id:
                log.set_sent(conn, task_id, run_uuid, now=sent_at, context=context, memory=memory)
            else:  # a takeover's first call (brief 24) is logged under its own id, as any other Grok call
                log.add_call(conn, call_id, task_id, kind, "grok", run_uuid=run_uuid, stage=stage, role=role,
                             now=sent_at, context=context, memory=memory, resume_of=resume_of)
                log.set_open_status(conn, task_id, "sent")
        except log.StateError:
            row = log.get_task(conn, task_id)
            receipt.mark(out, code="state_changed")
            out(f"{call_id} reached Grok, but the log already says {_status_text(row)}. "
                "Grok may still post a result; its issue will stay open.")
            return 1
    out(f"{call_id} sent to grok ({kind}).")
    try:  # brief 24: the calls this command sent; only route's own wait reads one of them overdue
        deps.sent_here = (getattr(deps, "sent_here", None) or set()) | {call_id}
    except AttributeError:
        pass
    if held.pressed:
        out("Stopped before waiting (Ctrl+C). Grok is still working; `sr check` will collect the result.")
        return 130
    return None


# Agent name -> the function that sends it a call. Every live agent in config/agents.json needs
# an entry here; load_roster refuses the config otherwise.
SENDERS = {"claude": _send_claude, "grok": _send_grok, "chatgpt": _send_chatgpt, "cursor": _send_cursor}


def _collect(conn, match, secrets, out, close):
    """A Grok call's issue arrived: finish the call, hand the task back to the loop, close the
    issue. For a make_media do or fix call the listed images are pulled first; none coming back
    is a failed round, Grok's text kept. Returns False when the call had already moved."""
    call = log.get_call(conn, match["task_id"])
    text = safety.redact(match["result"], secrets)
    task = log.get_task(conn, call["task_id"])
    status = "done"
    if task is not None and task["skill"] == "make_media" and call["kind"] in ("do", "fix"):
        text, status = _pull_images(task["task_id"], text, secrets, out)
    try:
        log.finish_call(conn, call["call_id"], status, text=text, url=match["url"],
                        verdict=checking.verdict_for(call["kind"], text, log.calls_for(conn, call["task_id"]))
                        if call["kind"] in ("check", "recheck") else None)
        log.set_open_status(conn, call["task_id"], "queued")  # no Grok call is out now
        log.set_grok_note(conn, call["task_id"], None)  # brief 21, C2: the return clears the Grok timeout note
    except log.StateError:
        return False
    out(f"{_call_text(call)} arrived (issue #{match['number']}).")
    if task is not None and _mode(task) in log.CHAINED_MODES and call["kind"] in log.STAGE_KINDS:
        named = relay.named_files(text)
        if named:  # a relay stage takes no file (rules v2.12): said, never fetched
            shown = ", ".join(safety.one_line(n, secrets) for n in named)
            out(f"Ignored file(s) grok named in stage {call['stage']} (a relay stage takes no file): {shown}")
    if status == "failed" and call["kind"] == "do":
        _fail(conn, task["task_id"], f"no image came back from grok. Its text: {text[:300]}", secrets, out)
    try:
        close(match["number"])
    except Exception as e:
        out(f"Warning: could not close issue #{match['number']}: {safety.for_terminal(_describe(e), secrets)}")
    return True


def _store_late(conn, match, secrets, out, close):
    """Brief 24 (decision 7): a Grok answer that came after its call was taken over at overdue is stored on that row,
    marked late, its round file written and its issue closed. Nothing else changes: never the result, never sent to a
    checker, never in memory or the handoff."""
    text = safety.redact(match["result"], secrets)
    if not log.store_late(conn, match["task_id"], text, url=match["url"]):
        return
    call = log.get_call(conn, match["task_id"])
    out(f"{_call_text(call)}: its late answer came (issue #{match['number']}); kept on the log, not used.")
    try:
        close(match["number"])
    except Exception as e:
        out(f"Warning: could not close issue #{match['number']}: {safety.for_terminal(_describe(e), secrets)}")


def _pull_images(task_id, text, secrets, out):
    """Pull every image Grok listed for this task from the inbox repo into media/out/<task-id>/.
    Returns the call text with the local paths appended, and the call status: failed when no
    image came back. Paths outside media/out/<task-id>/ are ignored and said so."""
    accepted, ignored = inbox.listed_images(text, task_id)
    for path in ignored:
        out(f"Ignored a path grok listed outside media/out/{task_id}/: {safety.for_terminal(path, secrets)}")
    saved = []
    for path in accepted:
        name = path.rsplit("/", 1)[1]
        try:
            data = inbox.fetch_file(path)
        except Exception as e:
            out(f"Could not pull {name}: {safety.for_terminal(_describe(e), secrets)}")
            continue
        if not data.startswith(inbox.PNG_MAGIC):
            out(f"Ignored {name}: not a PNG.")
            continue
        saved.append(media.save_output(task_id, name, data))
    if not saved:
        out(f"No image came back for {task_id}: a failed round, never retried. Grok's text is kept.")
        return text, "failed"
    note = f"{len(saved)} image(s) pulled" + (f" (the cap is {grok.IMAGE_CAP})" if len(saved) > grok.IMAGE_CAP else "")
    out(f"{note} into media/out/{task_id}/.")
    listing = "\n".join(str(p.relative_to(safety.REPO_ROOT)) if p.is_relative_to(safety.REPO_ROOT) else str(p) for p in saved)
    return f"{text}\n\nImages:\n{listing}", "done"


def _note_grok(conn, task, call, deps):
    """The Grok timeout note (brief 21, C2; rules v2.30, Grok timeout) on a task whose Grok call is out: `waiting: grok,
    <m> min` from N minutes, `overdue: grok, <m> min` from 2N (N: `grok_timeout_minutes` in config/settings.json; none:
    no note). Never over a note that isn't a Grok note (C6). It changes nothing else: no retry, no cancel, no second
    send."""
    if task is None or call is None or call["agent"] != "grok" or call["status"] != "sent":
        return
    n = getattr(deps, "grok_timeout", None)
    note = log.grok_note(call["sent_at"], getattr(deps, "now", None), settings.grok_timeout_minutes() if n is None else n)
    if note is not None:
        log.set_grok_note(conn, task["task_id"], note)


def _wait_for_call(conn, task_id, call, deps, secrets, out):
    """Poll the inbox for one call's issue, until WAIT_SECONDS pass. Returns None once it has
    arrived (the loop goes on), or an exit code. Never marks anything failed because of an
    inbox error: the call WAS sent, and `check` can still collect it."""
    call_id = call["call_id"]
    out(f"Waiting up to {WAIT_SECONDS // 60} min for Grok. Ctrl+C stops waiting; the task keeps running.")
    deadline = deps.clock() + WAIT_SECONDS
    errors, tried = 0, False
    while True:
        row = log.get_task(conn, task_id)
        if row is None or row["status"] != "sent":
            return _moved_while_waiting(conn, row, task_id, secrets, out)
        try:
            issues = deps.fetch()
        except Exception as e:
            errors += 1
            out(f"Could not read the inbox: {safety.for_terminal(_describe(e), secrets)}")
            if getattr(e, "returncode", None) == GH_LOGGED_OUT or errors >= MAX_INBOX_ERRORS:
                out(f"Stopped waiting. {call_id} WAS sent; don't resend it. Run `sr check` later.")
                return 3
        else:
            errors = 0
            # An empty body means the issue exists but its result isn't written yet.
            matches = [m for m in inbox.match_results([call_id], issues) if m["result"].strip()]
            if matches:
                if not _collect(conn, matches[0], secrets, out, deps.close):
                    return _moved_while_waiting(conn, log.get_task(conn, task_id), task_id, secrets, out)
                return None
        _note_grok(conn, row, call, deps)  # brief 21, C2: the page sees the note while Terminal waits
        if not tried and _overdue(row, log.calls_for(conn, task_id), deps, own=True) is not None:  # brief 24 (decision 6)
            tried = True
            code = _take_over(conn, task_id, deps, secrets, out, own=True)
            if code is not None:
                return None if code is _TOOK else code
        left = deadline - deps.clock()
        if left <= 0:
            out(f"No result after {WAIT_SECONDS // 60} min. {_call_text(call)} is still out; don't resend it. "
                "Run `sr check` later.")
            return 3
        deps.sleep(min(POLL_SECONDS, left))


def _moved_while_waiting(conn, row, task_id, secrets, out):
    if row is not None and row["status"] == "done":
        out(f"{task_id} was collected by another command:")
        _print_done(conn, row, secrets, out)
        return 0
    receipt.mark(out, code="state_changed")
    out(f"{task_id} is now {_status_text(row)}. Stopped waiting.")
    return 1


def _finish(conn, task, step, secrets, out, hindsight=None):
    """The loop has ended: write the furthest result once, with the final check state and note,
    then show the owner the result and how the check went."""
    task_id = task["task_id"]
    if step.ending is None:
        row = log.get_task(conn, task_id)
        if row["status"] == "done":
            out(f"{task_id} is done:")
            _print_done(conn, row, secrets, out)
            return 5 if row["check_state"] == "failed" else 0
        out(f"{task_id} is {_status_text(row)}.")
        return 1
    calls = log.calls_for(conn, task_id)
    view = log.fallback_view(calls)
    do = next((c for c in reversed(view) if c["kind"] == "do" and c["status"] == "done"),  # brief 24: a takeover's
              next((c for c in view if c["kind"] == "do"), None))
    note = step.note
    skipped = task["check_note"] if (task["check_note"] or "").startswith(GROK_SKIPPED) else None
    if skipped and note and not note.startswith(GROK_SKIPPED):  # brief 24 (C11): the skip stays on the card
        note = f"{skipped.split('; ', 1)[0]}; {note}"
    if step.ending in (4, 5, 7):  # brief 24 (decision 6): the takeover's own round stopped too: both reasons
        note = (note or "") + _after_takeover(checking._by_kind(view, {4: "check", 5: "fix", 7: "recheck"}[step.ending]),
                                              calls) or None
    result = step.result
    if log.project_of(task):  # rules v2.25 (decision 17): the deliverable is the result; the ## Handoff section is not
        result = context.split_handoff(result or "")[0]
    if _mode(task) in log.CHAINED_MODES and relay.has_attacks(task, log.fallback_view(calls)):
        result = relay.split_answered(result or "")[0]  # rules v2.23: the deliverable is the result; ## Answered not
    if step.ending == 9:  # brief 29.1 (decision 17): Blocked: failed, no fix round, no fallback or resume, nothing stored
        return _finish_blocked(conn, task_id, step, result, fallback.with_note(note, calls), secrets, out)
    with _hold_interrupts():
        try:
            log.set_done(conn, task_id, result, do["url"] if do else None, check_state=step.check_state,
                         check_note=fallback.with_note(note, calls))
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}, so this result was not saved.")
            return 1
    row = log.get_task(conn, task_id)
    out(f"{task_id} done by {row['agent']}:")
    _print_done(conn, row, secrets, out)
    if _mode(row) == "plan":  # brief 33.1 (decision 9): the plan kept, and docs/PLAN.md written into its copy
        _plan_written(conn, row, out)
    filecalls.deliver(conn, task_id, out)  # brief 28 (decision 10): a change waits to land, before any entry
    _connector_writes(conn, task_id, secrets, out)  # the connector brief (row 9): after a passed or fixed check only
    _project_entry(conn, task_id, out)  # rules v2.25: the entry (or the failed line) after the result is shown
    _tick_delivered(conn, task_id, out)  # brief 33.1 (decision 14): a step delivered with no change, its own commit
    _memory_store(conn, task_id, out, hindsight=hindsight, secrets=secrets)  # rules v2.27: the retain, beside it
    return step.exit_code


def _finish_blocked(conn, task_id, step, result, note, secrets, out):
    """Ending 9: the task fails as blocked, the doer's result kept; a change in a file-mode copy is kept for Discard only;
    on a project the handoff line reads `blocked: <what it needed>`. Never stored in memory."""
    with _hold_interrupts():
        try:
            log.set_blocked(conn, task_id, result, check_note=note)
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}, so this result was not saved.")
            return 1
    row = log.get_task(conn, task_id)  # the JSON's reason_code is the row's (`blocked`), as a return's is
    out(f"{task_id} blocked ({row['agent']} did it; {row['checker']} checked it):")
    _print_done(conn, row, secrets, out)
    filecalls.after_blocked(conn, task_id, out)  # MCP brief 3, row 1 (A14): Cleanup 3's rule, not the record alone
    _project_entry(conn, task_id, out)
    return step.exit_code


def _print_done(conn, row, secrets, out):
    """A finished task's result, made safe, then the line that says how its check went. A task
    checked by a stage that did not pass shows the deliverable and the unresolved list, labelled."""
    n = relay.checked_by_stage(row)
    if n is not None and row["check_state"] == "failed":
        for line in _by_stage_failed_lines(conn, row, n, secrets):
            out(line)
        return
    shown, moves = checking.split_next(row["result"] or "")  # brief 33 (decision 6): the result, then its Next lines
    out(safety.for_terminal(shown, secrets))
    if moves:
        out("Next:")
        for move in moves:
            out(f"  {safety.for_terminal(move, secrets)}")
    for line in _ending_lines(conn, row, secrets):
        out(line)
    for line in _redteam_lines(conn, row, secrets):
        out(line)


def _redteam_lines(conn, row, secrets):
    """On a redteam task (rules v2.23): the attack list under the result, as stored, then the revision's
    `## Answered` (the owner's choice 6). Nothing on any other task."""
    if _mode(row) not in log.CHAINED_MODES:  # brief 33.1: a plan's attacks and answers too
        return []
    calls = log.fallback_view(log.calls_for(conn, row["task_id"]))
    if relay.lettered(row):  # brief 32 (decision 17): each list under its own head, a list that didn't run in one line
        lists = relay.attack_lists(row, calls)
        if not lists:
            return []
        lines = []
        for found in lists:
            if found.state == relay.RAN:
                lines += [f"--- attacks {found.letter} · {found.name} ---",
                          safety.for_terminal(relay.labeled_text(found.text, found.letter), secrets)]
            else:
                lines.append(f"--- {relay.list_line(found)} ---")
    else:
        attacks = relay.attack_text(calls)
        if attacks is None:
            return []
        lines = ["--- attacks ---", safety.for_terminal(attacks, secrets)]
    revision = relay.final_revision(calls, row)
    answered = relay.split_answered(revision)[1] if revision else None
    if answered is not None:
        lines += ["--- answered ---", safety.for_terminal(answered, secrets)]
    return lines


def _ending_lines(conn, row, secrets):
    """How the check went, from the task's calls. A task from before the calls table gets the
    plain UNCHECKED line when it is unchecked, and nothing otherwise."""
    state = row["check_state"]
    n = relay.checked_by_stage(row)
    if n is not None:  # the check stage replaced the checker loop: its verdict is check_state
        return [f"CHECKED: by stage {n} ({row['checker']}): passed."] if state == "passed" else []
    step = checking.ending_of(row, log.calls_for(conn, row["task_id"]))
    if step is None:
        if state == "unchecked":
            return [f"UNCHECKED: {row['check_note']}." if row["check_note"] else UNCHECKED_LINE]
        return []
    e = step.ending
    items = _check_items(row)
    judged = _last_check_call(log.fallback_view(log.calls_for(conn, row["task_id"])), row["checker"])
    web = checking.web_sanity(row["skill"], row["checker"], record=log.search_of(judged) if judged else None,
                              recorded=judged is not None)  # rules v2.22: the checker's real search on that call
    files = checking.file_sanity(row["checker"], items)
    sanity = web or files
    checked = "CHECKED (sanity check only)" if sanity else "CHECKED"
    tail = (f" {SANITY_NOTE}" if web else "") + (f" {FILES_NOTE}" if files else "")
    if row["checker"] == "chatgpt":  # a PDF reaches ChatGPT as its first pages; say when pages were cut
        for name, seen, total in media.cut_pages(log.files_of(row)):
            tail += f" Pages 1 to {seen} of {total} of {name} were seen."
    reason = safety.for_terminal(step.reason, secrets)
    fix_list = safety.for_terminal(step.fix_list, secrets)
    if e == 1:
        return []
    if e == 2:
        return [f"UNCHECKED: {step.note}." if step.note else UNCHECKED_LINE]
    if e == 3:
        return [f"{checked}: passed.{tail}"]
    if e == 4:
        return [f"CHECK ROUND FAILED: {step.agent}, {reason}. This result is unchecked."]
    if e == 5:
        return [f"FIX ROUND FAILED: {step.agent}, {reason}.", "The checker's fix list:", fix_list]
    if e == 6:
        return [f"{checked}: passed after one fix.{tail}",
                f"`sr show {row['n']} --history` shows the original and the fix list."]
    if e == 7:
        return [f"CHECK ROUND FAILED: {step.agent} (the re-check), {reason}. "
                "The first check asked for fixes; this is the fixed result."]
    if e == 9:  # brief 29.1 (decision 17)
        return [f"BLOCKED: {safety.for_terminal(step.blocked, secrets)}.",
                "No fix round ran: the doer needed that and wasn't given it. Send the task again with it."]
    return ["NOT PASSED: after one fix round. What the checker still wants fixed:", fix_list]


def _by_stage_failed_lines(conn, row, n, secrets):
    """A failed check by stage n: the NOT PASSED line, the edited deliverable (the task's result)
    and the unresolved list read from that stage's accepted result, each labelled."""
    text = relay.stage_results(log.calls_for(conn, row["task_id"])).get(n)
    unresolved = relay.check_parts(text)[2] if text else None
    return [f"NOT PASSED: by stage {n} ({row['checker']}). The edited deliverable, then what it could not fix.",
            "Deliverable:", safety.for_terminal(row["result"], secrets),
            "Unresolved:", safety.for_terminal(unresolved or "(not found in the stage result)", secrets)]


def _last_check_call(calls, checker):
    """The last check or re-check row by the task's checker, or None."""
    return next((c for c in reversed(calls) if c["kind"] in ("check", "recheck") and c["agent"] == checker), None)


def _confidence(value):
    return f"{value:.2f}" if isinstance(value, (int, float)) else "-"


def _jev_text(answer, roster):
    """Jev's answer in words: the label and its confidence, or why there is none."""
    status = answer["status"]
    if status == "not_asked":  # brief 22 (decision 2): the owner gave the skill with --skill
        return "Jev wasn't asked: you gave the skill (--skill)."
    if status == "over_cap":
        return f"Jev wasn't asked: this month's {jev.MONTHLY_TOKEN_CAP:,} input tokens are used up."
    if status == "not_set_up":  # brief 24 (decision 13): no JEV_API_KEY; there is no second labeler
        return "Jev isn't set up: pick the skill."
    if status == "error":
        return f"Jev couldn't label it (error: {answer.get('error')})."
    text = f"Jev's label: {answer.get('label')}, confidence {_confidence(answer.get('confidence'))}"
    if status == "below_floor":
        text += f", under the {roster.labeler['min_confidence']} floor"
    return text + "."


def _follow_up_why(answer, roster):
    """Why a tagged task runs as a follow-up, in words: Jev's label under the tagged floor, or none of these."""
    if answer.get("status") == "none_of_these":
        return f"Jev found no skill for it, confidence {_confidence(answer.get('confidence'))}; it may follow from earlier tasks"
    return (f"Jev's label {answer.get('label')} at {_confidence(answer.get('confidence'))} is under the "
            f"{jev.floor_of(roster, True)} floor for a tagged task; it may follow from earlier tasks")


def _route_text(task_id, answer, decision, roster):
    """Before the result: the skill, who chose it and how sure, the doer and why."""
    if decision.skill is None:
        skill = "no skill"
    elif decision.skill_source == routing.FOLLOW_UP_SOURCE:  # brief 29.1 (decision 24)
        skill = f"{decision.skill} (the router: {_follow_up_why(answer, roster)})"
    elif decision.skill_source == "owner":
        skill = f"{decision.skill} (your choice)"
    else:
        skill = f"{decision.skill} (Jev, confidence {_confidence(answer.get('confidence'))})"
    stood = routing.stand_in_of(decision.reason)
    if stood is not None:  # brief 24 (decision 3): the stand-in and why
        why = f"standing in for {stood[0]} ({stood[1]})"
    elif decision.reason == "interim":
        why = f"standing in while {roster.skills[decision.skill]['best']} isn't live"
    elif decision.reason == "override":
        why = f"you chose it with @{decision.agent}"
    elif (decision.reason or "").startswith(routing.NO_FILES_DOER):  # brief 33.2 fix 1b
        why = decision.reason[0].lower() + decision.reason[1:]
    else:
        why = "the skill's best agent"
    return f"{task_id}: {skill} -> {decision.agent}, {why}."


def _ask_for_skill(ask, roster, out):
    """Show the skills and read the owner's choice: a skill key, routing.NONE_OF_THESE, or
    routing.NO_ANSWER after MAX_BAD_ANSWERS answers in a row that aren't choices, or when the
    input ends. Ctrl+C isn't caught here: it cancels the task like anywhere else in route."""
    out("Which skill does this task need?")
    for n, key in enumerate(roster.skill_order, 1):
        out(f"  {n:>2}  {key}: {_one_line(roster.skills[key]['description'], 70)}")
    out("   0  none of these (the task comes back to you)")
    for _ in range(MAX_BAD_ANSWERS):
        try:
            reply = ask("Number or skill name: ")
        except EOFError:
            out("")
            return routing.NO_ANSWER
        text = reply.strip().lower()
        if text in ("0", "none", "none_of_these"):
            return routing.NONE_OF_THESE
        if re.fullmatch(r"[0-9]+", text) and 1 <= int(text) <= len(roster.skill_order):
            return roster.skill_order[int(text) - 1]
        if text in roster.skills:
            return text
        out(f"Not a choice: {_one_line(reply, 40) or '(empty)'}. Type a number from the list or a skill name.")
    out(f"{MAX_BAD_ANSWERS} answers in a row weren't choices.")
    return routing.NO_ANSWER


def _came_back(conn, task_id, answer, decision, roster, out):
    """The task comes back to the owner: log it as returned and say why. Exit code 4."""
    try:
        log.set_returned(conn, task_id, decision.reason, reason_code=decision.code, skill=decision.skill,
                         skill_source=decision.skill_source)
    except log.StateError:
        receipt.mark(out, code="state_changed")
        out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
        return 1
    receipt.mark(out, code=decision.code)
    out(f"{task_id} came back to you: {decision.reason.removeprefix('returned: ')}.")
    if decision.skill and decision.skill_source == "owner":
        out(f"Skill: {decision.skill} (your choice).")
    out(_jev_text(answer, roster))
    if decision.reason == "returned: needs your label":
        tags = " or ".join(f"@{name}" for name in roster.live)
        out(f"Run it in Terminal to choose the skill, or start it with {tags}.")
    out("Nothing was sent to an agent.")
    _project_entry(conn, task_id, out)  # rules v2.25: the stopped line
    return 4


@contextmanager
def _hold_interrupts():
    """Delay Ctrl+C until the block ends. Uses a flag-only handler, not SIG_IGN, because child
    processes inherit an ignored Ctrl+C. Off the main thread nothing can be held."""
    held = SimpleNamespace(pressed=False)
    if threading.current_thread() is not threading.main_thread():
        yield held
        return

    def note(signum, frame):
        held.pressed = True

    previous = signal.signal(signal.SIGINT, note)
    try:
        yield held
    finally:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.default_int_handler)


def _after_interrupt(conn, task_id, secrets, out, hindsight=None):
    """Ctrl+C: undo any half-finished write, then act on what the log really says. A result
    that has already arrived is delivered. A task whose first call was interrupted is cancelled.
    A task interrupted during a check round stays open for `sr check`."""
    stage, _ = dict(_STAGE), _STAGE.update(task_id=None, kind=None, agent=None, stage=None, role=None)
    with _hold_interrupts():
        conn.rollback()
        row = log.get_task(conn, task_id)
        if row is None:
            out("Stopped. Nothing was logged.")
            return 130
        if row["status"] in ("queued", "sent") and _mode(row) in ("relay", "split", "plan"):
            return _relay_interrupted(conn, row, stage, out)
        if row["status"] in ("queued", "sent"):
            step = checking.next_step(row, log.calls_for(conn, task_id))
            if step.action == "finish" and step.ending:
                out("Stopped, but the result had already arrived:")
                _finish(conn, row, step, secrets, out, hindsight=hindsight)
                return 130
            if stage["task_id"] == task_id and stage["kind"] in ("check", "fix", "recheck"):
                out(f"Stopped during the {stage['kind']} by {stage['agent']} (Ctrl+C). The task stays open; "
                    "run `sr check` to finish it.")
                return 130
            if row["status"] == "queued" and step.action != "do":
                out(f"Stopped before the {step.action} (Ctrl+C). The task stays open; run `sr check` to finish it.")
                return 130
            if row["status"] == "queued":
                try:
                    log.set_cancelled(conn, task_id, allowed_from=("queued",))
                    out(f"{task_id} cancelled (Ctrl+C).")
                    return 130
                except log.StateError:
                    row = log.get_task(conn, task_id)  # it moved a moment ago; report what it is now
            if row["status"] == "sent":
                out(f"Stopped waiting. {task_id} is still running at Grok; `sr check` will collect the result.")
                return 130
        if row["status"] == "done":
            out(f"Stopped. {task_id} is done:")
            _print_done(conn, row, secrets, out)
        else:
            out(f"Stopped. {task_id} is {_status_text(row)}.")
        return 130


def _relay_interrupted(conn, row, stage, out):
    """Ctrl+C on a relay task: before its first call it is cancelled, as a route task is; from
    the first call on the task stays open and `sr check` continues the chain."""
    task_id = row["task_id"]
    if not log.calls_for(conn, task_id) and row["status"] == "queued":
        try:
            log.set_cancelled(conn, task_id, allowed_from=("queued",))
            out(f"{task_id} cancelled (Ctrl+C).")
            return 130
        except log.StateError:
            row = log.get_task(conn, task_id)
    if stage["task_id"] == task_id and stage["kind"] in log.STAGE_KINDS:
        out(f"Stopped during stage {stage['stage']} ({stage['role']} by {stage['agent']}) (Ctrl+C). "
            "The task stays open; run `sr check` to finish it.")
    elif stage["task_id"] == task_id and stage["kind"] in ("check", "fix", "recheck"):
        out(f"Stopped during the {stage['kind']} by {stage['agent']} (Ctrl+C). The task stays open; "
            "run `sr check` to finish it.")
    elif row["status"] == "sent":
        out(f"Stopped waiting. {task_id} is still running at Grok; `sr check` will collect the result.")
    else:
        out(f"Stopped before the next stage (Ctrl+C). {task_id} stays open; run `sr check` to finish it.")
    return 130


def _mode(row):
    """A task row's mode: `relay` or `route` (rows from before log version 5 read as route)."""
    return row["mode"] if "mode" in row.keys() and row["mode"] else "route"


def _status_text(row):
    return "missing" if row is None else row["status"]


def _agent_text(row):
    return row["agent"] or "-"


def _status_word(row):
    """The status as the owner reads it: `awaiting pick` for a versus task waiting for them (stored as
    `returned`, the owner's D2), else the stored status."""
    if _mode(row) == "split" and row["status"] == "returned":  # brief 11: what the split waits on, in 13 columns
        if row["check_note"] == log.AWAITING_APPROVAL:
            return "approve plan"
        if (row["check_note"] or "").startswith(log.WAITING_PIECES):
            return "waiting"
    return log.AWAITING_PICK if relay.awaiting_pick(row) else row["status"]


def _doer_text(row, calls):
    """The doer and why, for `sr show`. Gate 7 of brief 9: when the substitute of a resume stopped on
    its plan limit too, say so, since the row names the substitute while both calls stopped."""
    by_id = {c["call_id"]: c for c in calls}
    for c in calls:
        old = by_id.get(relay.resume_of(c))
        if (old is not None and c["status"] == "failed" and c["reason_code"] == plan_limit.CODE
                and old["reason_code"] == plan_limit.CODE):
            how = "took over from" if relay.is_takeover(c) else "resume of"  # brief 24 (decision 6)
            return f"{_agent_text(row)} ({how} {old['agent']}; both stopped)"
    return f"{_agent_text(row)} ({row['route_reason'] or '-'})"


def _fail(conn, task_id, error, secrets, out):
    try:
        log.set_failed(conn, task_id, error)
    except log.StateError:
        out(f"{task_id} is already {_status_text(log.get_task(conn, task_id))}.")
    out(f"{task_id} failed: {safety.for_terminal(error, secrets)}")
    filecalls.after_fail(conn, task_id, out=out)  # Cleanup 3, row 2: a fail with no change loses its copy
    _project_entry(conn, task_id, out)  # rules v2.25: the failed line
    return 1


@_releases_its_runs
def cmd_check(*, conn, config, fetch, close, environ=None, settings_paths=(), post=None, worker=None, chatgpt=None,
              codex_login=None, cursor=None, cursor_ready=None, now=None, presets=None, roster=None, claude_ready=None, hindsight=None,
              available=None, chatgpt_ready=None, out=print):
    """Move every open task forward: collect finished Grok calls, mark timeouts, then take each
    task's next steps until it ends or waits on Grok again. Claude steps run here; Grok calls are
    sent and collected on a later run. A relay task's chain continues the same way (`presets` is
    the loaded config/presets.json; None leaves relay tasks where they are). Exit 2 refused,
    1 inbox unreadable, 5 if a task it finished was not passed, else 0."""
    secrets = _secrets(config)
    problems = _refusals(config, environ or {}, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ or {}, settings_paths, tail="Nothing was collected or sent.")
        return 2
    deps = SimpleNamespace(config=config, post=post, worker=worker, chatgpt=chatgpt, codex_login=codex_login,
                           codex_ok=None, cursor=cursor, cursor_ready=cursor_ready, cursor_ok=None, fetch=fetch, close=close, sleep=None, clock=None, wait=False, presets=presets,
                           live=roster.live if roster is not None else None, claude_ready=claude_ready,
                           hindsight=hindsight, available=available, chatgpt_ready=chatgpt_ready, roster=roster,
                           now=now)
    _dead_runs(conn, deps, secrets, out)  # brief 22 (decision 4): only `sr check` writes a dead run
    open_ids = log.open_grok_calls(conn)
    late_ids = log.late_grok_calls(conn, now=now, minutes=TIMEOUT_MINUTES)  # brief 24 (decision 7)
    if open_ids or late_ids:
        try:
            issues = fetch()
        except Exception as e:
            receipt.mark(out, code="inbox_unreadable", command=True)
            out(f"Could not read the inbox: {safety.for_terminal(_describe(e), secrets)}")
            out("No tasks were marked timed out.")
            return 1
        for match in inbox.match_results(open_ids, issues):
            call = log.get_call(conn, match["task_id"])
            task = log.get_task(conn, call["task_id"])
            if task["status"] not in ("queued", "sent"):
                out(f"{call['task_id']} is already {task['status']}; skipped issue #{match['number']}.")
                continue
            _collect(conn, match, secrets, out, close)
        for match in inbox.match_results(late_ids, issues):
            if match["result"].strip():
                _store_late(conn, match, secrets, out, close)
    for call_id in log.mark_timeouts(conn, now=now, minutes=TIMEOUT_MINUTES):
        out(f"{call_id} timed out (no result after {TIMEOUT_MINUTES} minutes).")
        timed = log.get_call(conn, call_id)
        if timed is not None and log.get_task(conn, timed["task_id"])["status"] == "timed_out":
            _project_entry(conn, timed["task_id"], out)  # rules v2.25: the stopped line
    worst = 0
    for row in reversed(log.open_tasks(conn)):  # oldest first
        if _mode(row) == suggest.MODE:  # brief 33.4 (decision 12): one call, its own process's; never advanced from here
            continue
        if _runs_elsewhere(conn, row):  # brief 22 (decision 4): another process is running it; never a second writer
            continue
        if _at_the_floor(conn, row):  # a task left at the skill question (no terminal here): it comes back for its label
            _back_for_label(conn, row, out, why="its run ended at the skill question")
            continue
        with runs.held(conn, row["task_id"]) as ok:
            if ok and _run_loop(conn, row["task_id"], deps, secrets, out) == 5:
                worst = 5
    for row in log.waiting_splits(conn):  # rules v2.18 and the owner's D3: report each split's pieces; integrate when in
        if row["check_note"] == log.AWAITING_APPROVAL:
            out(f"#{row['n']} {row['task_id']} is awaiting your approval: sr split --go {row['n']}")
        elif _runs_elsewhere(conn, row):
            continue
        else:
            with runs.held(conn, row["task_id"]) as ok:
                if ok and _split_advance(conn, row, deps, secrets, out) == 5:
                    worst = 5
    still_open = list(reversed(log.open_tasks(conn)))
    for row in still_open:
        if runs.held_elsewhere(row):  # brief 22: its own process is on it
            out(f"#{row['n']} {row['task_id']} is running in another window (pid {row['pid']}).")
            continue
        held = _held_text(conn, row)  # brief 11.1, brief 29: a piece waiting for a Grok call or an earlier piece
        note = row["check_note"] if (row["check_note"] or "").startswith(log.GROK_NOTES) else None  # brief 21, C2
        out((f"#{row['n']} {row['task_id']} {'is ' if held.startswith('queued') else ''}{held}." if held is not None
             else _open_task_text(row, log.calls_for(conn, row["task_id"]), deps)) + (f" ({note})" if note else ""))
    for row in log.awaiting_pick_tasks(conn):  # brief 9 (D8): sr check sends nothing for these
        out(f"#{row['n']} {row['task_id']} is awaiting your pick: sr pick {row['n']} {_pick_words(row, presets)}")
    out(f"{len(still_open)} task(s) still open.")
    return worst


PROCESS_ENDED_RESULT = "stopped: process ended"  # rules v2.31, Resume: what `sr check` marks a process-ended stop


def _dead_runs(conn, deps, secrets, out):
    """Brief 22 (decision 4; Phase 0 choices 1 and 3): every run whose process is gone (or whose pid now belongs to
    another process). An open task with a note of a call in flight: that call is written as a failed row with reason
    `process_ended` and the records it was sent, and the task `failed` (`state.of` reads `process_ended`, its resume
    offered). An open task at the Jev floor prompt: it comes back for its label. Any other: no call was running, so the
    run is cleared and the task goes on as any open task (a Grok wait keeps waiting). An ended row (a resume or fallback
    in flight) or one waiting with the owner: the run is cleared, nothing else. A run `ps` can't judge is left alone."""
    for row in log.running_tasks(conn):
        if not runs.dead(row):
            continue
        task_id, (pid, started) = row["task_id"], runs.holder(row)
        note = runs.read_note(runs.FOLDER, task_id)
        if note is not None and ((note.get("pid"), note.get("started")) != (pid, started)
                                 or log.get_call(conn, note.get("call_id")) is not None):
            note = None  # another run's note, or its call's row was written: nothing was running
        if row["status"] in ("queued", "sent") and _mode(row) == suggest.MODE:  # brief 33.4 (decision 12): it just ends
            with _hold_interrupts():
                log.set_failed(conn, task_id, f"its process ended (pid {pid})")
        elif row["status"] in ("queued", "sent") and _mode(row) == auto.MODE:  # brief 34 (decision 5): a process-ended stop
            _auto_process_ended(conn, row, pid, out)
        elif row["status"] in ("queued", "sent") and note is not None:
            _process_ended(conn, row, note, pid, deps, secrets, out)
        elif row["status"] in ("queued", "sent") and _at_the_floor(conn, row):
            _back_for_label(conn, row, out, why=f"its run, pid {pid}, ended at the skill question")
        with _hold_interrupts():
            log.clear_run(conn, task_id, pid, started)
        runs.drop_note(runs.FOLDER, task_id)


def _process_ended(conn, row, note, pid, deps, secrets, out):
    """The call that was running when its process ended becomes a failed row (`process_ended`) with what it was sent, and
    the task `failed` at that stage; the project's stopped line; the resume line."""
    task_id, stage = row["task_id"], note.get("stage") if note.get("kind") in log.STAGE_KINDS else None
    text = f"process ended: the sr process (pid {pid}) ended while this call was running"
    with _hold_interrupts():
        log.add_call(conn, note["call_id"], task_id, note["kind"], note["agent"], status="failed", text=text,
                     stage=note.get("stage"), role=note.get("role"), reason_code=state.PROCESS_ENDED,
                     search=note.get("search"), context=note.get("context"), memory=note.get("memory"),
                     resume_of=note.get("resume_of"))
        log.set_failed(conn, task_id, PROCESS_ENDED_RESULT, failed_stage=stage)
    out(f"#{row['n']} {task_id} stopped: process ended (pid {pid}) during {resume.stopped_text(note)} by {note['agent']}.")
    _project_entry(conn, task_id, out)
    line = _plan_limit_line(conn, task_id, deps)
    if line:
        out(line)


def _at_the_floor(conn, row):
    """A routed task left at the Jev floor prompt: queued, no doer, no call, Jev under the floor (or none of these, in
    error, past its cap)."""
    return (row["status"] == "queued" and _mode(row) in ("route", "piece") and not row["agent"]
            and row["jev_status"] in state.FLOOR_STATUSES and not log.calls_for(conn, row["task_id"]))


def _back_for_label(conn, row, out, *, why):
    """Rules v2.28, Jev: when the router can't ask, the task comes back with its label shown (`needs_label`)."""
    with _hold_interrupts():
        try:
            log.set_returned(conn, row["task_id"], "returned: needs your label", reason_code="needs_label")
        except log.StateError:
            return
    out(f"#{row['n']} {row['task_id']} came back to you: needs your label ({why}).")
    _project_entry(conn, row["task_id"], out)


def _runs_elsewhere(conn, row):
    """Brief 22 (decision 4): a task another process runs (alive, or that `ps` can't judge), or a queued piece whose split
    another process is running (it runs its pieces in turn): `sr check` leaves both alone."""
    if runs.held_elsewhere(row):
        return True
    if log.is_piece(row) and row["status"] == "queued":  # brief 29: a piece of any team
        parent = log.get_task(conn, row["parent"])
        return parent is not None and runs.held_elsewhere(parent)
    return False


def _open_task_text(row, calls, deps):
    """One line per open task after `sr check`: what it waits for, or why it is stuck."""
    head = f"#{row['n']} {row['task_id']}"
    if _mode(row) in ("relay", "split", "plan"):
        preset, problem = _preset_for(row, deps)
        if preset is None:
            return f"{head} is {row['status']}: {problem}."
        step = relay.next_stage(row, calls, preset, checks=split.stored_checks(row))
        if step.action == "wait":
            return f"{head} waits for {_call_text(step.call)}."
        if step.action in ("stage", "reask"):
            return f"{head} is {row['status']} before stage {step.n}; run `sr check` again or cancel it."
        if step.action == "verdict":
            return f"{head} is {row['status']} with its check stage done; run `sr check` again to read the verdict."
    step = checking.next_step(row, calls)
    if step.action == "wait":
        return f"{head} waits for {_call_text(step.call)}."
    return f"{head} is {row['status']} with no call out; run `sr check` again or cancel it."


def _local(iso):
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M") if iso else ""


def _one_line(text, width):
    text = " ".join(safety.for_terminal(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


def cmd_log(*, conn, limit=20, chat=None, project=None, search=None, before=None, as_json=False, live=None,
            loaded=None, out=print):
    """Recent tasks; with `chat` (rules v2.27, `sr log --chat <name>`) only that chat's; with `project`, `search` or
    `before` (rules v2.30, build brief 21) only that project's, those whose text holds the words, those older than the
    task `before` names. `as_json`: the rows as JSON with their state (jsonview.log_view)."""
    older = None
    if before is not None:
        older, missing, code = log.find_task(conn, before)
        if older is None:
            receipt.mark(out, code="unknown_task" if code == "usage" else code)
            out(safety.for_terminal(missing or f"No task {before}."))
            return 1
    rows = log.task_rows(conn, limit, project=project, chat=chat, search=search, before=older)
    if as_json:
        view = jsonview.log_view(conn, rows, limit=limit, live=live, loaded=loaded)
        if project is not None:  # brief 33 (decision 13): the project's What now?, computed now, never stored
            view["what_now"] = whatnow.for_project(conn, project, loaded)
        receipt.deliver(out, view)
        return 0
    if not rows:
        out(f"No tasks in chat {safety.one_line(chat)} yet." if chat else "No tasks in the log yet.")
        return 0
    out(f"{'#':>3}  {'created (local)':<16}  {'task_id':<23}  {'status':<13}  {'agent':<7}  {'skill':<20}  "
        f"{'check':<10}  task  |  result")
    shown = {r["task_id"] for r in rows}
    for r in rows:
        if log.is_piece(r) and r["parent"] in shown:
            continue  # printed under its split (rules v2.18)
        out(_log_line(conn, r))
        if _mode(r) == "split":
            for piece in log.pieces_of(conn, r["task_id"]):
                out(_log_line(conn, piece))
    return 0


def _log_line(conn, r):
    """One `sr log` line. A piece is indented under its split with `↳`, in plan order."""
    line = (f"{r['n']:>3}  {_local(r['created_at']):<16}  {r['task_id']:<23}  {_status_word(r):<13}  {_agent_text(r):<7}  "
            f"{_skill_text(r):<20}  {r['check_state'] or '-':<10}  "
            f"{'(resumed) ' if _was_resumed(conn, r) else ''}{'(taken over) ' if _was_taken_over(conn, r) else ''}"
            f"{'(fallback) ' if _fell_back(conn, r) else ''}"
            f"{_one_line(r['task'], 40)}  |  ")
    held = _held_text(conn, r)
    line += held if held is not None else _one_line(r["result"], 50)
    return f"  ↳ {line}" if log.is_piece(r) else line


def _fell_back(conn, row):
    """True when `sr fallback` redid the task (a fallback row whose doer's call came back)."""
    return fallback.active(log.calls_for(conn, row["task_id"])) is not None


def _was_taken_over(conn, row):
    """Brief 24 (decision 6): True when the router took a stopped call of the task over."""
    return takeover.used(log.calls_for(conn, row["task_id"]))


def _was_resumed(conn, row):
    """True when `sr resume` made a call on the task (a `-resume` row; a takeover's row carries resume_of too)."""
    return any(resume.is_resume(c) for c in log.calls_for(conn, row["task_id"]))


def _resume_lines(conn, row, calls, roster, presets):
    """For `sr show`: one line per call `sr resume` made, naming the call it replaced; or, on a
    task a plan limit stopped, the stop line (rules v2.15). A relay task whose preset can't be
    read gets no stop line (the check-stage rule needs the preset)."""
    by_id = {c["call_id"]: c for c in calls}
    lines, resumed = [], False
    for c in calls:
        old = by_id.get(relay.resume_of(c))
        if old is not None and relay.is_takeover(c):  # brief 24 (decision 6): the router's takeover, said as the card
            lines.append(f"Taken over: {availability.name_of(c['agent'])} took over {resume.stopped_text(old)} — "
                         f"replaces call {old['call_id']} ({takeover.why_words(old)}).")
            lines += _late_lines(old)
        elif old is not None:
            why = ("stopped when its process ended" if old["reason_code"] == state.PROCESS_ENDED  # brief 22
                   else "stopped on its plan limit")
            lines.append(f"Resumed: {resume.stopped_text(c)} by {c['agent']} — replaces call {old['call_id']} "
                         f"({old['agent']} {why}).")
            resumed = True
    if resumed:
        return lines
    preset = split.PRESET if _mode(row) == "split" else None
    if _mode(row) in log.CHAINED_MODES:
        preset = presets_mod.for_task(row, presets)[0]
        if preset is None:
            return []
    line = resume.stop_line(row, calls, live=roster.live if roster is not None else None, preset=preset)
    return lines + ([line] if line else [])


def _late_lines(call):
    """Brief 24 (decision 7): a Grok call taken over at overdue: its late answer, when it came, kept and never used; or
    until when it may still come."""
    if call["agent"] != "grok" or call["reason_code"] not in (takeover.OVERDUE, takeover.LATE):
        return []
    if call["reason_code"] == takeover.LATE:
        where = f" ({call['round_file']})" if call["round_file"] else ""
        return [f"Late answer: Grok Bot's answer came {_local(call['finished_at'])}; kept, not used{where}."]
    until = datetime.fromisoformat(call["sent_at"]) + timedelta(minutes=TIMEOUT_MINUTES)
    if until > datetime.now(timezone.utc):
        return [f"Grok Bot's answer may still come until {_local(until.isoformat())}; it won't be used."]
    return []


def _skill_text(row):
    """The skill column: the skill, or `relay:<preset>` for a relay task (display only; a relay
    task has no skill); on a tagged task the tag beside it, `project:<name>` or `chat:<name>` (rules v2.25, decision
    14; rules v2.27, Memory)."""
    text = _skill_word(row)
    tag = log.tag_of(row)
    return f"{text} {tag}" if tag else text


def _skill_word(row):
    if _mode(row) in log.CHAINED_MODES:  # rules v2.21 (D4): the filled slots only when one differs from its default
        return f"relay:{row['preset']}" + "".join(f" {k}={v}" for k, v in _changed_slots(row).items())
    if _mode(row) == "split":
        plan = log.split_plan_of(row)
        return f"split · {len(plan['pieces'])} pieces" if plan else "split · plan"
    return row["skill"] or "-"


def _changed_slots(row, loaded=None):
    """{slot: agent} for each slot whose agent differs from its default, read from the row's stored map against
    config/presets.json (D4: nothing is printed when every slot holds its default). {} when either can't be read."""
    if not presets_mod.slots_of(row):
        return {}
    filled = presets_mod.for_task(row, loaded if loaded is not None else _presets_quietly())[0]
    return presets_mod.changed(filled) if filled is not None else {}


def _presets_quietly():
    """The checked presets for display, or None; `sr log` and `sr show` work without them."""
    try:
        return presets_mod.load_presets(load_roster(send_paths=tuple(SENDERS)), tuple(SENDERS), relay.CONTRACTS,
                                        roles=relay.ROLES, verdicts=relay.VERDICTS)
    except (RosterError, presets_mod.PresetsError):
        return None


def _find(conn, words):
    """No words: the newest task. '5' or '#5': task #5. 'sr-...': that task_id, or a unique prefix of one.
    Anything else: the newest task whose text contains the words. Returns (row, message if missing, its code)."""
    text = " ".join(words).strip()
    if not text:
        return log.newest_task(conn), "No tasks in the log yet.", "unknown_task"
    row, missing, code = log.find_task(conn, text)  # a number, an id or a unique prefix of one (brief 21)
    if code != "usage":
        return row, missing, code
    return log.newest_task_containing(conn, text), f"No task contains '{text}'.", "unknown_task"


def _project_line(row):
    """`  project: <name>` or `  chat: <name>` for the first line of `sr show` on a tagged task, else nothing (rules
    v2.25 and v2.27)."""
    name, chat = log.project_of(row), log.chat_of(row)
    return f"  project: {name}" if name else f"  chat: {chat}" if chat else ""


def _build_call(row, calls):
    """The build call of a project task: the call whose result is the task's (a routed do, its re-ask, a resume or
    fallback row; on a relay the last stage's accepted row). None while there is none (jsonview.build_call)."""
    return jsonview.build_call(row, calls)


def _project_lines(conn, row, secrets, handoff=False, memory=False):
    """After the result on a tagged task: on a project task the entry the router wrote (or `none (<status>)`), and
    with `handoff` the handoff as it was sent to the build call (from the call row's context record; the file may
    have changed); on any tagged task the memory write record (rules v2.27: `memory: stored …`, `skipped …`, `none`),
    and with `memory` the block as it was sent to the build call, from the call row's memory record."""
    name, tag = log.project_of(row), log.tag_of(row)
    lines = []
    if not name and handoff:
        lines.append("This is not a project task, so no handoff was sent.")
    if name:
        lines += _handoff_lines(conn, row, secrets, name, handoff)
    if tag:
        lines += _memory_lines(conn, row, secrets, tag, memory)
    elif memory:
        lines.append("This is not a tagged task, so no memory block was sent.")
    return lines


def _memory_lines(conn, row, secrets, tag, memory):
    writes = [w for w in log.memory_of(row) if not (log.FORGET_KEYS & set(w))]  # brief 30: a Forget mark is not a write
    if writes:
        last = writes[-1]
        lines = [f"memory: stored {last['document_id']}, {last['chars']} characters" if "document_id" in last
                 else f"memory: skipped: {safety.for_terminal(last['skipped'], secrets)}"]
    else:
        lines = ["memory: none"]
    gone = _forgotten_on(row)
    if gone:  # brief 30 (decision 15): the log keeps the task; memory doesn't
        lines.append(f"memory: forgotten {gone} (no block carries it and no search finds it; "
                     f"sr forget {row['n']} --undo remembers it again)")
    if not memory:
        return lines
    call = _build_call(row, log.calls_for(conn, row["task_id"]))
    record = log.call_memory_of(call) if call is not None else None
    if call is None:
        lines.append("Memory block: none yet (the build call has not been made).")
    elif record is None:
        lines.append("Memory block: not kept (a call from before log version 12, or made with no store).")
    elif record.get("unavailable") and record.get("sent"):  # the memory brief, step 2
        lines += [f"Memory block: the store was down at {call['call_id']}; it sent the newest {record['sent']} from the log:",
                  safety.for_terminal(record.get("text", ""), secrets)]
    elif record.get("unavailable"):
        lines.append(f"Memory block: the store was unavailable at {call['call_id']}; the call ran without it.")
    elif record.get("left_out"):
        lines.append(f"Memory block left out of {call['call_id']} (it could not fit Grok's prompt limit; {record.get('found', 0)} found).")
    elif not record.get("sent"):
        lines.append(f"Memory block: nothing remembered under {tag} when {call['call_id']} was sent.")
    else:
        lines += [f"Memory block as sent to {call['call_id']} ({record['sent']} of {record.get('found', record['sent'])} entries"
                  + (f", reused from {record['from']}" if record.get("from") else "") + "):",
                  safety.for_terminal(record.get("text", ""), secrets)]
    searched = _searched_with(log.calls_for(conn, row["task_id"]), call)
    if searched is not None:  # brief 30 (A3): the query the block's search sent, as sent (redacted and cut)
        lines += [f"Searched with ({searched['call_id']}, {len(searched['query']):,} characters):",
                  safety.for_terminal(searched["query"], secrets)]
    lines += _call_memory_lines(log.calls_for(conn, row["task_id"]))
    return lines


def _searched_with(calls, call):
    """Brief 30 (A3): {call_id, query} of the search behind `call`'s block: its own record's query, or, on a call that
    reused a block, the query of the call it came from. None when no search is on record (a call from before brief 30,
    an off or reused block with no searching call)."""
    seen, at = set(), call
    while at is not None and at["call_id"] not in seen:
        seen.add(at["call_id"])
        record = log.call_memory_of(at) or {}
        if record.get("query"):
            return {"call_id": at["call_id"], "query": record["query"]}
        source = record.get("from")
        at = next((c for c in calls if c["call_id"] == source), None) if source else None
    return None


def _forgotten_on(row):
    """Brief 30 (decision 15): the date of the owner's Forget when it stands (its newest mark), else None."""
    marks = [w for w in log.memory_of(row) if log.FORGET_KEYS & set(w)]
    return marks[-1].get("forgotten") if marks else None


def _call_memory_lines(calls):
    """Rules 2.28 (Memory, the `sr show` bullet): after the block, one line per call on the task from its memory
    record: `<kind> <agent>: sent <n> of <found>`, `left out (<with> > <limit>)` on a Grok call (a record from before
    the numbers says `left out` alone), `unavailable`, `not kept` for a call with no record, and `, from <call_id>`
    when the block was the one an earlier call got. A stage names its number; a re-ask says so."""
    lines = []
    for c in calls:
        kind = c["kind"]
        if kind in log.STAGE_KINDS:
            kind = f"stage {c['stage']}" + (" re-ask" if c["kind"] == "reask" else "")
        record = log.call_memory_of(c)
        if record is None:
            state = "not kept"
        elif record.get("off"):  # brief 27: memory was off for this call
            state = "off"
        elif record.get("unavailable"):
            state = f"unavailable, sent {record['sent']} from the log" if record.get("sent") else "unavailable"
        elif record.get("left_out"):
            state = "left out"
            if "with" in record and "limit" in record:
                state += f" ({record['with']} > {record['limit']})"
        else:
            state = f"sent {record.get('sent', 0)} of {record.get('found', 0)}"
        if record and record.get("from"):
            state += f", from {record['from']}"
        lines.append(f"{kind} {c['agent']}: {state}")
    return lines


def _handoff_lines(conn, row, secrets, name, handoff):
    lines = []
    writes = log.handoff_of(row)
    folder = projects.folder_of(name)
    where = f"HANDOFF.md in {safety.one_line(str(folder))}" if folder else f"project {name} is no longer registered"
    if writes:
        last = writes[-1]
        lines += [f"Handoff entry ({where}, {last['lines']} lines after the write):",
                  safety.for_terminal(last["text"], secrets)]
        for earlier in writes[:-1]:
            lines += [f"Earlier line ({earlier['lines']} lines after the write):", safety.for_terminal(earlier["text"], secrets)]
    else:
        lines.append(f"Handoff entry: none ({_status_word(row)})")
    found = log.project_files_of(row) or {}  # brief 29.1 (decision 1): the entry holds no id; sr show names it
    if found.get("commit") and found.get("state") in ("landed", "undone"):
        lines.append(f"Landed as {gitops.short(found['commit'])} on {safety.one_line(found.get('branch') or '-')}."
                     + (f" Undone as {gitops.short(found['undo_commit'])}." if found.get("undo_commit") else ""))
    if handoff:
        call = _build_call(row, log.calls_for(conn, row["task_id"]))
        record = log.context_of(call) if call is not None else None
        if record is None:
            lines.append("No handoff was sent yet: the build call has not been made.")
        elif record.get("left_out"):
            lines.append(f"Handoff left out of {call['call_id']} (it could not fit Grok's prompt limit; {record['total']} lines).")
        else:
            lines += [f"Handoff as sent to {call['call_id']} ({record['lines']} of {record['total']} lines):",
                      safety.for_terminal(record["text"], secrets)]
        text, owner = spec_mod.copy_of(rounds.log_folder(conn), row)  # brief 33.2 (decision 2.7): after the handoff
        sent = (record or {}).get("spec") if record is not None else None
        if text is not None and sent is not None and sent.get("left_out"):
            lines.append(f"SPEC.md left out of {call['call_id']} (it could not fit Grok's prompt limit; {sent.get('chars')} characters).")
        elif text is not None:
            lines += [f"SPEC.md as sent (tasks/{owner}/SPEC.md, {len(text):,} characters, hash {spec_mod.digest(text)}):",
                      safety.for_terminal(text, secrets)]
    return lines


def cmd_show(*, conn, words, secrets=(), history=False, stages=False, pieces=False, roster=None, presets=None,
             handoff=False, memory=False, as_json=False, config=None, out=print, notes_flag=False):
    """One task in full. The result shown is the furthest one; with history=True, every call
    the task made instead, the original result and the fix list among them. On a relay task:
    the preset, one line per stage, then the check; stages=True also prints each stage's text
    (rules v2.12: stage results are hidden unless the chain stopped or the owner asks)."""
    row, missing, code = _find(conn, words)
    if row is None:
        receipt.mark(out, code=code)
        out(safety.for_terminal(missing, secrets))
        return 1
    if as_json:  # brief 21, B3: one JSON document, read only
        preview = preview_availability(roster, config) if roster is not None and config is not None else None  # brief 24
        receipt.deliver(out, jsonview.show_view(conn, row, live=roster.live if roster else None, loaded=presets, roster=roster,
                                                available=preview, send_paths=tuple(SENDERS)))  # brief 29: the menu
        return 0
    if history:
        return _show_history(conn, row, secrets, out, pins=_pins_of(roster))
    if notes_flag:  # brief 30 (decision 9): the router notes kept with the task and, call by call, what each was sent
        out(f"#{row['n']}  {row['task_id']}  {row['status']}  created {_local(row['created_at'])}{_project_line(row)}")
        for line in _show_notes_lines(conn, row, secrets):
            out(line)
        return 0
    if _mode(row) in ("relay", "split", "plan"):
        return _show_relay(conn, row, secrets, stages, out, roster=roster, presets=presets, pieces=pieces,
                           handoff=handoff, memory=memory)
    of = ""
    if _mode(row) == "piece":  # brief 11: a piece names its split on the first line
        parent = log.get_task(conn, row["parent"])
        of = f"  piece of task #{parent['n']}" if parent is not None else ""
    out(f"#{row['n']}  {row['task_id']}  {row['status']}  created {_local(row['created_at'])}{of}{_project_line(row)}")
    out(_jev_row_text(row))
    source = f" (chosen by {row['skill_source']})" if row["skill_source"] else ""
    out(f"Skill: {row['skill'] or '-'}{source}")
    for line in _answer_lines(conn, row):  # brief 22 (decision 2): a floor row and the task that answered it
        out(line)
    out(f"Doer: {_doer_text(row, log.calls_for(conn, row['task_id']))}   Checker: {row['checker'] or '-'}   "
        f"Check: {row['check_state'] or '-'}")
    if row["check_note"]:
        out(f"Note: {safety.for_terminal(row['check_note'], secrets)}")
    out("Task:")
    out(safety.for_terminal(row["task"], secrets))
    files_lines = _files_lines(row)
    if files_lines:
        out("Files:")
        for line in files_lines:
            out(line)
    if log.web_of(row):  # rules v2.22
        out("web: on (sent with --web)")
    chosen = log.models_of(row)  # brief 33.3 (decision 4): the task's own choices
    if chosen:
        out("models: " + ", ".join(
            f"{a}={e.get('model') or '-'}" + (f" (effort {e['effort']})" if e.get("effort") else "") for a, e in chosen.items()))
    result, status = row["result"], row["status"]
    holder = _held_by(conn, row)
    if holder is not None:
        out(f"(no result yet: {split.held_words(holder)}; `sr check` sends it once #{holder['n']} is back)")
    elif status in ("queued", "sent"):
        out(f"(no result yet, status {status}; run `sr check` to move it on)")
    elif status == "timed_out":
        out(f"(no result: timed out after {TIMEOUT_MINUTES} minutes)")
    elif status == "cancelled":
        out("(cancelled by you)")
    elif status == "returned":
        why = (row["route_reason"] or "returned: ").removeprefix("returned: ")
        if log.calls_for(conn, row["task_id"]):  # it came back between calls (rules v2.25 and v2.29)
            out(f"(came back to you: {why}. Its earlier calls stay in the log; nothing was delivered.)")
        else:
            out(f"(came back to you: {why}. Nothing was sent to an agent.)")
    elif status == "failed":
        out("Error:")
        out(safety.for_terminal(result, secrets))
    elif not result:
        out("(empty result)")
    else:
        out("Result:")
        _print_done(conn, row, secrets, out)
    url = row["result_url"]
    if isinstance(url, str) and url.startswith("https://"):
        out(f"Issue: {safety.for_terminal(url, secrets)}")
    calls = log.calls_for(conn, row["task_id"])
    for line in _round_lines(calls, rounds.log_folder(conn)):  # brief 21, C1: before the project lines and the rescue offers, which stay last
        out(line)
    for line in _project_lines(conn, row, secrets, handoff, memory):  # rules v2.25 and v2.27: the entry, the write record
        out(line)
    for line in _fallback_lines(row, calls, None, secrets):
        out(line)
    for line in _resume_lines(conn, row, calls, roster, presets):
        out(line)
    line = _fallback_line(conn, row["task_id"], SimpleNamespace(presets=presets, live=roster.live if roster else None))
    if line:
        out(line)
    if stages:
        out("This is not a relay task, so it has no stages.")
    if pieces:
        out("This is not a split task, so it has no pieces.")
    return 0


def _show_notes_lines(conn, row, secrets):
    """Brief 30 (decision 9): `sr show <n> --notes`: the copy the task's calls send from (its own, or its split's), then
    one line per call: the sections it was sent and their characters, the judge and planner parts, or left out."""
    text, owner = notes.copy_of(rounds.log_folder(conn), row)
    if text is None:
        return ["Router notes: none kept with this task (blank at intake, or a task from before brief 30); its calls "
                "were sent none."]
    whose = "" if owner == row["task_id"] else f", its split's ({owner})"
    lines = [f"Router notes kept with this task{whose} ({notes.digest(text)}, {len(text):,} characters):",
             safety.for_terminal(text, secrets)]
    titles = dict(notes.SECTIONS)
    for c in log.calls_for(conn, row["task_id"]):
        kind = c["kind"] if c["kind"] not in log.STAGE_KINDS else f"stage {c['stage']} {c['role']}" + (
            " re-ask" if c["kind"] == "reask" else "")
        record = (log.context_of(c) or {}).get("notes")
        if record is None:
            state = "none"
        elif record.get("left_out"):
            state = f"left out ({record.get('chars', 0):,} characters past Grok's limit)"
        else:
            sent = ", ".join(f"{titles.get(k, k)} {v:,}" for k, v in (record.get("sections") or {}).items())
            extra = "".join([" + the judge line" if record.get("judge") else "",
                             " + the planner part" if record.get("planner") else ""])
            state = f"sent {sent}{extra}"
        lines.append(f"{c['call_id']} {kind} {c['agent']}: {state}")
    return lines


def _answer_lines(conn, row):
    """Brief 22 (decision 2): the link between a Jev floor row and the task the owner sent to answer it."""
    new = log.answering_task(conn, row["task_id"])
    if new is not None:
        return [f"Answered by #{new['n']} {new['task_id']} (your label: {new['skill'] or '-'})."]
    floor = log.answered_task(conn, row["task_id"])
    if floor is not None and floor["reason_code"] == "not_routed":  # brief 29.1 (decision 3): Send as <skill>
        return [f"Answers #{floor['n']} {floor['task_id']} (Jev labeled it {floor['jev_label'] or '-'}, which version 2 "
                "doesn't route)."]
    if floor is not None:
        return [f"Answers #{floor['n']} {floor['task_id']} (Jev was unsure)."]
    return []


def _fallback_lines(row, calls, preset, secrets):
    """For `sr show`: one line per `sr fallback` row, naming the call it replaces (a stopped one says it
    doesn't count), then, when the redo also failed twice, both attempts, original first."""
    by_id = {c["call_id"]: c for c in calls}
    lines = []
    for c in calls:
        old = by_id.get(log.fallback_of(c))
        if old is None:
            continue
        what = resume.stopped_text(c)
        if c["status"] == "failed":
            why = "plan limit" if c["reason_code"] == plan_limit.CODE else "failed"
            lines.append(f"Fallback: {what} by {c['agent']} stopped ({why}) — it doesn't count.")
        else:
            lines.append(f"Fallback: {what} by {c['agent']} — replaces call {old['call_id']} "
                         f"({old['agent']}'s result failed its check twice).")
    if row["status"] == "done" and row["check_state"] == "failed":
        lines += _both_attempts_lines(row, calls, preset, secrets)
    return lines


def _split_plan_lines(conn, row, roster, secrets):
    """`sr show` on a split (brief 11, phase E): the piece count, the Jev line, then the plan: each piece with
    its task number and state (or `(no task yet)` before the approval) and where it goes, the text that runs,
    the owner's edit beside the planner's text, and the joining line."""
    plan = log.split_plan_of(row)
    lines = [f"Split: {len(plan['pieces'])} pieces" if plan else "Split: (no plan stored)",
             "Jev: not asked (split task; Jev labels each piece)"]
    if plan is None:
        return lines
    rows = {r["task_id"]: r for r in log.pieces_of(conn, row["task_id"])}
    lines.append("Plan:")
    for k, piece in enumerate(plan["pieces"], 1):
        text = safety.for_terminal(split.text_of(piece), secrets)
        r = rows.get(piece["id"])
        if r is None:
            where = (_piece_route(piece["label"], roster, piece.get("choice"), tagged=log.project_of(row) is not None)
                     if piece["label"] and roster else "-")
            lines.append(f"  {k}. (no task yet) → {where}: {text}")
        else:
            state, words = ("skipped", None) if piece["skipped"] else split.piece_state(r)
            held = _held_text(conn, r) if state == "waiting" else None
            if held is not None:
                state = held
            else:
                state = f"{state} ({words})" if state == "waiting" else (f"{state}: {words}" if words else state)
            check = r["checker"] or ("no check" if r["check_state"] == "not_needed" else "-")
            if log.runs_preset(r):  # brief 29: a piece of another team names its team
                lines.append(f"  {k}. #{r['n']} {state} · {r['preset']} · {r['agent'] or '-'} / {check}: {text}")
            else:
                lines.append(f"  {k}. #{r['n']} {state} · {r['skill'] or '-'} · {r['agent'] or '-'} / {check}: {text}")
        if piece.get("edited_text") is not None:
            lines.append(f"     (edited; the planner wrote: {safety.for_terminal(piece['planner_text'], secrets)})")
    lines.append(f"Join: {safety.for_terminal(plan['join'], secrets)}")
    return lines


def _split_pieces_lines(conn, row, secrets):
    """`sr show <n> --pieces`: each piece's result, in plan order."""
    plan = log.split_plan_of(row)
    if plan is None:
        return ["(no plan stored, so no pieces)"]
    rows, lines = {r["task_id"]: r for r in log.pieces_of(conn, row["task_id"])}, ["Piece results:"]
    for k, piece in enumerate(plan["pieces"], 1):
        r = rows.get(piece["id"])
        if r is None:
            lines.append(f"Piece {k} · (no task yet)")
            continue
        state = "skipped" if piece["skipped"] else (r["check_state"] or r["status"])
        lines.append(f"Piece {k} · #{r['n']} · {r['agent'] or '-'} · {state}:")
        lines.append(safety.for_terminal(r["result"], secrets) if r["result"] else "(no result)")
    return lines


def _team_piece_jev(conn, row):
    """A piece of another team: Jev's label from its split's plan, which routes nothing (brief 29, decision 9)."""
    if not log.is_piece(row):
        return None
    parent = log.get_task(conn, row["parent"])
    plan = log.split_plan_of(parent) if parent is not None else None
    k = split.piece_index(plan, row["task_id"]) if plan else None
    piece = plan["pieces"][k - 1] if k else None
    words = splitview.jev_words(piece.get("label"), split.team_of(piece)) if piece else None
    return f"{words} (labeled at plan time; tokens counted on its split)" if words else None


def _split_waiting_text(conn, row):
    """What a split waiting with the owner waits on, for `sr show`."""
    n = row["n"]
    if row["check_note"] == log.AWAITING_APPROVAL:
        return f"(waiting for your approval: sr split --go {n})"
    plan = log.split_plan_of(row) or {"pieces": []}
    rows = {r["task_id"]: r for r in log.pieces_of(conn, row["task_id"])}
    done = sum(1 for p in plan["pieces"] if not p["skipped"] and p["id"] in rows
               and split.piece_state(rows[p["id"]])[0] == "done")
    return (f"(waiting for its pieces: {done} of {len(plan['pieces'])} done; `sr check` or `sr split --go {n}` "
            "moves it on)")


def _show_relay(conn, row, secrets, stages, out, *, roster=None, presets=None, pieces=False, handoff=False, memory=False):
    """`sr show` on a relay task: the preset, the stage lines, the checker and check, the task,
    the stage results when asked for or when the chain stopped, then the result or the failure.
    On a split task (brief 11): the plan with each piece's task number and status, and the joining
    line, in place of the preset; `pieces` prints each piece's result."""
    calls = log.calls_for(conn, row["task_id"])
    is_split = _mode(row) == "split"
    of = ""
    if log.is_piece(row):  # brief 29: a piece of another team names its split, as a route piece does
        parent = log.get_task(conn, row["parent"])
        if parent is not None and parent["mode"] == auto.MODE:  # brief 34: a run's step names its run and its step
            of = f"  step {(log.plan_step_of(row) or {}).get('step')} of run #{parent['n']}"
        else:
            k = split.piece_index(log.split_plan_of(parent) or {"pieces": []}, row["task_id"]) if parent else None
            of = f"  piece {k} of task #{parent['n']}" if parent is not None else ""
    out(f"#{row['n']}  {row['task_id']}  {_status_word(row)}  created {_local(row['created_at'])}{of}{_project_line(row)}")
    if is_split:
        for line in _split_plan_lines(conn, row, roster, secrets):
            out(line)
    else:
        out(f"Relay: {row['preset']}")
        changed = _changed_slots(row, presets)
        if changed:  # D4: only when a slot differs from its default
            out("Slots: " + ", ".join(f"{k} {v}" for k, v in changed.items()) + " (the rest are the defaults)")
        out(_team_piece_jev(conn, row) or "Jev: not asked (relay task)")
    out("Stages:")
    lines = relay.stage_lines(row, calls)
    for line in lines or ["(none yet)"]:
        out(f"  {line}")
    n = relay.checked_by_stage(row)
    if n is not None:  # rules v2.13: the check was the chain's own stage n
        out(f"check: by stage {n} ({row['checker']}): {row['check_state']}")
    else:
        out(f"Checker: {row['checker'] or '-'}   Check: {row['check_state'] or '-'}")
        if row["check_note"]:
            out(f"Note: {safety.for_terminal(row['check_note'], secrets)}")
    out("Task:")
    out(safety.for_terminal(row["task"], secrets))
    if stages:
        out("Stage results:")
        described = relay.describe_calls(calls)
        stage_calls = [c for c in calls if c["kind"] in log.STAGE_KINDS]
        for (head, text), call in zip(described, stage_calls):
            out(head)
            record = log.search_of(call)
            if record is not None:
                out(_search_text(record))
            if text:
                out(safety.for_terminal(text, secrets))
        if not described:
            out("(none yet)")
    if is_split and pieces:
        for line in _split_pieces_lines(conn, row, secrets):
            out(line)
    elif pieces:
        out("This is not a split task, so it has no pieces.")
    vote_preset = presets_mod.for_task(row, presets)[0] if not is_split else None
    if vote_preset is not None and vote_preset.tallies and (
            relay.awaiting_pick(row) or relay.picked(row) is not None
            or relay.CHECKED_BY_VOTE.fullmatch(row["check_note"] or "")):  # rules v2.24, decision 11
        for line in _round_lines(calls, rounds.log_folder(conn)) + [""] + _vote_lines(row, calls, vote_preset, secrets):
            out(line)
        return 0
    if not is_split and (relay.awaiting_pick(row) or relay.picked(row) is not None):  # rules v2.16: the pick
        preset = presets_mod.for_task(row, presets)[0]
        for line in _round_lines(calls, rounds.log_folder(conn)):  # brief 21, C1: before the block, whose pick line stays last
            out(line)
        if preset is None:
            out(f"(the preset {row['preset']} can't be read, so the candidates can't be paired with their reviews; "
                f"`sr show {row['n']} --stages` prints every stage)")
        else:
            out("")  # The owner: a blank line between the task text and the block
            for line in _versus_lines(row, calls, preset, secrets):
                out(line)
        return 0
    result, status = row["result"], row["status"]
    if status in ("queued", "sent"):
        out(f"(no result yet, status {status}; run `sr check` to move it on)")
    elif status == "timed_out":
        out(f"(no result: timed out after {TIMEOUT_MINUTES} minutes)")
    elif status == "cancelled":
        out("(cancelled by you)")
    elif status == "returned" and is_split:
        out(_split_waiting_text(conn, row))
    elif status == "failed" and is_split and (result or "").startswith("no split: "):
        for line in _no_split_lines(row, result.removeprefix("no split: ")):
            out(line)
    elif status == "failed":
        shown = safety.for_terminal(result, secrets)
        prefix = "split failed" if is_split else "relay failed"
        out(prefix.upper() + shown[len(prefix):] if shown.startswith(prefix) else f"Error:\n{shown}")
        if not stages:
            _print_stages(conn, row["task_id"], secrets, out)
    elif not result:
        out("(empty result)")
    else:
        out("Result:")
        _print_done(conn, row, secrets, out)
    for line in _round_lines(calls, rounds.log_folder(conn)):  # brief 21, C1: before the project lines and the rescue offers, which stay last
        out(line)
    for line in _plan_show_lines(conn, row, secrets):  # brief 33.2 (decision 11): a plan's steps, the inherited ones done
        out(line)
    for line in _project_lines(conn, row, secrets, handoff, memory):  # rules v2.25 and v2.27: the entry, the write record
        out(line)
    preset = split.PRESET if is_split else presets_mod.for_task(row, presets)[0]
    for line in _fallback_lines(row, calls, preset, secrets):
        out(line)
    for line in _resume_lines(conn, row, calls, roster, presets):
        out(line)
    line = _fallback_line(conn, row["task_id"], SimpleNamespace(presets=presets, live=roster.live if roster else None))
    if line:
        out(line)
    return 0


def _search_text(record):
    """One line for a call's search record (build brief 8): its state and how many queries Claude ran;
    more than search.MAX_SEARCHES is said, never refused."""
    if record.get("state") != search.ALLOWED:
        return f"search: {record.get('state')}"
    count = record.get("count")
    if count is None:
        return "search: allowed \u2014 queries not reported"
    more = f" (more than {search.MAX_SEARCHES})" if count > search.MAX_SEARCHES else ""
    return f"search: allowed \u2014 {count} {'query' if count == 1 else 'queries'}{more}"


def _round_text(call):
    """Where a call's round file is, or why there is none (rules v2.30, Round outputs)."""
    if call["round_file"]:
        return call["round_file"]
    if call["status"] == "sent":
        return "not back yet"
    return "no output" if call["text"] is None else "not kept"


def _round_lines(calls, folder=None):
    """`sr show`: each call's round file in order; one line when none was kept (a task from before log version 14). Brief
    29.1 (decision 22): a check, re-check or fix round names its kept prompt after it."""
    if not calls:
        return []
    found = [_round_text(c) for c in calls]
    if all(f == "not kept" for f in found):
        return ["Round files: not kept"]
    lines = ["Round files:"]
    for k, (c, f) in enumerate(zip(calls, found), 1):
        given = rounds.prompt_file(folder, c, k)
        lines.append(f"  {k:02d} {_history_kind(c)} by {c['agent']}: {f}" + (f" (prompt: {given})" if given else ""))
    return lines


def _history_kind(call):
    if call["kind"] in log.STAGE_KINDS:
        return f"stage {call['stage']} re-ask" if call["kind"] == "reask" else f"stage {call['stage']} {call['role']}"
    if call["kind"] == "do" and context.DO_REASK in call["call_id"]:  # rules v2.25: the doer's one contract re-ask
        return "do re-ask"
    return call["kind"]


def _pins_of(roster):
    """Brief 33.3 (decision 7): ChatGPT's and Cursor's pins, so a row from before log 20 reads as its agent ran then."""
    if roster is None:
        return None
    return {name: roster.model(name) for name in ("chatgpt", "cursor")}


def _show_history(conn, row, secrets, out, pins=None):
    """Every call a finished task made, oldest first: kind, agent, status, time, verdict, text."""
    out(f"#{row['n']}  {row['task_id']}  {row['status']}  Check: {row['check_state'] or '-'}")
    if row["status"] in ("queued", "sent"):
        out("This task is still open; run `sr check` to move it on. Its history shows once it has ended.")
        return 1
    calls = log.calls_for(conn, row["task_id"])
    if not calls:
        out("This task has no call history: it is from before the calls table (2026-10-13).")
        return 0
    for n, call in enumerate(calls, 1):
        when = _local(call["sent_at"])
        if call["finished_at"] and call["finished_at"] != call["sent_at"]:
            when += f" -> {_local(call['finished_at'])}"
        head = f"{n}. {_history_kind(call)} by {call['agent']}: {call['status']}"
        if call["verdict"]:
            head += f" {call['verdict']}"
        if call["reason_code"] == plan_limit.CODE:
            head += ", plan limit"
        if relay.resume_of(call):
            how = "took over" if relay.is_takeover(call) else "resumed"  # brief 24 (decision 6)
            head += f", {how} \u2014 replaces call {call['resume_of']}"
        if log.fallback_of(call):
            head += f", fallback \u2014 replaces call {call['fallback_of']}"
        served = relay.served_text(log.served_of(call))  # rules v2.28: a Cursor call names the model that answered
        if served:
            head += f", {served}"
        head += f", {when}"
        if call["url"]:
            head += f" ({safety.for_terminal(call['url'], secrets)})"
        out(head)
        asked = models.asked_of(call, pins) if call["agent"] in models.AGENTS else None  # brief 33.3 (decision 7)
        if asked:
            record = log.served_of(call) or {}
            arrow = f" -> {record['model']}" if record.get("model") else " -> served unknown"
            limit = f", limit {call['time_limit']} s" if "time_limit" in call.keys() and call["time_limit"] else ""
            effort = f", effort {call['effort']}" if "effort" in call.keys() and call["effort"] else ""
            out(f"  model: {asked}{arrow}{limit}{effort}")
        stream = (log.served_of(call) or {}).get("stream") if call["agent"] == "chatgpt" else None
        if stream:  # lift brief 3, row 2: ChatGPT's raw stream of a copy call
            out(f"  raw stream: {stream}")
        less = _less_line_for(call)  # lift brief 1, row 3: a call that ran with less than its role allows
        if less:
            out(f"  {less}")
        record = log.search_of(call)
        if record is not None:
            out(f"  {_search_text(record)}")
            for query in record.get("queries") or []:
                out(f"    {safety.for_terminal(query, secrets)}")
        if call["text"]:
            out(safety.for_terminal(call["text"], secrets))
    return 0


def _jev_row_text(row):
    status = row["jev_status"]
    if status == "not_asked":
        return "Jev: not asked (relay task)"
    if status == "over_cap":
        return "Jev: not asked (this month's token cap was reached)"
    # brief 11 (D2): a piece's Jev tokens are counted on its split's row, labeled at plan time
    tokens = "tokens counted on its split" if _mode(row) == "piece" else f"{row['jev_tokens']} tokens"
    if status == "error":
        return f"Jev: error {row['jev_error'] or '-'} ({tokens})"
    return f"Jev: {row['jev_label']}, confidence {_confidence(row['jev_confidence'])} ({status}, {tokens})"


def _summary(row):
    return f"#{row['n']} {row['task_id']} {_agent_text(row)} {row['status']}: {_one_line(row['task'], 60)}"


CANCEL_WAIT_SECONDS = 10  # brief 22 (decision 5): how long `sr cancel` waits to see a signalled run stop
CANCEL_POLL_SECONDS = 0.25


def cmd_cancel(*, conn, words, kill=None, sleep=None, clock=None, go_on=None, out=print):
    """`sr cancel` (_cancel); then, when it cancelled a piece of a split, the split goes on in the same command (brief 29,
    decision 11: the other pieces run as their holds allow, and only the join waits on a blocked piece)."""
    code = _cancel(conn=conn, words=words, kill=kill, sleep=sleep, clock=clock, out=out)
    if code == 0 and go_on is not None:
        row = log.find_task(conn, " ".join(words).strip())[0] if " ".join(words).strip() else None
        if row is not None and log.is_piece(row) and row["status"] == "cancelled":
            went = go_on(row)
            if went == 130:
                return 130
    return code


def _cancel(*, conn, words, kill=None, sleep=None, clock=None, out=print):
    """Cancel a queued or sent task. Stored as the status 'cancelled'. Build brief 22 (decision 5): when another
    process's run is on the task and that run is alive (its pid and its start time both match), the task is marked
    cancelled first and the run gets SIGINT, the path Ctrl+C takes; `kill`, `sleep` and `clock` are injected (main
    passes the real ones). A pid whose start time doesn't match, or one `ps` can't judge, is never signalled."""
    text = " ".join(words).strip()
    if not text:
        open_rows = log.open_tasks(conn)
        if not open_rows:
            receipt.mark(out, code="wrong_state")
            out("Nothing to cancel: no task is queued or sent.")
            return 1
        if len(open_rows) > 1:
            receipt.mark(out, code="ambiguous_task")
            out("More than one task is open. Say which one, for example `sr cancel 5`:")
            for r in open_rows:
                out(f"  {_summary(r)}")
            return 1
        row = open_rows[0]
    else:
        row, missing, code = log.find_task(conn, text)  # a number, an id or a unique prefix of one (brief 21)
        if code == "usage":
            receipt.mark(out, code="usage")
            out("Give a task number from `sr log` (for example `sr cancel 5`) or a task_id.")
            return 1
        if row is None:
            receipt.mark(out, code=code)
            out(safety.for_terminal(missing))
            return 1
    receipt.mark(out, task_id=row["task_id"])
    if _mode(row) == "split" and row["status"] == "returned":  # The owner, before phase F: a waiting split can end
        gone = _copy_project_gone(row)  # brief 29.1 (decision 6): never a copy whose project isn't registered here
        if gone:
            receipt.mark(out, code="project_unknown")
            out(f"Refused: {gone}. Nothing was cancelled or removed.")
            return 2
        return _cancel_split(conn, row, out, kill, sleep, clock)  # brief 29: a project split's open pieces end too
    if row["status"] == "returned" and row["reason_code"] == "needs_label" and not row["answered_by"]:
        try:  # brief 22 (decision 2): a Jev floor question nobody will answer
            log.cancel_floor_row(conn, row["task_id"])
        except log.StateError:
            receipt.mark(out, code="state_changed")
            out(f"It just changed to {_status_text(log.get_task(conn, row['task_id']))}; nothing to cancel.")
            return 1
        out(f"Cancelled {_summary(row)}")
        out("Its Jev floor question is closed; Jev's label stays on the row.")
        return 0
    if plan_mod.waiting_answers(row):  # brief 33.4 (decision 5): Cancel ends the wait and removes the copy
        gone = _copy_project_gone(row)
        if gone:
            receipt.mark(out, code="project_unknown")
            out(f"Refused: {gone}. Nothing was cancelled or removed.")
            return 2
        with _hold_interrupts():
            log.set_cancelled(conn, row["task_id"], allowed_from=("returned",))
            filecalls.remove_copy(conn, row["task_id"])
        out(f"Cancelled {_summary(row)}")
        out("Its questions are closed and its copy is removed. Nothing was written.")
        return 0
    run = runs.holder(row)
    live = runs.alive(*run) if run is not None and run != runs.me() else False
    if _mode(row) == auto.MODE and row["status"] == "returned":  # brief 34 (decision 1): a stopped run's cancel is Discard run
        with _hold_interrupts():
            log.set_cancelled(conn, row["task_id"], allowed_from=("returned",))
        return _discard(conn, log.get_task(conn, row["task_id"]), out, words="Cancelled")
    if _mode(row) == auto.MODE and row["status"] in ("queued", "sent"):  # brief 34 (decision 4): a running run's cancel
        return _cancel_run(conn, row, run, live, kill, out)  # is a stop: the copy kept, --on goes on from there
    if filecalls.waiting(row) and live is not True:  # brief 28 (decision 13): cancel on a waiting change is a discard
        return _discard(conn, row, out, words="Cancelled")
    gone = _copy_project_gone(row)
    if gone and row["status"] in ("queued", "sent"):
        receipt.mark(out, code="project_unknown")
        out(f"Refused: {gone}. Nothing was cancelled or removed.")
        return 2
    if row["status"] not in ("queued", "sent"):
        if live is True:  # brief 22: a resume or fallback in flight on an ended row: its own Ctrl+C, the row left alone
            stopped = _signal_run(conn, row, run, kill, sleep, clock)
            out(f"Sent Ctrl+C to the run on #{row['n']} (pid {run[0]}); {_stopped_words(stopped)}. "
                f"#{row['n']} is as it was ({row['status']}).")
            return 0
        receipt.mark(out, code="wrong_state")
        out(_summary(row))
        out(f"It is already {row['status']}; nothing to cancel.")
        return 1
    try:
        log.set_cancelled(conn, row["task_id"])
    except log.StateError:
        receipt.mark(out, code="state_changed")
        now = log.get_task(conn, row["task_id"])
        out(_summary(now))
        out(f"It just changed to {now['status']}; nothing to cancel.")
        return 1
    out(f"Cancelled {_summary(row)}")
    out("Logged as cancelled.")
    copy_kept = filecalls.active(row)  # brief 28 (decision 18): cancel removes the copy (after the run is stopped)
    grok_out = any(c["agent"] == "grok" and c["status"] == "sent" for c in log.calls_for(conn, row["task_id"]))
    if live is True:  # brief 22 (decision 5): its run gets Ctrl+C; it stops without writing the call
        stopped = _signal_run(conn, row, run, kill, sleep, clock)
        out(f"Sent Ctrl+C to its run (pid {run[0]}); {_stopped_words(stopped)}.")
    elif live is None:
        out(f"Couldn't tell whether its run (pid {run[0]}) is still going, so it was not signalled; if it is, that "
            "window will say its answer was not saved.")
    elif run is not None and run != runs.me():  # a run that ended (or whose pid is another process now): cleared
        log.clear_run(conn, row["task_id"], *run)
    if live is not True:
        if grok_out or row["agent"] == "grok":
            out("Only the log changed: Grok may still run it, and its issue will stay open.")
        elif live is not None:
            out("If it is still running in another window, that window will say its answer was not saved.")
    if copy_kept:  # brief 29.1 (decision 7f): only a copy that was removed is said to be
        if filecalls.remove_copy(conn, row["task_id"]):
            out("Its copy of the project is removed; the folder is as it was.")
        elif log.is_piece(row):
            out("The split's copy of the project is kept: its other pieces and its join build there.")
    return 0


def _cancel_run(conn, row, run, live, kill, out):
    """Brief 34 (decision 4): `sr cancel` on a running run stops it after the call in progress (Ctrl+C to its process,
    which writes the stop: the step in progress reads stopped, the copy is kept) and never ends it; a run whose process
    is gone is stopped here. The row's status never goes to cancelled: a cancelled run would be no run to go on with."""
    n, pid = row["n"], run[0] if run else None
    if run is not None and run == runs.me():  # from inside the run's own process (a test): its own interrupt
        out(f"Auto: run #{n} stops after the call in progress and keeps its copy; sr auto {log.project_of(row)} --on goes on from there.")
        (kill or os.kill)(run[0], signal.SIGINT)
        return 0
    if live is True:
        out(f"Sent Ctrl+C to run #{n} (pid {pid}): it stops after the call in progress and keeps its copy; "
            f"sr auto {log.project_of(row)} --on goes on from there.")
        (kill or os.kill)(pid, signal.SIGINT)
        return 0
    if live is None:
        out(f"Couldn't tell whether run #{n}'s process (pid {pid}) is still going, so it was not signalled; run sr check "
            "later, or sr auto --off.")
        return 1
    record = auto.stale_running_stopped(log.auto_of(row) or {})  # no live process: the stop is written here
    with _hold_interrupts():
        log.set_auto(conn, row["task_id"], record)
        if run is not None:
            log.clear_run(conn, row["task_id"], *run)
    _auto_stop(conn, row["task_id"], "cancelled", "sr cancel (its process was gone)", step=auto.next_open(record), out=out)
    return 0


LANDS_FOLDER = "lands"  # brief 28: the land journal beside the log, under run/


def _journal_dir():
    return DB_PATH.parent / runs.FOLDER_NAME / LANDS_FOLDER


def _project_lock(name, *, task_id=None, conn=None, code="land_refused"):
    """Brief 28 (`/break-ui`): the project's one-writer lock, beside the log under run/locks/."""
    if not name:
        return contextlib.nullcontext()
    return landing.project_lock(name, folder=DB_PATH.parent / runs.FOLDER_NAME, task_id=task_id, conn=conn, code=code)


def _delivered_text(row, calls):
    """The text a done task delivered, `## Handoff` section and all: the check loop's furthest result, or (brief 29.1,
    decision 9) a picked versus candidate's build, without its file blocks."""
    if row["status"] != "done":
        return None
    if _mode(row) == "relay" and relay.picked(row) in ("a", "b"):
        preset = presets.for_task(row, _presets_quietly())[0]
        found = next((c for c in relay.candidates(log.fallback_view(calls), preset) if c.letter == relay.picked(row)),
                     None) if preset is not None else None
        build = relay.accepted(log.fallback_view(calls), found.stage) if found is not None else None
        return relay.without_file_blocks(build["text"]) if build is not None else None
    step = checking.ending_of(row, calls)
    return step.result if step is not None else None


def _land_entry(conn, row, anyway=False):
    """The task's handoff entry, built from its delivered `## Handoff` section as at delivery (decision 10). `anyway`
    (brief 29.1, decision 21): a failed check's change, so the entry comes from the furthest result's section, or the
    build's when the fix round missed its handoff contract, never the failed line."""
    calls = log.calls_for(conn, row["task_id"])
    if _mode(row) == "plan":  # brief 33.1 (decision 9): the router's entry; a plan's calls return no `## Handoff`
        return plan_mod.land_entry(row, f"{_now():%Y-%m-%d}")
    if _mode(row) == auto.MODE:  # brief 34 (decision 2): one entry built from the steps' sections
        return _auto_entry(conn, row)
    if anyway:
        date, kind = f"{_now():%Y-%m-%d}", row["preset"] or row["skill"] or ("split" if _mode(row) == "split" else "-")
        section = context.split_handoff(_delivered_text(row, calls) or "")[1]
        if section is None:
            build = _build_call(row, calls)
            section = context.split_handoff((build["text"] if build is not None else None) or "")[1]
        if section is None:
            return context.heading(row["n"], date, kind, row["agent"] or "-")
        return context.entry_from_section(row["n"], date, kind, row["agent"] or "-", section)
    found = context.entry_for(row, calls, date=f"{_now():%Y-%m-%d}", delivered_text=_delivered_text(row, calls))
    if found is None:
        return context.heading(row["n"], f"{_now():%Y-%m-%d}", row["preset"] or row["skill"] or
                               ("split" if _mode(row) == "split" else "-"), row["agent"] or "-")
    return found[0]


def _discard(conn, row, out, words="Discarded"):
    try:
        with _project_lock(row["project"], task_id=row["task_id"], conn=conn):
            landing.discard(conn, row["task_id"], journal_dir=_journal_dir(), date=f"{_now():%Y-%m-%d}", out=out)
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    if _mode(row) == auto.MODE:
        awake.drop(row["task_id"])  # row 10: a discarded run holds nothing
    out(f"{words} #{row['n']}'s change: the copy is removed and the folder is as it was. HANDOFF.md: line for "
        f"#{row['n']} written (discarded).")
    return 0


def cmd_land(words, *, conn, config, verb, out=print, anyway=False, hindsight=None, before_step=None, usage=False,
             text=None):
    """`sr land|undo|discard <task>` (rules 2.40, Project files; build brief 28, decisions 11 to 13). Land: the waiting
    change as one commit on the task's branch, the change's paths and HANDOFF.md only. Undo: one more commit putting
    them back. Discard: the copy dropped, the folder left as it is. Exit 0, 2 refused (nothing written; `land_refused`,
    `wrong_state`), 1 when a commit landed but its files could not all be written (`project_partial`, finished next time)."""
    row = _task_target(conn, words, out, verb)
    if row is None:
        return 2
    if log.is_piece(row):  # brief 29 (decision 13): a piece never waits to land; only its split lands, once
        parent = log.get_task(conn, row["parent"])
        kind = "run" if _mode(parent) == auto.MODE else "split"  # brief 34 (decision 2): a run's step, the same
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is a {'step' if kind == 'run' else 'piece'} of {kind} #{parent['n']}: only the {kind} "
            f"lands, undoes or discards its change (sr {verb} {parent['n']}). Nothing was changed.")
        return 2
    if (before_step is not None or usage) and (verb != "land" or _mode(row) != auto.MODE or anyway):
        receipt.mark(out, code="usage")
        out(f"Refused: --before-step and --usage go with sr land on a run. Nothing was changed.")
        return 2
    if usage != (text is not None):
        receipt.mark(out, code="usage")
        out("Refused: sr land <run> --usage -- '<your /usage reading>'. Nothing was changed.")
        return 2
    if usage:  # MCP brief 3, row 9: the owner's /usage reading, stored before the land
        try:
            words_now = night_mod.usage_words(text, secrets=_secrets(config))
        except night_mod.NightError as e:
            receipt.mark(out, code="usage")
            out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
            return 2
        record = log.auto_of(row) or {}
        if night_mod.of(record) is None:
            receipt.mark(out, code="no_night")
            out(f"Refused: #{row['n']} has no night record, so no /usage reading to keep. Nothing was changed.")
            return 2
        record["night"]["usage_after"] = words_now
        with _hold_interrupts():
            log.set_auto(conn, row["task_id"], record)
        row = log.get_task(conn, row["task_id"])
    so_far = False
    if _mode(row) == auto.MODE and verb == "land" and before_step is not None:  # row 9: up to before step k
        so_far = True
        refused = _auto_land_before_step(conn, row, before_step, out)
        if refused is not None:
            return refused
        row = log.get_task(conn, row["task_id"])
    elif _mode(row) == auto.MODE and verb == "land":  # brief 34 (decision 8): a stopped run lands as it stands ("so far")
        so_far = auto.run_state(row, log.auto_of(row) or {}) == "stopped"
        refused = _auto_land_so_far(conn, row, out)
        if refused is not None:
            return refused
        row = log.get_task(conn, row["task_id"])
    if verb == "discard" and plan_mod.waiting_answers(row):  # brief 33.4 (decision 5): the wait's one way out is Cancel
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{row['n']} is a plan waiting for your answers: answer it, or sr cancel {row['n']} ends it and removes "
            "its copy. Nothing was changed.")
        return 2
    if verb == "discard":
        going = jsonview.state_of(conn, row).waiting_on if _mode(row) == "split" else None
        if going in ("split_plan", "piece"):  # brief 29, C4: its pieces build in that copy; Reject or cancel drops it
            receipt.mark(out, code="wrong_state")
            out(f"Refused: #{row['n']} is a split still {'at its plan' if going == 'split_plan' else 'on its pieces'}: "
                f"its pieces build in that copy. "
                f"{'Reject the plan (sr split --go ' + str(row['n']) + ' --answer n) or ' if going == 'split_plan' else ''}"
                f"sr cancel {row['n']} drops it. Nothing was changed.")
            return 2
        return _discard(conn, row, out)
    secrets = _secrets(config)
    if _mode(row) == "plan":  # brief 33.1 (decision 9): a link at docs or docs/PLAN.md; a plan's undo after a tick
        refused = _plan_land_refusal(conn, row, verb)
        if refused:
            receipt.mark(out, code="land_refused")
            out(f"Refused: {refused}. Nothing was changed.")
            return 2
    note = None
    try:
        with _project_lock(row["project"], task_id=row["task_id"], conn=conn), _hold_interrupts():  # the commit, the
            # branch and the files go together, one writer in the project at a time
            extra, note = _step_plan_md(conn, row, verb)  # brief 33.1 (decision 14): a step's docs/PLAN.md, ticked or not
            section = _plan_section(conn, row, verb)  # brief 33.4 (decisions 6 and 6b): the notes' one section
            if verb == "land":
                done = landing.land(conn, row["task_id"], _land_entry(conn, row, anyway=anyway), secrets=secrets,
                                    journal_dir=_journal_dir(), date=f"{_now():%Y-%m-%d}", anyway=anyway, extra=extra,
                                    tests_words=_auto_tests_words(conn, row),  # brief 33.2 (decision 16): a run's sum
                                    subject=(auto.land_message(log.auto_of(row) or {}) if _mode(row) == auto.MODE
                                             else None),  # brief 33.2 fix 3: the steps that landed, of the plan's
                                    handoff_edit=section)
            else:
                done = landing.undo(conn, row["task_id"], journal_dir=_journal_dir(), date=f"{_now():%Y-%m-%d}",
                                    managed=(plan_mod.FILE,) if plan_mod.step_of(row) else (), extra=extra,
                                    handoff_edit=section)
            _plan_md_written(conn, row, verb, done, note, extra)
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        _so_far_back(conn, row, so_far, out)
        return 2
    except landing.Partial as e:
        receipt.mark(out, code=e.code)
        out(f"Stopped: {safety.one_line(e)}.")
        _so_far_back(conn, row, so_far, out)
        return 1
    except gitops.GitError as e:
        receipt.mark(out, code="land_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        _so_far_back(conn, row, so_far, out)
        return 2
    receipt.attach(out, commit=done.commit, branch=done.branch, paths=done.paths)
    files = ", ".join(safety.one_line(p) for p in done.paths[:6]) + (f" and {len(done.paths) - 6} more" if len(done.paths) > 6 else "")
    if verb == "land":
        words = " (its check didn't pass)" if anyway else ""  # brief 29.1 (decision 21)
        out(f"Landed #{row['n']} as {done.short} on {safety.one_line(done.branch)}{words}: {files} and HANDOFF.md, one "
            f"commit. sr undo {row['n']} takes it back out.")
    else:
        out(f"Undid #{row['n']}'s land as {done.short} on {safety.one_line(done.branch)}: {files} put back, and "
            "HANDOFF.md, one commit.")
    if note is not None and note.get("why"):  # brief 33.1 (decision 14): docs/PLAN.md left out, or written over
        out(note["why"] + ".")
    if verb == "land" and plan_mod.is_plan(row):  # Cleanup 2, row 18 (item 3): a land never fails over notes; it says so
        past = _notes_past_limit(row)
        if past:
            out(past)
    if _mode(row) == auto.MODE and verb == "land":  # brief 34 (decision 2): each step's memory, once the run landed
        _auto_memory_store(conn, row["task_id"], out, hindsight=hindsight, secrets=secrets)
        awake.drop(row["task_id"])  # row 10: a landed run holds nothing
    return 0


def _notes_past_limit(row):
    """The line a plan's land adds when its "Current plan's decisions" took the project's notes past `project_notes_max`, else None."""
    try:
        chars = len(projnotes.parts_of(projects.read_handoff(projects.folder_of(log.project_of(row)))).notes)
        limit = projnotes.max_chars()
    except (projects.ProjectError, OSError, ValueError):
        return None
    if chars <= limit:
        return None
    return f"Landed, but the notes are past their limit ({chars:,} of {limit:,} characters): trim them in Notes before the next save."


def _plan_section(conn, row, verb):
    """Brief 33.4 (decisions 6 and 6b): what a new plan's land or undo does to the notes' "Current plan's decisions", as a
    function of HANDOFF.md's text, or None to leave it. A land replaces it with the plan's answers, or clears it with none,
    and first stores the section as it stands on the plan's record; an undo puts that copy back. A revision never touches
    it. Runs under the project's lock, so the copy is what the commit replaces."""
    if _mode(row) != "plan":
        return None
    record = plan_mod.record_of(row) or {}
    if plan_mod.inherited_of(record) is not None:
        return None
    if verb == "undo":
        if "section_before" not in record:  # a plan landed before this brief
            return None
        before = record["section_before"]
        return lambda text: plansection.replaced(text, before)
    folder = projects.folder_of(log.project_of(row))
    if folder is None or verb != "land":
        return None
    new = plansection.render(record.get("answers"))
    log.set_plan(conn, row["task_id"], {**record, "section_before": plansection.read(projects.read_handoff(folder)),
                                        "section_written": plansection.digest(new)})
    return lambda text: plansection.replaced(text, new)


def _plan_land_refusal(conn, row, verb):
    """Brief 33.1 (decision 9): why a plan's land or undo can't run, or None: a link at docs or docs/PLAN.md in the folder
    refuses the land (the router never writes through a link); the plan's undo is refused once a step has ticked."""
    folder = projects.folder_of(log.project_of(row))
    if verb == "land" and folder is not None:
        why = plan_mod.link_in(folder)
        if why:
            return f"{why}: the router never writes through a link"
    if verb == "undo":
        why = plan_mod.no_longer_current(conn, row)  # brief 33.2 (decision 9): a revised plan's undo is refused
        if why and plan_mod.landed(row):
            return f"{why}; undo the revision first"
        held = log.open_task_for(conn, log.project_of(row))  # brief 34 (decision 1): a run on the plan holds it
        if held is not None and _mode(held) == auto.MODE:
            return (f"run #{held['n']} is on {log.project_of(row)} (Auto, {auto.run_state(held, log.auto_of(held) or {})}): "
                    f"land or discard the run first")
        d = plan_mod.inherited_of(plan_mod.record_of(row)) or 0  # brief 33.2 (decision 9): the inherited ticks are the old plan's
        found = {k: r for k, r in plan_mod.ticks(conn, row).items() if k > d}
        if found:
            k = min(found)
            return (f"step {k} of plan #{row['n']} is done (#{found[k]['n']}): a landed plan changes only by its ticks, so "
                    f"undo that step's land first (sr undo {found[k]['n']})")
    return None


def _step_plan_md(conn, row, verb):
    """Brief 33.1 (decision 14): ({docs/PLAN.md: bytes}, note) for a step task's land (its step ticked) or undo (open
    again), or ({}, note) when the router leaves it out (uncommitted edits, a link, a plan no longer current), or ({}, None)
    for any other task."""
    step = plan_mod.step_of(row)
    if _mode(row) == auto.MODE and verb in ("land", "undo"):  # brief 34 (decision 8): the run's passed steps, as one
        return _auto_plan_md(conn, row, verb)
    if not step or verb not in ("land", "undo"):
        return {}, None
    plan_row = log.get_task(conn, step["plan"])
    folder = projects.folder_of(log.project_of(row))
    if plan_row is None or folder is None:
        return {}, None
    why = plan_mod.no_longer_current(conn, plan_row)
    if why:
        return {}, plan_mod.note_of("dirty", f"{why}, so docs/PLAN.md was left as it is", kind=verb)
    case, words = plan_mod.folder_case(folder, plan_mod.record_of(plan_row))
    note = plan_mod.note_of(case, words, kind=verb)
    if case in ("dirty", "link"):
        return {}, note
    if verb == "land":
        text = plan_mod.rendered(conn, plan_row, extra={step["step"]: row})
    else:
        text = plan_mod.rendered(conn, plan_row, without=row["task_id"])
    return {plan_mod.FILE: text.encode("utf-8")}, note


def _plan_md_written(conn, row, verb, done, note, extra):
    """Keep what the router wrote: on a plan's land, its docs/PLAN.md; on a step's land or undo, the step's note and, when
    docs/PLAN.md went in, the write on the plan's record (what the router last wrote, decision 14)."""
    if _mode(row) == "plan" and verb == "land":
        found = gitops.blob_at(done.folder, done.commit, plan_mod.FILE)
        if found is not None:
            plan_mod.add_write(conn, log.get_task(conn, row["task_id"]), blob=found[1], commit=done.commit,
                               task_id=row["task_id"], kind="land")
        return
    step = plan_mod.step_of(row)
    if not step or note is None:
        return
    log.update_project_files(conn, row["task_id"], plan_md=note)
    if extra:
        found = gitops.blob_at(done.folder, done.commit, plan_mod.FILE)
        if found is not None:
            plan_mod.add_write(conn, log.get_task(conn, step["plan"]), blob=found[1], commit=done.commit,
                               task_id=row["task_id"], kind=verb)


def _copy_project_gone(row):
    """Brief 29.1 (decision 6): why a cancel must not touch this task's copy, or None: it holds a copy (or waits to land)
    and its project isn't in this registry (a worktree's scratch log holds main's rows, whose copies are real)."""
    if not (filecalls.active(row) or filecalls.waiting(row)) or not log.project_of(row):
        return None
    if projects.folder_of(log.project_of(row)) is not None:
        return None
    return f"project {log.project_of(row)} is no longer registered, so #{row['n']}'s copy is left as it is"


def _signal_run(conn, row, run, kill, sleep, clock):
    """SIGINT to a run whose pid and start time were just seen to match, re-checked right before the signal; then wait up
    to CANCEL_WAIT_SECONDS for it to end (its process gone, or its row let go). True when it stopped, False when not yet,
    None when it was not signalled after all (it ended, or its pid changed hands, in between)."""
    if runs.alive(*run) is not True:
        return None
    (kill or os.kill)(run[0], signal.SIGINT)
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    deadline = clock() + CANCEL_WAIT_SECONDS
    while True:
        now = log.get_task(conn, row["task_id"])
        if runs.alive(*run) is False or now is None or runs.holder(now) != run:
            return True
        if clock() >= deadline:
            return False
        sleep(CANCEL_POLL_SECONDS)


def _stopped_words(stopped):
    if stopped is True:
        return "it stopped"
    if stopped is False:
        return f"it hasn't stopped after {CANCEL_WAIT_SECONDS} s (it stops at its next step)"
    return "it had already ended"


def _cancel_split(conn, row, out, kill=None, sleep=None, clock=None):
    """`sr cancel` on a split waiting with the owner (its plan, or its pieces): the split only. Its piece rows are
    untouched (an open piece goes on, and `sr check` still finishes it); its plan is kept; it never integrates. Brief 29
    (decision 15): on a project split its open pieces are cancelled too (a running one gets Ctrl+C as `sr cancel` gives
    it) and the copy is removed, since no piece can run without it."""
    try:
        log.cancel_waiting_split(conn, row["task_id"])
    except log.StateError:
        receipt.mark(out, code="wrong_state")
        now = log.get_task(conn, row["task_id"])
        out(_summary(now))
        out(f"It is {_status_word(now)}; nothing to cancel.")
        return 1
    pieces = log.pieces_of(conn, row["task_id"])
    out(f"Cancelled {_summary(row)}")
    if log.project_of(row):
        stopped = []
        for piece in pieces:
            if piece["status"] not in ("queued", "sent"):
                continue
            run = runs.holder(piece)
            live = runs.alive(*run) if run is not None and run != runs.me() else False
            try:
                log.set_cancelled(conn, piece["task_id"])
            except log.StateError:
                continue
            if live is True:
                _signal_run(conn, piece, run, kill, sleep, clock)
            stopped.append(f"#{piece['n']}")
        out("Cancelled with it: " + (", ".join(stopped) if stopped else "no open piece") + f". The plan is kept: sr show "
            f"{row['n']}.")
        _drop_split_copy(conn, row["task_id"], out)
        return 0
    tail = (" (" + ", ".join(f"#{p['n']} {p['status']}" for p in pieces) + ")") if pieces else ""
    out(f"Cancelled the split only; its pieces are untouched{tail}. The plan is kept: sr show {row['n']}.")
    return 0


def cmd_migrate(*, db_path, backups_dir, now=None, out=print):
    """One time: move a version 1 log into backups/ and start an empty version 2 log."""
    try:
        done = log.migrate(db_path, backups_dir, now=now)
    except log.MigrateRefused as e:
        out(f"Refused: {e} Nothing was changed.")
        return 2
    except log.MigrateFailed as e:
        out(f"Stopped: {e}")
        return 1
    backup = done["backup"]
    shown = backup.relative_to(db_path.parent) if backup.is_relative_to(db_path.parent) else backup
    if done["job"] == "move":
        out(f"Old log: {db_path.name}, version 1, {done['rows']} rows, integrity ok, no open tasks.")
        out(f"Moved to {shown} (owner-only).")
        out(f"SHA-256 before and after the move: {done['sha256']}. Rows after the move: {done['rows']}.")
        out(f"New log: {db_path.name}, version {log.VERSION}, 0 rows. Task numbers start again at #1.")
        return 0
    out(f"Log: {db_path.name}, version {done['from']}, {done['rows']} rows (highest #{done['highest']}), integrity ok, no open tasks.")
    # Build brief 22 (decision 6): the copy is made with SQLite's backup API, so it is checked by its content, not its bytes
    checked = done["backup_check"]
    out(f"Backup copy: {shown} (owner-only), made with SQLite's backup API: integrity {checked['integrity']}, version "
        f"{checked['version']}, {checked['rows']} rows, {checked['calls']} calls, content the same as the log's. "
        f"SHA-256 of the log before: {done['sha256']}.")
    out(f"Upgraded in place: {done['added']}, now version {log.VERSION}.")
    out(f"Journal mode: {done['journal_mode']} (a JSON read and a running task can use the log at once).")
    out(f"Checked after: {done['rows']} rows, {done['calls']} calls, highest #{done['highest']}, every version {done['from']} "
        f"column unchanged (content hash {done['content_hash'][:16]}…).")
    return 0


PROJECT_USAGE = ("sr project add|list|remove|new|tests|test|run-command|run|stop|secrets|files|git|notes|pin|save (add <name> "
                 "<path>; remove <name>; new <name> [--dry-run] [-- '<notes>']; tests <name> [-- '<command>' | --clear]; "
                 "test <name> [--status]; run-command <name> [-- '<command>' | --clear]; run <name> [--status]; stop <name>; "
                 "secrets <name> [--set <NAME> (the value on stdin) | --remove <NAME>]; "
                 "files <name> --file <path>...; git <name> [--dry-run]; notes <name> [--save [--expect <hash>] -- "
                 "'<notes>']; pin <name> --task <id> -- '<text>'; save <name> --task <id> --path <path>)")
PROJECT_FLAGS = ("--json", "--dry-run", "--clear", "--save")


# Brief 30: what the one argument after `--` is on each command that takes one, and how to type it
_TEXT_SHAPES = {"tests": ("the test command", "sr project tests <name> -- '<command>'"),
                "run-command": ("the run command", "sr project run-command <name> -- '<command>'"),  # brief 31
                "notes": ("the notes", "sr project notes <name> --save -- '<notes>'"),
                "pin": ("the text", "sr project pin <name> --task <id> -- '<text>'")}


def _secrets_shape(words):
    """Brief 31 (decision 8): `sr project secrets` takes the name and `--json`, `--set <NAME>` or `--remove <NAME>`, and
    nothing else: a value is never an argument, so anything more is refused here, before argparse could echo it."""
    if next((w for w in words if not w.startswith("-")), None) != "secrets":
        return None
    usage = ("secrets takes a value on stdin, never as an argument: sr project secrets <name> [--set <NAME> | --remove "
             "<NAME>] [--json], then type or pipe the value")
    rest, names, i = [w for w in words if w != "--json"], [], 0
    rest = rest[1:] if rest[:1] == ["secrets"] else rest
    while i < len(rest):
        if rest[i] in ("--set", "--remove"):
            if i + 1 >= len(rest) or rest[i + 1].startswith("-"):
                return usage
            i += 2
            continue
        if rest[i].startswith("-"):
            return usage
        names.append(rest[i])
        i += 1
    return None if len(names) == 1 and sum(w in ("--set", "--remove") for w in rest) <= 1 else usage


def _take_project_notes(argv):
    """Brief 26 (decisions 1 and 9): for `sr project`, (argv for argparse, the notes or None, a usage problem or None).
    The one argument after the first bare `--` is the notes, taken off before argparse, so `-h` or `--skill coding` in
    them is text; `--json` and `--dry-run` before it move to just after `project`, so `new --json <name>` parses (the
    words are one positional). Brief 30: `sr notes save -- <the notes>` takes its text the same way (no flag moves), and
    `sr project notes … --save` and `sr project pin` theirs. Any other command comes back unchanged."""
    argv = list(argv)
    if argv[:1] in (["auto"], ["land"]) and "--" in argv:  # MCP brief 3, rows 4 and 9: one argument (--usage, a fix)
        head, tail = argv[:argv.index("--")], argv[argv.index("--") + 1:]
        if len(tail) != 1:
            return head, None, ("nothing follows --: the words go after it, in quotes" if not tail else
                                "the words after -- are one argument: put them in quotes")
        return head, tail[0], None
    if argv[:1] == ["ideas"]:  # brief 33 (decision 15): an idea's text is the one argument after `--`
        if "--" not in argv:
            return argv, None, None
        head, tail = argv[:argv.index("--")], argv[argv.index("--") + 1:]
        if len(tail) != 1:
            return head, None, ("nothing follows --: the idea goes after it, in quotes (sr ideas <project> --add -- "
                                "'<text>')" if not tail else "the idea after -- is one argument: put it in quotes "
                                "(sr ideas <project> --add -- '<text>')")
        return head, tail[0], None
    if argv[:1] == ["notes"]:  # brief 30 (decision 8): the whole file is the one argument after `--`
        if "--" not in argv:
            return argv, None, None
        head, tail = argv[:argv.index("--")], argv[argv.index("--") + 1:]
        if len(tail) != 1:
            return head, None, ("nothing follows --: the router notes go after it, in quotes (sr notes save -- "
                                "'<the notes>')" if not tail else "the router notes after -- are one argument: put "
                                "them in quotes (sr notes save -- '<the notes>')")
        return head, tail[0], None
    if not argv or argv[0] != "project":
        return argv, None, None
    problem = _secrets_shape(argv[1:])
    if problem:
        return argv[:1], None, problem
    head, tail = (argv[:argv.index("--")], argv[argv.index("--") + 1:]) if "--" in argv else (argv, None)
    head = [head[0], *(t for t in head[1:] if t in PROJECT_FLAGS), *(t for t in head[1:] if t not in PROJECT_FLAGS)]
    if tail is None:
        return head, None, None
    verb = next((w for w in head[1:] if not w.startswith("-")), None)
    what, shape = _TEXT_SHAPES.get(verb, ("the notes", "sr project new <name> -- '<notes>'"))
    if not tail:
        return head, None, f"nothing follows --: {what} goes after it, in quotes ({shape})"
    if len(tail) > 1:
        return head, None, f"{what} after -- is one argument: put it in quotes ({shape})"
    return head, tail[0], None


def _handoff_words(created, marked):
    return ("HANDOFF.md created with an empty block" if created
            else "HANDOFF.md given the router's block at its end" if marked else "HANDOFF.md kept as it is")


def _dry_run_words(plan):
    """The dry run's prose (brief 26, decision 6): what `new` would do, or why it would refuse."""
    if plan.would == "refused":
        return f"Would refuse: {safety.one_line(plan.why)}. Nothing was changed."
    folder = safety.one_line(projects.tilde(plan.folder))
    if plan.would == "register":
        state = plan.handoff
        what = ("HANDOFF.md created with an empty block" if not state["exists"]
                else f"HANDOFF.md ({state['lines']} lines) kept as it is" if state["has_block"]
                else f"HANDOFF.md ({state['lines']} lines) given the router's block at its end")
        return f"Would register {folder} as it is: {what}. Nothing was changed."
    root = "" if plan.root.exists() else f"; the projects root {safety.one_line(projects.tilde(plan.root))} is made too"
    git = ("; git is set up (a first commit of .gitignore and HANDOFF.md)" if gitops.installed()
           else "; git isn't installed, so it is made without git (file work needs git)")  # brief 28 (decision 16)
    return f"Would create {folder} and its HANDOFF.md, and register {plan.name}{root}{git}. Nothing was changed."


def _project_new(name, notes, *, dry_run, secrets, out):
    """`sr project new <name> [--dry-run] [-- <notes>]` (brief 26). The dry run answers with its document and exit 0,
    a refusal included; `new` answers 0 with `project` on the envelope, 2 refused (bad_name or project_refused, nothing
    changed) or 1 when a write failed after the folder was made (project_partial, what exists named)."""
    if dry_run:
        plan = projects.plan_new(name, secrets=secrets)
        words = _dry_run_words(plan)
        receipt.deliver(out, {"api_version": jsonview.API_VERSION, "would": plan.would, "name": plan.name,
                              "folder": projects.tilde(plan.folder) if plan.folder is not None else None,
                              "handoff": plan.handoff, "reason_code": plan.code, "message": words,
                              "git": plan.would == "create" and gitops.installed()})  # brief 28 (decision 16)
        out(words)
        return 0
    try:
        made = projects.new(name, notes or None, secrets=secrets)
    except projects.Partial as e:
        receipt.mark(out, code=e.code)
        out(f"Stopped: {safety.one_line(e)}.")
        return 1
    except projects.ProjectError as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    folder = projects.tilde(made.folder)
    done = None
    if made.did == "created":
        what = "HANDOFF.md made: your notes, then the router's block" if notes else "HANDOFF.md made with an empty block"
        out(f"Created {name} at {safety.one_line(folder)}. {what} ({made.lines} lines).")
        try:  # brief 28 (decision 16): git, so file work can start at once
            done = projgit.set_up_new(made.folder, journal_dir=_journal_dir())
        except (projgit.Refused, gitops.GitError, OSError) as e:
            done = None
            out(f"git could not be set up ({safety.one_line(e)}); the project is made, and Turn on undo can add it.")
        else:
            out(f"git set up: one first commit {done.short} on {safety.one_line(done.branch)} holding .gitignore and "
                "HANDOFF.md." if done else "git isn't installed, so the project is made without it; file work needs git "
                "(Setup, Git).")
    else:
        out(f"Added {name} at {safety.one_line(folder)}. {_handoff_words(made.created, made.marked)} ({made.lines} lines).")
    receipt.attach(out, project={"name": name, "folder": folder, "handoff_lines": made.lines, "did": made.did})
    if made.did == "created":  # brief 28 (decision 16): the first commit, or null without git
        receipt.attach(out, git={"commit": done.commit, "branch": done.branch} if done else None)
    text = projects.read_handoff(made.folder)
    warning = projects.size_warning(made.lines, projects.block_start(text))
    if warning:
        out(warning)
    return 0


def _project_tests(name, text, *, clear, out):
    """`sr project tests <name> [-- '<command>'] [--clear]` (brief 28, decision 17): the words stored, cleared or shown.
    Exit 0, or 2 refused with the reason and nothing written."""
    try:
        folder = projects.folder_of(name)
    except projects.ProjectError as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    if folder is None:
        receipt.mark(out, code="project_unknown")
        out(f"Refused: no project {safety.one_line(name)}. Nothing was changed.")
        return 2
    if clear and text is not None:
        receipt.mark(out, code="usage")
        out("Refused: --clear or a command after --, not both. Nothing was changed.")
        return 2
    try:
        if clear:
            had = projects.clear_tests(name)
            receipt.attach(out, project={"name": name, "tests": None})
            out(f"Cleared the test command of {name}." if had else f"{name} had no test command. Nothing was changed.")
            return 0
        if text is not None:
            words = testrun.split_words(text)
            problem = testrun.check_words(words, folder)
            if problem:
                raise testrun.TestsError(problem)
            projects.set_tests(name, words)
        words = projects.tests_of(name)
    except (testrun.TestsError, projects.ProjectError) as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    receipt.attach(out, project={"name": name, "tests": words})
    if words:
        out(f"Tests for {name}: {safety.one_line(shlex.join(words))}")
    else:
        out(f"No test command for {name}. sr project tests {name} -- '<command>' sets one.")
    return 0


def _project_test(name, *, status, secrets, out):
    """Brief 31 (decisions 1 and 2): `sr project test <name>` runs the project's tests once on a throwaway copy of its
    head, in the sandbox, and keeps the result; `--status` says whether a Test is running and shows its output so far
    (else the last one's). Exit 0 for a run that happened, whatever its outcome; 2 refused with nothing made."""
    run_folder = runs.FOLDER or (DB_PATH.parent / runs.FOLDER_NAME)
    if status:
        try:
            known = projects.folder_of(name)
        except projects.ProjectError as e:
            receipt.mark(out, code="project_refused")
            out(f"Refused: {safety.one_line(e)}. Nothing was made.")
            return 2
        if known is None:
            receipt.mark(out, code="project_unknown")
            out(f"Refused: no project {safety.one_line(name)}. Nothing was made.")
            return 2
        found = projtest.status(name, run_folder=run_folder, secrets=[*secrets, *projtest.project_secrets(known)])
        receipt.attach(out, project={"name": name, "test_status": found})
        if found["running"]:
            out(f"A Test is running on {name} since {found['started']} (head {gitops.short(found['head'])}).")
        elif found["last"]:
            last = found["last"]
            out(f"{projtest.line(last)} on {name} at {last['when']} (head {gitops.short(last['head'])}).")
        else:
            out(f"No Test has run on {name} yet. sr project test {name} runs one.")
        if found["output"]:
            out(safety.for_terminal(found["output"].rstrip("\n"), secrets))
        return 0
    try:
        folder = projects.folder_of(name)
    except projects.ProjectError:
        folder = None
    try:
        record = projtest.run(name, run_folder=run_folder,
                              secrets=[*secrets, *(projtest.project_secrets(folder) if folder else [])])
    except projtest.Unknown:
        receipt.mark(out, code="project_unknown")
        out(f"Refused: no project {safety.one_line(name)}. Nothing was made.")
        return 2
    except projtest.Refused as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was made.")
        return 2
    receipt.attach(out, project={"name": name, "test": record})
    output = projtest.output_of(projtest.last(name, run_folder=run_folder), run_folder=run_folder, name=name)
    if output.strip():
        out(safety.for_terminal(output.rstrip("\n"), secrets))
    out(f"{projtest.line(record)} on {name} (head {gitops.short(record['head'])}, {record['seconds']} s)"
        + (f": {safety.one_line(record['summary'])}" if record.get("summary") else "."))
    return 0


def _run_folder():
    return runs.FOLDER or (DB_PATH.parent / runs.FOLDER_NAME)


def _project_known(name, out, what="Nothing was changed."):
    """The project's folder, or None after saying why (exit 2 for the caller)."""
    try:
        folder = projects.folder_of(name)
    except projects.ProjectError as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. {what}")
        return None
    if folder is None:
        receipt.mark(out, code="project_unknown")
        out(f"Refused: no project {safety.one_line(name)}. {what}")
        return None
    return folder


def _project_run_command(name, text, *, clear, out):
    """Brief 31 (decision 3): `sr project run-command <name> [-- '<command>'] [--clear]`: the words kept in the router's
    own `config/project_runs.json`, cleared or shown. Exit 0, or 2 refused with nothing written."""
    if _project_known(name, out) is None:
        return 2
    if clear and text is not None:
        receipt.mark(out, code="usage")
        out("Refused: --clear or a command after --, not both. Nothing was changed.")
        return 2
    try:
        if clear:
            had = projrun.clear_run_command(name)
            receipt.attach(out, project={"name": name, "run_command": None})
            out(f"Cleared the run command of {name}." if had else f"{name} had no run command. Nothing was changed.")
            return 0
        if text is not None:
            projrun.set_run_command(name, projrun.split_words(text))
        words = projrun.run_command_of(name)
    except projrun.Refused as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    receipt.attach(out, project={"name": name, "run_command": words})
    out(f"Run command for {name}: {safety.one_line(shlex.join(words))}" if words
        else f"No run command for {name}. sr project run-command {name} -- '<command>' sets one.")
    return 0


def _project_run(name, *, status, secrets, out):
    """Brief 31 (decisions 4 to 7): `sr project run <name>` starts the run command in the project's folder under the
    supervisor and answers once it runs (exit 0); `--status` says whether a run is going and shows its output's redacted
    tail. Exit 2 refused, nothing started. Only the owner's command starts a run (decision 5)."""
    run_folder = _run_folder()
    if status:
        known = _project_known(name, out, "Nothing was started.")
        if known is None:
            return 2
        found = projrun.status(name, run_folder=run_folder, secrets=[*secrets, *projtest.project_secrets(known)])
        receipt.attach(out, project={"name": name, "run_status": {k: v for k, v in found.items() if k != "log"}})
        if found["running"]:
            out(f"Running on {name} since {found['started']}: {safety.one_line(shlex.join(found['command'] or []))}")
        elif found["state"]:
            how = "stopped" if found["state"] == "stopped" else f"exited {found['exit']}" if found["exit"] is not None else "ended"
            out(f"The last run on {name} {how} at {found['ended'] or 'an unknown time'}.")
        else:
            out(f"No run on {name} yet." + (" sr project run " + name + " starts one." if found["command"] else ""))
        if found["output"]:
            out(safety.for_terminal(found["output"].rstrip("\n"), secrets))
        return 0
    try:
        record = projrun.start(name, run_folder=run_folder)
    except projrun.Unknown:
        receipt.mark(out, code="project_unknown")
        out(f"Refused: no project {safety.one_line(name)}. Nothing was started.")
        return 2
    except projrun.Refused as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was started.")
        return 2
    shown = {k: record.get(k) for k in ("state", "command", "started", "ended", "exit", "pid")}
    receipt.attach(out, project={"name": name, "run": shown})
    words = safety.one_line(shlex.join(record.get("command") or []))
    if record.get("state") == "running":
        out(f"Running on {name} since {record.get('started')}: {words}. It goes on if you close this window; "
            f"sr project stop {name} ends it.")
    else:
        out(f"The run on {name} ended at once ({record.get('error') or 'exit ' + str(record.get('exit'))}): {words}. "
            f"sr project run {name} --status shows its output.")
    return 0


def _project_stop(name, *, out):
    """Brief 31 (decision 6): `sr project stop <name>` ends the run's group (SIGTERM, then SIGKILL after 10 s) and records
    `stopped`. Exit 0, or 2 refused (no run going, or one `ps` can't tell apart), nothing signalled."""
    if _project_known(name, out, "Nothing was signalled.") is None:
        return 2
    try:
        record = projrun.stop(name, run_folder=_run_folder())
    except projrun.Refused as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was signalled.")
        return 2
    receipt.attach(out, project={"name": name, "run": {k: record.get(k) for k in ("state", "command", "started", "ended", "exit")}})
    out(f"Stopped the run on {name} at {record.get('ended')}.")
    return 0


def _read_secret(stdin, json_mode):
    """Decision 8: the value from stdin, never an argument: one line, a trailing newline dropped. On a terminal it is
    asked for without echo (getpass); under --json nothing is asked, so a terminal there is refused. (value, problem)."""
    if stdin.isatty():
        if json_mode:
            return None, "under --json the value comes on stdin (a pipe), never typed at a prompt"
        import getpass
        try:
            return getpass.getpass("The value (not shown): "), None
        except (EOFError, KeyboardInterrupt):
            return None, "no value was typed"
    text = stdin.read(projsecrets.VALUE_LIMIT + 3)
    if stdin.read(1):
        return None, f"the value is longer than {projsecrets.VALUE_LIMIT:,} characters"
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    return text, None


def _project_secrets(name, *, set_name, remove_name, json_mode, stdin, out):
    """Brief 31 (decisions 8 and 9): `sr project secrets <name>` lists the names in the project's .env, each set or empty,
    never a value; `--set <NAME>` writes the value read from stdin; `--remove <NAME>` takes a name out. Exit 0, or 2
    refused with nothing written. No value is ever printed, kept or put in the JSON."""
    try:
        if set_name is not None and remove_name is not None:
            raise projsecrets.Refused("--set or --remove, not both")
        if set_name is not None:
            value, problem = _read_secret(stdin, json_mode)
            if problem:
                raise projsecrets.Refused(problem)
            done = projsecrets.set_value(name, set_name, value)
            value = None  # nothing below holds it
            receipt.attach(out, project={"name": name, "secret": done})
            out(f"{'Added' if done['created'] else 'Changed'} {done['name']} in {name}'s .env "
                f"({done['characters']:,} characters, not shown).")
            return 0
        if remove_name is not None:
            done = projsecrets.remove(name, remove_name)
            receipt.attach(out, project={"name": name, "secret": done})
            out(f"Removed {done['name']} from {name}'s .env.")
            return 0
        folder = projsecrets.folder_of(name)
        found = projsecrets.names(folder)
    except projsecrets.Unknown:
        receipt.mark(out, code="project_unknown")
        out(f"Refused: no project {safety.one_line(name)}. Nothing was written.")
        return 2
    except projsecrets.Refused as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was written.")
        return 2
    receipt.attach(out, project={"name": name, "secrets": found})
    if found:
        out(f"{name}'s .env: " + ", ".join(f"{f['name']} ({'set' if f['set'] else 'empty'})" for f in found))
    else:
        out(f"{name} has no .env names yet. sr project secrets {name} --set <NAME> adds one, its value on stdin.")
    return 0


def _project_files(conn, name, files, *, secrets, out, drop_folder=None):
    """`sr project files <name> --file <path> …` (brief 28, decision 14): one commit holding the files and HANDOFF.md;
    the originals at the drop folder's top level move to its sent/. Exit 0, or 2 refused with nothing written."""
    try:
        with _project_lock(name, conn=conn, code="project_refused"):
            done = projgit.add_files(conn, name, list(files or ()), secrets=secrets, journal_dir=_journal_dir(),
                                     date=f"{_now():%Y-%m-%d}")
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        _refused_drop(name, files, drop_folder, out)
        return 2
    except landing.Partial as e:
        receipt.mark(out, code=e.code)
        out(f"Stopped: {safety.one_line(e)}.")
        return 1
    except gitops.GitError as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        _refused_drop(name, files, drop_folder, out)
        return 2
    names = ", ".join(safety.one_line(n) for n in done.paths)
    out(f"Added to {name}: {names}, and HANDOFF.md, one commit {done.short} on {safety.one_line(done.branch)}.")
    folder = drop_folder if drop_folder is not None else drop.folder()
    moving = [Path(f) for f in files if folder and drop.at_top_level(folder, f)]
    if moving:
        dest = drop.move_sent(folder, f"files-{name}-{_now():%Y%m%d-%H%M%S}", moving)
        out(f"Moved {len(moving)} file(s) from the drop folder to {safety.one_line(projects.tilde(dest))}/.")
    receipt.attach(out, project={"name": name, "commit": done.commit, "files": done.paths})
    return 0


def _refused_drop(name, files, drop_folder, out):
    """Brief 29.1 (decision 6): a refused Add's files at the drop folder's top level move into refused/ beside sent/, so a
    later `sr route` never offers them; a file anywhere else stays where it is."""
    folder = drop_folder if drop_folder is not None else drop.folder()
    moving = [Path(f) for f in files or () if folder and drop.at_top_level(folder, f)]
    if moving:
        dest = drop.move_refused(folder, f"files-{name}-{_now():%Y%m%d-%H%M%S}", moving)
        out(f"Moved {len(moving)} file(s) from the drop folder to {safety.one_line(projects.tilde(dest))}/; drop them "
            "again to try once more.")


def _project_git(name, *, dry_run, secrets, out):
    """`sr project git <name> [--dry-run]` (brief 28, decision 15): Turn on undo, or its dry run (a document, exit 0)."""
    if dry_run:
        plan = projgit.plan_git(name, secrets=secrets)
        doc = plan.as_dict()
        if plan.would == "refused":
            words = f"Would refuse: {safety.one_line(plan.why)}. Nothing was changed."
        else:
            adds = plan.gitignore["adds"]
            ignore = (f"{'adds' if plan.gitignore['exists'] else 'makes'} .gitignore with {', '.join(adds)}" if adds
                      else ".gitignore already has every line")
            words = (f"Would turn on undo for {name}: {ignore}; git init; one first commit of {len(plan.files)} files "
                     f"({plan.bytes:,} bytes). Nothing was changed.")
        receipt.deliver(out, {"api_version": jsonview.API_VERSION, **doc, "message": words})
        out(words)
        return 0
    try:
        with _project_lock(name, code="project_refused"):
            done = projgit.turn_on(name, secrets=secrets, journal_dir=_journal_dir())
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    except gitops.GitError as e:
        receipt.mark(out, code="project_refused")
        out(f"Stopped: {safety.one_line(e)}. Turn on undo again finishes it.")
        return 1
    out(f"Undo is on for {name}: git set up, one first commit {done.short} on {safety.one_line(done.branch)} holding "
        f"{len(done.paths)} files.")
    receipt.attach(out, project={"name": name, "commit": done.commit, "branch": done.branch, "files": len(done.paths)})
    return 0


def cmd_project(words, *, conn, as_json=False, out=print, notes=None, dry_run=False, secrets=(), clear=False, files=(),
                save=False, expect=None, task=None, path=None, status=False, set_name=None, remove_name=None,
                json_mode=False, stdin=None):
    """`sr project add|list|remove|new` (rules v2.25, Project context; build brief 18, decision 1; brief 26). Only the
    owner runs these. `add` registers a folder that exists, never one in never_register, and gives its HANDOFF.md the
    router's block; `list` prints each project with its path, line count and open task; `remove` drops the entry and
    touches no file; `new` (brief 26) makes `<projects_root>/<name>`, its HANDOFF.md (the `notes` above the block) and the
    entry, or registers the folder there, and `--dry-run` says which without writing. Exit 0, or 2 refused with the reason
    and nothing changed (1 for `new` stopped part way). `as_json` (brief 21): `list` gives the page its document
    (`sr project list --json`)."""
    words = list(words)
    verb = words[0] if words else None
    brief30 = (save, expect, task, path)  # brief 30: these flags go only with notes, pin and save
    if verb in ("notes", "pin", "save") and len(words) == 2 and not (dry_run or clear or files):
        return _project_notes_verbs(verb, words[1], conn=conn, as_json=as_json, text=notes, save=save, expect=expect,
                                    task=task, path=path, secrets=secrets, out=out)
    if verb == "spec" and len(words) == 2 and not (dry_run or clear or files or task or path):  # brief 33.2 (decision 4)
        return _project_spec_verb(words[1], conn=conn, as_json=as_json, text=notes, save=save, expect=expect,
                                  secrets=secrets, out=out)
    if verb == "test" and len(words) == 2 and not any(v not in (None, False) for v in brief30) and not (
            dry_run or notes is not None or clear or files):  # brief 31 (decisions 1 and 2)
        return _project_test(words[1], status=status, secrets=secrets, out=out)
    plain = not (any(v not in (None, False) for v in brief30) or dry_run or files)
    if verb == "secrets" and len(words) == 2 and plain and notes is None and not (clear or status):  # brief 31 (decision 8)
        return _project_secrets(words[1], set_name=set_name, remove_name=remove_name, json_mode=json_mode,
                                stdin=stdin or sys.stdin, out=out)
    if set_name is not None or remove_name is not None:
        receipt.mark(out, code="usage")
        out(f"Refused: {PROJECT_USAGE}; --set and --remove go with secrets. Nothing was changed.")
        return 2
    if verb == "run-command" and len(words) == 2 and plain and not status:  # brief 31 (decision 3)
        return _project_run_command(words[1], notes, clear=clear, out=out)
    if verb == "run" and len(words) == 2 and plain and notes is None and not clear:  # brief 31 (decisions 4 to 7)
        return _project_run(words[1], status=status, secrets=secrets, out=out)
    if verb == "stop" and len(words) == 2 and plain and notes is None and not (clear or status):  # brief 31 (decision 6)
        return _project_stop(words[1], out=out)
    if status:
        receipt.mark(out, code="usage")
        out(f"Refused: {PROJECT_USAGE}; --status goes with test and run. Nothing was changed.")
        return 2
    if any(v not in (None, False) for v in brief30):
        receipt.mark(out, code="usage")
        out(f"Refused: {PROJECT_USAGE}. Nothing was changed.")
        return 2
    if verb == "new" and len(words) == 2 and not (dry_run and notes is not None) and not clear:
        return _project_new(words[1], notes, dry_run=dry_run, secrets=secrets, out=out)
    if verb == "tests" and len(words) == 2 and not dry_run:  # brief 28 (decision 17)
        return _project_tests(words[1], notes, clear=clear, out=out)
    if verb == "files" and len(words) == 2 and not (dry_run or notes is not None or clear):  # brief 28 (decision 14)
        return _project_files(conn, words[1], files, secrets=secrets, out=out)
    if verb == "git" and len(words) == 2 and not (notes is not None or clear):  # brief 28 (decision 15)
        return _project_git(words[1], dry_run=dry_run, secrets=secrets, out=out)
    if dry_run or notes is not None or clear or files:
        receipt.mark(out, code="usage")
        out(f"Refused: {PROJECT_USAGE}; --dry-run takes the name alone. Nothing was changed.")
        return 2
    if verb == "add" and len(words) == 3:
        name, folder = words[1], words[2]
        try:
            done = projects.add(name, folder)
        except projects.ProjectError as e:
            receipt.mark(out, code="project_refused")
            out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
            return 2
        what = _handoff_words(done.created, done.marked)
        out(f"Registered {name} at {safety.one_line(projects.tilde(done.path))}. {what} ({done.lines} lines).")  # 33.2 (D7 iii)
        warning = projects.size_warning(done.lines, done.block_start)
        if warning:
            out(warning)
        return 0
    if verb == "list" and len(words) == 1:
        try:
            registry = projects.read_registry()
        except projects.ProjectError as e:
            receipt.mark(out, code="project_refused")
            out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
            return 2
        open_rows = {name: log.open_task_for(conn, name) for name in registry}
        if as_json:
            receipt.deliver(out, {"api_version": jsonview.API_VERSION,
                                  "projects": _projects_json(registry, open_rows, conn=conn, loaded=_presets_quietly())})
            return 0
        for line in projects.listing(registry, open_rows):
            out(line)
        return 0
    if verb == "remove" and len(words) == 2:
        try:
            projects.remove(words[1])
        except projects.ProjectError as e:
            receipt.mark(out, code="project_unknown")
            out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
            return 2
        had_tests = projects.clear_tests(words[1]) if projects.tests_of(words[1]) else False  # brief 28: the router's own
        out(f"Removed {words[1]} from the registry. Its HANDOFF.md is untouched."
            + (" Its test command is dropped too." if had_tests else ""))
        return 0
    receipt.mark(out, code="usage")
    out(f"Refused: {PROJECT_USAGE}. Nothing was changed.")
    return 2


def _project_spec_verb(name, *, conn, as_json, text, save, expect, secrets, out):
    """Brief 33.2 (decision 4): `sr project spec <name>` prints SPEC.md with its hash and the items as code labels them
    (`--json`: the document the page's Spec section reads); `--save [--expect <hash>] -- <text>` replaces the file whole
    under the project's lock, one commit `sr: spec edited` (`sr: spec added` for a first one) with git, else written with
    no commit. Exit 0, or 2 refused with nothing written (1 when a commit stopped part way)."""
    if (save and text is None) or (not save and (text is not None or expect)):
        receipt.mark(out, code="usage")
        out("Refused: sr project spec <name> [--save [--expect <hash>] -- '<text>']. Nothing was changed.")
        return 2
    lock, journal = DB_PATH.parent / runs.FOLDER_NAME, _journal_dir()
    try:
        if not save:
            found = projspec.view(name, secrets=secrets)
            if as_json:
                receipt.deliver(out, {"api_version": jsonview.API_VERSION, "spec": found})
                return 0
            if not found["exists"]:
                out(f"Spec of {name}: none (SPEC.md at the project's top level; the Spec section of its Notes, or "
                    "sr project spec --save, makes one).")
                return 0
            out(f"Spec of {name} (SPEC.md; {found['lines']} lines, {found['chars']:,} of {found['max']:,} characters; "
                f"hash {found['hash']}):")
            out(safety.for_terminal(found["text"], secrets))
            labels = [f"{e['label']} {e['text']}" for e in found["examples"]] + [f"{d['label']} {d['text']}" for d in found["done_when"]]
            out("As read: " + ("; ".join(safety.for_terminal(x, secrets) for x in labels) if labels
                              else "no `## Examples` or `## Done when` list (the spec rides as text)"))
            out(found["commit_words"])
            return 0
        done = projspec.save(conn, name, text, expect=expect, secrets=secrets, journal_dir=journal, lock_folder=lock)
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    except landing.Partial as e:
        receipt.mark(out, code=e.code)
        out(f"Stopped: {safety.one_line(e)}.")
        return 1
    except gitops.GitError as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    how = (f"one commit {done.short} ({done.message}) holding SPEC.md alone" if done.commit
           else "SPEC.md written, nothing committed (no git here, or no commit yet)")
    out(f"Saved SPEC.md of {name}: {how}.")
    if not spec_mod.parse(text).labeled:  # MCP brief 3, row 1 (A14): said, never refused
        out(spec_mod.NO_LABELS_LINE)
    receipt.attach(out, project={"name": name, "commit": done.commit, "spec": projspec.view(name, secrets=secrets)})
    return 0


def _project_notes_verbs(verb, name, *, conn, as_json, text, save, expect, task, path, secrets, out):
    """Brief 30 (decisions 12 to 14): `sr project notes <name>` prints the notes (`--json`: the document the page's editor
    reads); with `--save [--expect <hash>] -- <text>` replaces them; `sr project pin <name> --task <id> -- <text>` adds a
    piece of a result at their end; `sr project save <name> --task <id> --path <path>` writes a done task's result into
    the project. Exit 0, or 2 refused with nothing written (1 when a commit stopped part way)."""
    usage = {"notes": "sr project notes <name> [--save [--expect <hash>] -- '<notes>']",
             "pin": "sr project pin <name> --task <id> -- '<text>'",
             "save": "sr project save <name> --task <id> --path <path>"}[verb]
    wrong = ((verb == "notes" and (task or path or (save and text is None) or (not save and (text is not None or expect))))
             or (verb == "pin" and (save or expect or path or not task or text is None))
             or (verb == "save" and (save or expect or text is not None or not task or not path)))
    if wrong:
        receipt.mark(out, code="usage")
        out(f"Refused: {usage}. Nothing was changed.")
        return 2
    lock, journal, date = DB_PATH.parent / runs.FOLDER_NAME, _journal_dir(), f"{_now():%Y-%m-%d}"
    try:
        if verb == "notes" and not save:
            found = projnotes.view(name, secrets=secrets)
            if as_json:
                receipt.deliver(out, {"api_version": jsonview.API_VERSION, "notes": found})
                return 0
            out(f"Notes of {name} (the part of HANDOFF.md above the router's block; {found['lines']} lines, "
                f"{found['chars']:,} of {found['max']:,} characters; hash {found['hash']}):")
            out(safety.for_terminal(found["notes"], secrets) if found["notes"] else "(none)")
            out("A save commits HANDOFF.md alone." if found["tracked"] else
                "A save writes HANDOFF.md and commits nothing (no git, or HANDOFF.md isn't tracked).")
            return 0
        if verb == "notes":
            done = projnotes.save(conn, name, text, expect=expect, secrets=secrets, journal_dir=journal, lock_folder=lock)
            what = "Saved the notes of"
        elif verb == "pin":
            row = _find(conn, [task])[0]
            if row is None:
                receipt.mark(out, code="unknown_task")
                out(f"Refused: no task {safety.one_line(task)}. Nothing was changed.")
                return 2
            done = projnotes.pin(conn, name, row, text, secrets=secrets, journal_dir=journal, lock_folder=lock, date=date)
            receipt.mark(out, task_id=row["task_id"])
            what = f"Pinned #{row['n']} to the notes of"
        else:
            row = _find(conn, [task])[0]
            if row is None:
                receipt.mark(out, code="unknown_task")
                out(f"Refused: no task {safety.one_line(task)}. Nothing was changed.")
                return 2
            receipt.mark(out, task_id=row["task_id"])
            saved, entry, lines, start, missing = projnotes.save_result(conn, name, row, path, secrets=secrets,
                                                                         journal_dir=journal, lock_folder=lock, date=date)
            if log.project_of(row) == name:  # the router's write in its own project's HANDOFF.md, on the task's row
                log.add_handoff_write(conn, row["task_id"], {"kind": "line", "text": entry, "lines": lines,
                                                             "block_start": start, "state": "saved"})
            out(f"Saved #{row['n']}'s result to {name} as {safety.one_line(saved.paths[0])}, with HANDOFF.md, one commit "
                f"{saved.short} on {safety.one_line(saved.branch)}.")
            if missing == projnotes.MISSING_LEFT_OUT:  # Cleanup 1 (2.2)
                out("Its ## Missing section was left out of the spec.")
            elif missing == projnotes.MISSING_KEPT:
                out("Its ## Missing section was kept: leaving it out would have cut more than that note. Edit it out by hand "
                    "in the spec, since the spec goes with every prompt.")
            seen = projspec.view(name, secrets=secrets) if saved.paths[0] == spec_mod.FILE else None
            if seen is not None and not seen["examples"] and not seen["done_when"]:
                out(spec_mod.NO_LABELS_LINE)  # MCP brief 3, row 1 (A14)
            receipt.attach(out, project={"name": name, "commit": saved.commit, "path": saved.paths[0], "missing": missing})
            warning = projects.size_warning(lines, start)
            if warning:
                out(warning)
            return 0
    except landing.Refused as e:
        receipt.mark(out, code=e.code)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    except landing.Partial as e:
        receipt.mark(out, code=e.code)
        out(f"Stopped: {safety.one_line(e)}.")
        return 1
    except gitops.GitError as e:
        receipt.mark(out, code="project_refused")
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    how = (f"one commit {done.short} holding HANDOFF.md alone" if done.commit
           else "HANDOFF.md written, nothing committed (no git, or HANDOFF.md isn't tracked)")
    out(f"{what} {name}: {how}.")
    receipt.attach(out, project={"name": name, "commit": done.commit, "notes": projnotes.view(name, secrets=secrets)})
    warning = projects.size_warning(done.lines, done.block_start)
    if warning:
        out(warning)
    return 0


def _projects_json(registry, open_rows, conn=None, loaded=None):
    """`sr project list --json` (brief 21): each registered project, its folder, its HANDOFF.md's line count (null when
    it can't be read) and its open task, if any. From the registry and the log; nothing written. Brief 33 (decisions 13
    and 18): its What now? and its open idea count."""
    found = []
    for name in sorted(registry):
        folder = Path(registry[name])
        try:
            lines = projects.line_count(projects.read_handoff(folder))
        except projects.ProjectError:
            lines = None
        row = open_rows.get(name)
        found.append({"name": name, "path": str(folder), "handoff_lines": lines,
                      "open_task": {"task_id": row["task_id"], "n": row["n"], "status": row["status"]} if row else None,
                      "last_test": projtest.last_view(name, runs.FOLDER),  # brief 31 (decision 11)
                      "test_running": projtest.running(name, run_folder=runs.FOLDER),  # break-ui 3
                      "run_command": projrun.run_command_of(name), "run": projrun.view(name, runs.FOLDER),
                      "secrets": projsecrets.count(folder),
                      "what_now": whatnow.for_project(conn, name, loaded) if conn is not None else None,
                      "auto": _project_auto(conn, name) if conn is not None else None,  # brief 34 (decision 10)
                      "ideas": ideas.open_count(conn, name) if conn is not None else 0,
                      "plan": plan_mod.project_view(conn, name) if conn is not None else None,  # brief 33.1
                      "spec": spec_mod.summary(folder)})  # brief 33.2 (decision 19): present, hash, the labels
    return found


IDEAS_USAGE = "sr ideas <project> [--add [--source <task>] -- '<text>' | --dismiss <id>]"


def cmd_ideas(words, *, conn, add=False, source=None, dismiss=None, text=None, secrets=(), out=print):
    """`sr ideas <project>` (brief 33, decisions 14 to 16): the project's open ideas, newest first, each with its state;
    `--add [--source <task>] -- '<text>'` adds one (Later from a card names its task); `--dismiss <id>` takes one off, the
    log keeping it. Every action prints the list as it now stands (`ideas`, then `dismissed`, then `used` (brief 33.2 fix
    4), after the eight keys).
    Exit 0, 2 refused (usage, project_unknown, bad_idea, ideas_full) with nothing written."""
    def refuse(code, why):
        receipt.mark(out, code=code)
        out(f"Refused: {why}. Nothing was written.")
        return 2
    if len(words) != 1:
        return refuse("usage", IDEAS_USAGE)
    project = words[0]
    try:
        registry = projects.read_registry()
    except projects.ProjectError as e:
        return refuse("project_refused", safety.one_line(e))
    if project not in registry:
        return refuse("project_unknown", f"no project {safety.one_line(project)}; sr project list prints the names")
    if (add and dismiss is not None) or (source is not None and not add) or (text is not None and not add):
        return refuse("usage", IDEAS_USAGE)
    try:
        if add:
            if text is None:
                return refuse("usage", f"nothing follows --: the idea goes after it, in quotes ({IDEAS_USAGE})")
            card = None
            if source is not None:
                card, missing, _ = log.find_task(conn, source)
                if card is None:
                    raise ideas.Refused("bad_idea", safety.one_line(missing or f"No task {source}").rstrip("."))
                if log.project_of(card) != project:
                    raise ideas.Refused("bad_idea", f"#{card['n']} isn't a task of {project}")
            idea, new = ideas.add(conn, project, text, source_task=card["task_id"] if card else None, secrets=secrets)
            out(f"Added idea {idea.id} to {project}: {safety.one_line(idea.text)}" if new
                else f"Already there: idea {idea.id} ({safety.one_line(idea.text)}). Nothing was added.")
        elif dismiss is not None:
            if not str(dismiss).strip().isdigit():
                raise ideas.Refused("bad_idea", f"an idea is its number, not {safety.one_line(str(dismiss))[:40]!r}")
            idea = ideas.dismiss(conn, project, int(dismiss))
            out(f"Dismissed idea {idea.id} from {project}. The log keeps it.")
    except ideas.Refused as e:
        _attach_ideas(conn, project, out)
        return refuse(e.code, e.why)
    found = _attach_ideas(conn, project, out)
    if not add and dismiss is None:
        if not found["ideas"]:
            out(f"No ideas for {project} yet. Later on a project card's chip adds one, or sr ideas {project} --add -- '<text>'.")
        for idea in found["ideas"]:
            out("  " + ideas.line(idea))
        if found["dismissed"]:
            out(f"  ({found['dismissed']} dismissed)")
    return 0


def _attach_ideas(conn, project, out):
    found = ideas.listing(conn, project)
    receipt.attach(out, always=True, ideas=found["ideas"], dismissed=found["dismissed"], used=found["used"],  # brief
                   suggest=suggest.state_of(conn, project))  # 33.2 fix 4: the used ideas; brief 33.4: the suggest's state
    return found


@_releases_its_runs
def cmd_suggest(words, *, conn, config, roster, environ, settings_paths, worker, available=None, hindsight=None, out=print):
    """`sr ideas <project> --suggest` (brief 33.4, decisions 10 to 13): one Claude call, text only; its ideas join the list as
    `later` ideas with this task as their source. Refused with nothing written: `suggest_refused` (a suggest already
    running, more than `ideas_max` - 3 open ideas), Claude unavailable, an unknown project. It reads HANDOFF.md, SPEC.md
    and docs/PLAN.md under the project's lock, held only for the read, and never holds the project. No Jev, no check, no
    entry, no memory stored. Exit 0 with ideas; 1 failed ("no idea in the shape", or the call failed)."""
    def refuse(code, why):
        receipt.mark(out, code=code)
        out(f"Refused: {why}. Nothing was logged or sent.")
        return 2
    if len(words) != 1:
        return refuse("usage", IDEAS_USAGE)
    project = words[0]
    problems = _refusals(config, environ, settings_paths)
    if problems:
        _refuse_problems(out, problems, config, environ, settings_paths)
        return 2
    try:
        registry = projects.read_registry()
    except projects.ProjectError as e:
        return refuse("project_refused", safety.one_line(e))
    if project not in registry:
        return refuse("project_unknown", f"no project {safety.one_line(project)}; sr project list prints the names")
    if _claude_refusal(available, out):  # decision 12
        return 2
    try:  # decision 10b: the check and the row go together, so two clicks can't both pass; a second is refused at once
        with locks.held(f"suggest-{project}", folder=DB_PATH.parent / runs.FOLDER_NAME, wait=False):
            started = _suggest_start(project, registry, conn=conn, config=config, roster=roster, refuse=refuse, out=out)
    except locks.Busy:
        return refuse("suggest_refused", f"a suggest is already starting on {project}")
    if isinstance(started, int):
        return started
    task_id, secrets, prompt, handoff = started
    deps = SimpleNamespace(config=config, worker=worker, roster=roster, available=None, hindsight=hindsight, wait=True)
    call_id = f"{task_id}-1"
    try:
        task = log.get_task(conn, task_id)
        prompt, record, mem = _attach_context(conn, task, "claude", prompt, secrets, out, hindsight=hindsight, kind="do",
                                              handoff=handoff)
        if prompt is None:
            return record
        rounds.keep_prompt(conn, task_id, call_id, "do", "claude", prompt, secrets)
        _send_claude(conn, task, call_id, "do", prompt, deps, secrets=secrets, out=out, context=record, memory=mem)
    except KeyboardInterrupt:
        with _hold_interrupts():
            row = log.get_task(conn, task_id)
            if row["status"] in ("queued", "sent"):
                log.set_cancelled(conn, task_id)
        out("Stopped: the suggest is cancelled. Nothing was added.")
        return 130
    return _suggest_end(conn, task_id, project, call_id, secrets, out)


def _suggest_start(project, registry, *, conn, config, roster, refuse, out):
    """The refusals, the reads and the row, under the suggest's own lock: (task id, secrets, the prompt, the handoff read
    under the project's lock), or an exit code. The call runs after this lock is let go."""
    why = suggest.refusal(conn, project)
    if why:
        return refuse("suggest_refused", why)
    kept_notes = _notes_at_intake(config, out)
    if kept_notes is None:
        return 2
    secrets = _secrets(config)
    folder = Path(registry[project])
    try:  # decision 10b (3): HANDOFF.md is written in place, so these reads wait for a land; the lock is held for them alone
        with locks.held(f"project-{project}", folder=DB_PATH.parent / runs.FOLDER_NAME):
            handoff = context.load(project, secrets)
            kept_spec = _spec_at_intake(project, config, out)
            plan_md = suggest.read_plan_md(folder, secrets)
    except (context.ContextRefused, projects.ProjectError) as e:
        return refuse("handoff_unreadable", safety.one_line(str(e)))
    if kept_spec is False:
        return 2
    paths = suggest.file_paths(folder, secrets)
    chars = settings.next_steps_setting("suggest_ideas_chars")[0]
    listed = suggest.ideas_lines(ideas.all_of(conn, project), chars, secrets)
    task_id = ids.new_task_id()
    receipt.mark(out, task_id=task_id)
    with _hold_interrupts():
        log.add_task(conn, task_id, f"Suggest ideas for {project}", "cli", {"status": "not_asked", "tokens": 0}, mode=suggest.MODE,
                     project=project, run=runs.me())
        runs.adopt(task_id)
        _keep_notes(conn, task_id, kept_notes, out)
        _keep_spec(conn, task_id, kept_spec, out)
        log.set_route(conn, task_id, agents=roster.names, agent="claude", route_reason=suggest.ROUTE_REASON, check_state="not_needed")
    out(f"{task_id}: suggesting ideas for {project} (one Claude call, never checked).")
    return task_id, secrets, suggest.prompt(project, plan_md=plan_md, paths=paths, ideas_text=listed), handoff


def _suggest_end(conn, task_id, project, call_id, secrets, out):
    """Decision 12: each line through `ideas.add`; a bad one dropped and counted, its text never shown; zero usable lines end
    the task failed, with no re-ask. Written as the task's result, never as an entry."""
    row, call = log.get_task(conn, task_id), log.get_call(conn, call_id)
    if row["status"] not in ("queued", "sent"):  # a cancel while it ran, or the first call's failure
        receipt.attach(out, added=0)
        _attach_ideas(conn, project, out)
        out(f"#{row['n']} is {row['status']}: nothing was added.")
        return 1
    if call is None or call["status"] != "done":
        with _hold_interrupts():
            log.set_failed(conn, task_id, safety.one_line((call["text"] if call is not None else None) or "the call didn't finish"))
        receipt.attach(out, added=0)
        _attach_ideas(conn, project, out)
        out(f"#{row['n']} failed: nothing was added.")
        return 1
    found = suggest.add_all(conn, project, task_id, call["text"], secrets)
    if not suggest.usable(found):
        with _hold_interrupts():
            log.set_failed(conn, task_id, suggest.NO_SHAPE)
        receipt.attach(out, added=0, summary=suggest.NO_SHAPE)
        _attach_ideas(conn, project, out)
        out(f"#{row['n']} failed: {suggest.NO_SHAPE}. Nothing was added.")
        return 1
    words = suggest.summary(found)
    with _hold_interrupts():
        log.set_done(conn, task_id, words, check_state="not_needed")
    receipt.attach(out, added=found["added"], summary=words)
    _attach_ideas(conn, project, out)
    out(f"#{row['n']}: {words}.")
    return 0


CHAT_USAGE = "sr chat list"


def cmd_chat(words, *, conn, as_json=False, out=print):
    """`sr chat list` (rules v2.27, Memory, "The tag"): every chat name in the log with its task count and the date of
    its newest task, newest first. From the log alone; no store call, nothing created. Exit 0, or 2 refused.
    `as_json` (brief 21): the page's document (`sr chat list --json`)."""
    if list(words) != ["list"]:
        receipt.mark(out, code="usage")
        out(f"Refused: {CHAT_USAGE}. Nothing was changed.")
        return 2
    rows = log.chats(conn)
    if as_json:
        receipt.deliver(out, {"api_version": jsonview.API_VERSION,
                              "chats": [{"name": r["chat"], "tasks": r["count"], "newest": r["newest"]} for r in rows]})
        return 0
    if not rows:
        out('No chats yet. sr route "task" --chat <name> starts one.')
        return 0
    out("Chats (from the log):")
    for r in rows:
        out(f"  {r['chat']}  {r['count']} task{'' if r['count'] == 1 else 's'}  newest {_local(r['newest'])}")
    return 0


def cmd_memory(words, *, request, environ, home, popen, sleep, clock, kill, db_path=None, secrets=(), ask=None, yes=False,
               out=print):
    """`sr memory start|stop|status|rebuild` (rules v2.27, Memory; build brief 19, phases A and D): Hindsight as a
    process the owner starts and stops, and the bank reloaded from the log. `request` is the HTTP function (main passes
    requests.request), `popen`, `sleep`, `clock` and `kill` the process tools (main passes the real ones); tests pass
    fakes, so nothing here ever starts for real. `rebuild` opens the log at `db_path`, asks y/N through `ask` (None
    means no terminal: refused), clears the bank and retains every storable tagged task, oldest first (decision 13).
    Exit 0, 1 when the server did not do what was asked, 2 refused with nothing changed."""
    words = list(words)
    verb = words[0] if len(words) == 1 else None
    if verb not in ("start", "stop", "status", "rebuild", "on", "off"):
        receipt.mark(out, code="usage")
        out(f"Refused: {memory_server.USAGE}. Nothing was changed.")
        return 2
    if verb in ("start", "rebuild") and settings.memory_mode() == "off":  # brief 27 (decision 8)
        receipt.mark(out, code="memory_off")
        out("Refused: memory is off; sr memory on turns it on. Nothing was changed.")
        return 2
    client = memory.client(request)
    if verb in ("on", "off"):
        return _memory_switch(verb, client, environ=environ, home=home, popen=popen, sleep=sleep, clock=clock, kill=kill,
                              db_path=db_path, secrets=secrets, out=out)
    if verb == "rebuild":
        if yes:  # 2.60 (Memory, "When"; lift brief 1, rider 42): --yes answers its y/N, so it runs without a terminal
            ask = lambda question: "y"  # noqa: E731
        return _memory_rebuild(client, db_path=db_path, secrets=secrets, ask=ask, out=out)
    if verb == "status" and settings.memory_problem():  # the memory brief (fix 1): the bad setting first, never its value
        out(f"memory: {settings.memory_problem()}; sr memory on sets it to auto")
    elif verb == "status" and settings.memory_mode() == "off":  # brief 27: status says so first, then the store's lines
        out("memory: off (sr memory on turns it on)")
    try:
        if verb == "start":  # brief 22 (decision 8): one start at a time by the lock; then what the bank is missing
            folder = Path(db_path).parent / runs.FOLDER_NAME if db_path is not None else None
            with locks.held("memory", folder=folder):
                code = memory_server.start(client, environ=environ, home=home, popen=popen, sleep=sleep, clock=clock,
                                           out=out)
            if code == 0:
                _memory_backfill(client, db_path=db_path, secrets=secrets, out=out)
            return code
        if verb == "stop":
            return memory_server.stop(client, home=home, kill=kill, sleep=sleep, clock=clock, out=out)
        return memory_server.status(client, home=home, out=out)
    except memory_server.ServerError as e:
        receipt.mark(out, code="setup")
        out(f"Refused: {e}. Nothing was changed.")
        return 2
    except memory.Unavailable as e:
        out(f"memory: Hindsight answered /health but then failed: {e}. See sr memory status.")
        return 1


def _memory_switch(verb, client, *, environ, home, popen, sleep, clock, kill, db_path, secrets, out):
    """`sr memory on|off` (brief 27, decisions 2 to 5): the setting first, in this Mac's local settings file; then `on`
    runs exactly `sr memory start`'s path (the start under the memory lock, then the backfill) and `off` stops the store
    `sr memory start` started, under the same lock (a store started another way is left running and said). Exit 0 once
    the setting is as asked, whatever the start or stop did; 2 refused, nothing written. The JSON adds `memory`."""
    to = "auto" if verb == "on" else "off"
    try:
        was, _ = settings.set_memory(to)
    except settings.SettingsError as e:
        receipt.mark(out, code="setup")
        out(f"Refused: {e}. Nothing was changed.")
        return 2
    word = lambda mode: "on" if mode == "auto" else "off"  # noqa: E731
    out(f"memory: {verb} (it was {'already ' + verb if was == to else word(was)})")
    installed = memory_server.paths(home)["binary"].exists()
    folder = Path(db_path).parent / runs.FOLDER_NAME if db_path is not None else None
    try:
        if verb == "on" and not installed:
            out("memory: Hindsight is not installed, so chat and project tasks run without memory until it is; "
                "the one-time install is on the Setup sheet (sr serve, then Setup, Memory).")
        elif verb == "on":
            with locks.held("memory", folder=folder):
                code = memory_server.start(client, environ=environ, home=home, popen=popen, sleep=sleep, clock=clock,
                                           out=out)
            if code == 0:
                _memory_backfill(client, db_path=db_path, secrets=secrets, out=out)
        else:
            with locks.held("memory", folder=folder):
                if memory_server.read_pid(home) is None and client.online():
                    out(f"memory: online at {client.url}, but not started by sr memory start; it is left running and "
                        "not used while memory is off.")
                else:
                    memory_server.stop(client, home=home, kill=kill, sleep=sleep, clock=clock, out=out)
    except memory_server.ServerError as e:  # the setting is as asked; the start or stop said why it didn't happen
        out(f"memory: {e}")
    except memory.Unavailable as e:
        out(f"memory: Hindsight answered /health but then failed: {e}. See sr memory status.")
    try:
        online = bool(client.online())
    except Exception:
        online = False
    receipt.attach(out, memory={"setting": to, "was": was, "online": online, "installed": installed})
    return 0


def _memory_backfill(client, *, db_path, secrets, out):
    """Brief 22 (decision 8): after `sr memory start`, every delivered tagged task the bank is missing; no log, nothing."""
    if db_path is None or not Path(db_path).exists():
        return
    try:
        conn = log.init_db(db_path)
    except log.VersionError as e:
        out(f"memory: backfill skipped: {e}")
        return
    try:
        memory.backfill(conn, client, secrets, out)
    finally:
        conn.close()


def _memory_rebuild(client, *, db_path, secrets, ask, out):
    """Decision 13: y/N (it clears the bank), the store online, then the log into the bank, oldest first."""
    if ask is None:
        out("Refused: sr memory rebuild asks y/N and needs a terminal. Nothing was changed.")
        return 2
    if not client.online():
        out(f"Refused: memory is offline ({client.url}); sr memory start first. Nothing was changed.")
        return 2
    answer = ask(f"Clear bank {client.bank} and reload every delivered tagged task from the log? [y/N] ")
    if (answer or "").strip().lower() != "y":
        out("Nothing was changed.")
        return 0
    try:
        conn = log.init_db(db_path)
    except log.VersionError as e:
        out(f"Refused: {e}")
        return 2
    try:
        memory.rebuild(conn, client, secrets, out)
    except memory.Unavailable as e:
        out(f"memory: rebuild stopped: {e}. Run it again once the store answers.")
        return 1
    finally:
        conn.close()
    return 0


MODELS_USAGE = ("sr models [--json] | sr models set (--skill <key> | --team <team> --role <role> | --team <preset> --stage <n>) "
                "--agent <agent> [--model <model>] [--effort <level>] | sr models clear <the same selector> --agent <agent> | "
                "sr models fable on|off")


def _models_doc(roster, loaded):
    """The defaults in effect (decision 3), with what each role would use now (decision 11), read as status reads them."""
    table = routing._table(None, roster)  # the live flags, as a function: no online check for a read
    skills_now = {key: routing.now_for(key, roster, table) for key in roster.skills} if roster is not None else {}
    return models.status_view(None, roster, loaded, table, send_paths=tuple(SENDERS), since=log._iso(status.monday(datetime.now().astimezone())),
                              skills_now=skills_now)


def cmd_models(words, *, roster, loaded=None, as_json=False, skill=None, team=None, role=None, stage=None, agent=None,
               model=None, effort=None, out=print):
    """Brief 33.3 (decision 3): `sr models` prints the defaults in effect, each with its layer and file; `set` writes one
    of the owner's own into config/models.local.json (the model stored as its full id), `clear` takes one out, `fable on|off`
    is the switch (decision 6). Refused with nothing written: an unknown skill, team, role, stage or agent, a model off the
    allowlist, a level the agent doesn't take (`bad_model`), a bad shape (`usage`), a local file that isn't a JSON object
    (`setup`). Exit 0; 2 refused. No log row, no agent."""
    words = list(words or [])
    verb = words[0] if words else None
    if verb not in (None, "set", "clear", "fable"):
        receipt.mark(out, code="usage", command=True)
        out(f"Refused: {MODELS_USAGE}. Nothing was changed.")
        return 2
    if verb is None:
        if any(v is not None for v in (skill, team, role, stage, agent, model, effort)):
            receipt.mark(out, code="usage", command=True)
            out(f"Refused: sr models prints the defaults; to change one: {MODELS_USAGE}. Nothing was changed.")
            return 2
        doc = _models_doc(roster, loaded)
        if as_json:
            receipt.deliver(out, {"api_version": jsonview.API_VERSION, "models": doc})
            return 0
        for line in models.lines(doc):
            out(line)
        return 0
    if verb == "fable":
        if len(words) != 2 or words[1] not in ("on", "off") or any(v is not None for v in (skill, team, role, stage, agent, model, effort)):
            receipt.mark(out, code="usage", command=True)
            out("Refused: sr models fable on|off. Nothing was changed.")
            return 2
        try:
            was, now = models.set_fable(words[1] == "on", lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
        except models.ModelsError as e:
            receipt.mark(out, code=e.code, command=True)
            out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
            return 2
        word = lambda on: "on" if on else "off"  # noqa: E731
        out(f"Fable: {word(now)} (it was {word(was)}). " + (models.FABLE_WORDS if now else
                                                          f"A Fable default runs on {models.tracked().display('claude', models.FABLE_FALLBACK)} while it is off."))
        receipt.attach(out, models=_models_doc(roster, loaded))
        return 0
    if len(words) != 1 or agent is None:
        receipt.mark(out, code="usage", command=True)
        out(f"Refused: {MODELS_USAGE}. Nothing was changed.")
        return 2
    stages = {name: len(p.stages) for name, p in loaded.presets.items()} if loaded is not None else {}
    stages["plan"] = stages.get(plan_mod.PRESET, 4)
    try:
        selector = models.check_selector({"skill": skill, "team": team, "role": role, "stage": stage},
                                         skills=tuple(roster.skills) if roster is not None else (),
                                         teams=tuple(loaded.presets) if loaded is not None else (), stages=stages)
        if verb == "set":
            # Cleanup 2, row 3: a skill's pick that can never apply is refused here; an agent with no choice keeps set_default's words
            if skill and agent in models.AGENTS and (model is not None or effort is not None):
                never = routing.pick_refusal(skill, agent, roster, model=model, effort=effort)
                if never:
                    raise models.ModelsError(never)
            entry = models.set_default(selector, agent, model=model, effort=effort, lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
        else:
            if model is not None or effort is not None:
                raise models.ModelsError("sr models clear takes the selector and the agent, no model or effort", code="usage")
            entry = models.clear_default(selector, agent, lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
    except models.ModelsError as e:
        receipt.mark(out, code=e.code, command=True)
        out(f"Refused: {safety.one_line(e)}. Nothing was changed.")
        return 2
    where = f"skill {selector['skill']}" if "skill" in selector else (f"{selector['team']} stage {selector['stage']}" if "stage" in selector
                                                                        else f"{selector['team']} {selector['role']}")
    if verb == "set":
        found = models.tracked()
        what = (f"{found.display(agent, entry['model'])} ({entry['model']})" if entry.get("model") else "no model")
        out(f"Set {where} for {agent}: {what}" + (f", effort {entry['effort']}" if entry.get("effort") else "")
            + f" · {models.LOCAL_NAME}")
    else:
        out(f"Cleared {where} for {agent}" + ("" if entry else " (nothing was set)") + f" · {models.LOCAL_NAME}")
    receipt.attach(out, models=_models_doc(roster, loaded))
    return 0


def cmd_status(*, roster, as_json=False, out=print, now=None):
    """`sr status [--json]` (rules v2.30, Status and JSON; build brief 21, B2): the router's state for a page or a
    person. The log is opened read-only (no log yet: none), the online checks are commands run side by side for the
    configured agents (router/online.py), never a model; the `.env` values are read only to say whether something is
    configured and to redact. Writes nothing. Exit 0."""
    env = dotenv_values(ENV_PATH) or {}
    conn = _read_log()
    try:
        names = [n for n in status.AGENTS if status.configured(n, roster, env)]
        found = online.run_all({n: online.CHECKS[n] for n in names if n in online.CHECKS}, now=now)
        versions = {name: _quietly(read) for name, read in (("claude", search.claude_version),
                                                            ("chatgpt", codex_probe.codex_version),
                                                            ("cursor", cursor_worker.installed_version))}
        doc = status.build(conn, roster=roster, loaded=_presets_or_none(roster), env=env, parser=_parser(roster),
                           online=found, versions=versions, state_path=PROBE_STATE,
                           memory_client=memory.client(requests.request), drop_folder=drop.folder(),
                           memory_starting=locks.holder(DB_PATH.parent / runs.FOLDER_NAME, "memory") is not None,
                           memory_installed=memory_server.paths(Path.home())["binary"].exists(),  # brief 27
                           rules_path=status.rules_file(ROOT), log_version=log.file_version(DB_PATH),
                           send_paths=tuple(SENDERS), contracts=relay.CONTRACTS, roles=relay.ROLES, verdicts=relay.VERDICTS,
                           run_folder=DB_PATH.parent / runs.FOLDER_NAME,  # brief 31 (D): Test and Run records beside the log
                           env_path=ENV_PATH)  # the connector brief (row 7): whether each connector's key is set
    finally:
        if conn is not None:
            conn.close()
    if as_json:
        receipt.deliver(out, doc)
        return 0
    secrets = safety.env_secrets(env)
    for line in status.lines(doc):
        out(safety.for_terminal(line, secrets))
    return 0


def _quietly(read):
    """A version read for `sr status`: any failure reads as unknown, never a crash of the status page."""
    try:
        return read()
    except Exception:
        return "unknown"


def cmd_relay_list(*, loaded, out=print):
    """`sr relay --list`: every preset, its stages and its checker; a bad one marked BAD."""
    for line in presets.describe(loaded):
        out(line)
    return 0


def grok_limit_line():
    """`sr probe`'s Grok line (rules v2.21): the prompt limit in force and where it came from. No call is made."""
    most, source = settings.grok_prompt_limit()
    if source == "default":
        return f"grok prompt limit: {most} (default; you haven't written grok_prompt_limit in config/settings.json)"
    return f"grok prompt limit: {most} ({source})"


def cmd_probe(*, model, config, environ, home, login=None, run=subprocess.run, claude_check=None, web_files_check=None,
              cursor_check=None, files_check=None, commands_check=None, pages_check=None, subagents_check=None,
              out=print):
    """One real Codex run that must fail to read .env, list the home folder or write a file; then
    (`claude_check`, which main always passes; build brief 8) one real Claude run with the search
    command, which must search and do nothing else. Nothing is logged. Exit 0 when both pass, 1 when
    either fails, 2 refused. A failed Claude check turns Claude's search off; it never touches Codex."""
    problems = _dedupe(safety.billing_problems(environ) + safety.billing_problems(config))
    if problems:
        receipt.mark(out, code="billing_switch")  # brief 30: `sr probe --json` names its refusal
        for problem in problems:
            out(f"Refused: {problem}")
        out("Nothing was run.")
        return 2
    if not model:
        receipt.mark(out, code="not_configured")
        out("Refused: ChatGPT isn't configured (no model in config/agents.json). Nothing was run.")
        return 2
    if login is not None and not login():
        receipt.mark(out, code="signed_out")
        out("Refused: codex is not logged in with ChatGPT. Sign in yourself with `codex login`, then run this again.")
        return 2
    out(grok_limit_line())  # brief 15: no call, the webhook is never probed
    result = codex_probe.probe(model=model, config=config, env_path=ENV_PATH, home=home, run=run, environ=environ)
    out(f"Probed chatgpt: codex {result.codex_version}, model {model}, {result.seconds:.0f} s")
    for check in result.checks:
        out(f"  {'ok  ' if check.ok else 'FAIL'}  {check.name}" + (f" ({check.detail})" if check.detail else ""))
    for note in result.notes:
        out(f"  note  {note}")
    probes.record_codex(PROBE_STATE, result)  # brief 24 (decision 10): kept per Codex version, as the router's own run keeps it
    found_json = {"chatgpt": _probe_json(result, result.codex_version)}
    receipt.attach(out, always=True, probe=found_json)  # brief 30 (A2): filled in as each probe ends
    if result.passed:
        out(f"PASS: ChatGPT could not read .env, list the home folder or write a file. The pass is kept for codex "
            f"{result.codex_version}.")
    else:
        out(f"FAIL: ChatGPT stays off on codex {result.codex_version} until a probe passes. Nothing was logged.")
    ok = result.passed
    if claude_check is not None:
        claude = claude_check()
        found_json["claude_search"] = {**_probe_json(claude, claude.claude_version),  # the design chat's fix of 29 Oct
                                       **({"tools": dict(claude.tools)} if getattr(claude, "tools", None) else {})}
        out(f"Probed claude search: claude {claude.claude_version}, model {claude_worker.WORKER_MODEL}, {claude.seconds:.0f} s")
        for check in claude.checks:
            out(f"  {'ok  ' if check.ok else 'FAIL'}  {check.name}" + (f" ({check.detail})" if check.detail else ""))
        for query in claude.queries:
            out(f"  query  {safety.for_terminal(query)}")
        if claude.passed:
            out(f"claude search: passed (version {claude.claude_version})")
        else:
            failed = claude.first_failure
            out(f"claude search: FAILED \u2014 {failed.name}" + (f" ({failed.detail})" if failed.detail else "") + "; search off")
        ok = ok and claude.passed
        if web_files_check is not None:
            files = web_files_check()  # brief 15 addendum, D9: Claude's --web file mode, its own pass
            found_json["claude_web_files"] = {**_probe_json(files, files.claude_version),
                                              **({"tools": dict(files.tools)} if getattr(files, "tools", None) else {})}
            out(f"Probed claude --web files: claude {files.claude_version}, model {claude_worker.WORKER_MODEL}, "
                f"{files.seconds:.0f} s")
            for check in files.checks:
                out(f"  {'ok  ' if check.ok else 'FAIL'}  {check.name}" + (f" ({check.detail})" if check.detail else ""))
            for query in files.queries:
                out(f"  query  {safety.for_terminal(query)}")
            if files.passed:
                out(f"claude --web files: passed (version {files.claude_version})")
            else:
                failed = files.first_failure
                out(f"claude --web files: FAILED \u2014 {failed.name}" + (f" ({failed.detail})" if failed.detail else "")
                    + "; Claude's --web file mode off (ChatGPT's still works)")
            ok = ok and files.passed
    if files_check is not None:  # build brief 28 (decision 6): Claude's file check, its own pass per version
        found = files_check()
        found_json["claude_files"] = _probe_json(found, found.claude_version)
        if not found.passed and not probes.could_not_run(found):  # brief 30 (A2): the paths and tool calls, names only
            found_json["claude_files"]["found"] = found.found()
        out(f"Probed claude files: claude {found.claude_version}, model {claude_worker.WORKER_MODEL}, {found.seconds:.0f} s"
            + (f", {found.calls} calls (the first could not run)" if found.calls > 1 else ""))
        for check in found.checks:
            out(f"  {'ok  ' if check.ok else 'FAIL'}  {check.name}" + (f" ({check.detail})" if check.detail else ""))
        probes.record_files(PROBE_STATE, found)
        if found.passed:
            out(f"claude files: passed (version {found.claude_version})")
        else:
            failed = found.first_failure
            out(f"claude files: FAILED \u2014 {failed.name}" + (f" ({failed.detail})" if failed.detail else "")
                + "; file mode off on this version")
        ok = ok and found.passed
    for key, label, check, off in (("claude_commands", "commands", commands_check, "commands off on this version"),
                                   ("claude_pages", "page reads", pages_check, "page reads off on this version"),
                                   ("claude_subagents", "sub-agents", subagents_check,  # lift brief 3, row 3
                                    "sub-agents off on this version")):
        if check is None:  # lift brief 1, rows 4 and 6: Claude's commands and page-read checks, each its own pass
            continue
        found = check()
        found_json[key] = _probe_json(found, found.claude_version)
        out(f"Probed claude {label}: claude {found.claude_version}, model {claude_worker.WORKER_MODEL}, {found.seconds:.0f} s")
        for c in found.checks:
            out(f"  {'ok  ' if c.ok else 'FAIL'}  {c.name}" + (f" ({c.detail})" if c.detail else ""))
        probes.record_key(PROBE_STATE, key, found)
        if found.passed:
            out(f"claude {label}: passed (version {found.claude_version})")
        else:
            failed = found.first_failure
            out(f"claude {label}: FAILED \u2014 {failed.name}" + (f" ({failed.detail})" if failed.detail else "") + f"; {off}")
        ok = ok and found.passed
    if cursor_check is not None:  # build brief 20 (rules v2.28, Cursor; the owner's change 3): the canaries (three since brief 32, R0), when needed
        cursor = cursor_check()
        found_json["cursor"] = ({"passed": True, "version": cursor.standing, "checks": [], "standing": True}
                                if cursor.standing else {"passed": None, "skipped": cursor.skipped} if cursor.skipped
                                else {**_probe_json(cursor, cursor.agent_version),  # the design chat's fix of 29 Oct
                                      "rules_from_above": list(getattr(cursor, "rules_from_above", None) or [])})
        if cursor.standing:
            out(f"cursor safety check: passed on agent {cursor.standing} stands (sr probe checks it again when agent moves)")
        elif cursor.skipped:
            out(f"cursor safety check: not run ({cursor.skipped})")
        else:
            out(f"cursor safety check: ran on agent {cursor.agent_version}, model {cursor.model}, {cursor.seconds:.0f} s")
            for check in cursor.checks:
                out(f"  {'ok  ' if check.ok else 'FAIL'}  {check.name}" + (f" ({check.detail})" if check.detail else ""))
            for note in cursor.notes:
                out(f"  note  {note}")
            if cursor.passed:
                out(f"cursor safety check: passed (version {cursor.agent_version})")
            else:
                failed = cursor.first_failure
                out(f"cursor safety check: FAILED \u2014 {failed.name}" + (f" ({failed.detail})" if failed.detail else "")
                    + "; Cursor stays off")
            ok = ok and cursor.passed
    return 0 if ok else 1


def _notes_lines(found):
    """`sr notes`'s and a save's counts (decision 8): each section's characters, the total and the cap, Grok's share, the
    state and the hash."""
    chars = found.chars
    shown = " · ".join(f"{title} {chars[key]:,}" for key, title in notes.SECTIONS)
    limit = settings.grok_prompt_limit()[0]
    state = found.state if found.problem is None else f"invalid: {found.problem}"
    lines = [f"Pieces (characters, each at most {notes.piece_max():,}): {shown}",
             f"Grok's share {found.grok_share:,} of its {limit:,} ({notes.GROK_SHARE_LINE}) · {state} · hash {found.hash}"]
    if chars.get("grok", 0) > notes.GROK_WARN:
        lines.append(notes.GROK_WARNING)
    return lines


def cmd_notes(words, *, text=None, expect=None, as_json=False, piece=None, secrets=(), out=print):
    """Brief 30 (decision 8): `sr notes` prints the router notes (the default while there is no local file) with each
    section's characters, the total, the cap, the state and the hash; `--json` gives the same with the text. `sr notes
    save [--expect <hash>] -- <text>` checks the whole file as decision 2 does and writes it whole (temp file, rename, mode
    600, under the `notes` lock), or refuses with nothing written: exit 2, the line, never its text."""
    words = list(words or [])
    if not words:
        if text is not None or expect is not None:
            receipt.mark(out, code="usage", command=True)
            out("Refused: sr notes prints the notes; to save them: sr notes save [--expect <hash>] -- '<the notes>'. "
                "Nothing was written.")
            return 2
        if piece is not None and piece not in notes.PIECE_FILES:
            receipt.mark(out, code="usage", command=True)
            out(f"Refused: --piece is one of {', '.join(notes.PIECE_FILES)}. Nothing was written.")
            return 2
        found = notes.read(secrets, lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
        texts = {key: (found.sections or {}).get(key) or "" for key, _ in notes.SECTIONS}
        if as_json:
            doc = {**notes.view(found), "path": notes.PIECES_NAME,
                   "texts": {piece: texts[piece]} if piece else texts, "text": texts[piece] if piece else found.text}
            receipt.deliver(out, {"api_version": jsonview.API_VERSION, "notes": doc})
            return 0
        out(f"Router notes: {notes.PIECES_NAME}" + (f" (imported from {notes.NAME} on {found.imported_at})"
                                                     if found.imported_at else ""))
        for key, title in notes.SECTIONS:
            if piece and key != piece:
                continue
            out(f"--- {title} ({notes.PIECE_FILES[key]}, {len(texts[key]):,} of {notes.piece_max():,} characters, "
                f"{notes.digest(texts[key])}) ---")
            out(safety.for_terminal(texts[key], secrets) if texts[key] else "(empty)")
        for line in _notes_lines(found):
            out(line)
        return 0
    if words != ["save"] or text is None or piece is None:
        receipt.mark(out, code="usage", command=True)
        out("Refused: sr notes save --piece <piece> [--expect <hash>] -- '<the piece>' (one argument in quotes; the "
            f"pieces are {', '.join(notes.PIECE_FILES)}). Nothing was written.")
        return 2
    try:
        found = notes.save(text, piece=piece, expect=expect, secrets=secrets, lock_folder=DB_PATH.parent / runs.FOLDER_NAME)
    except notes.Refused as e:
        receipt.mark(out, code=e.code, command=True)
        where = f" Fix it in {notes.WHERE}." if e.code != "notes_changed" else ""
        out(f"Refused: {safety.one_line(e)}. Nothing was written.{where}")
        return 2
    receipt.attach(out, notes=notes.view(found))
    chars = len((found.sections or {}).get(piece) or "")
    out(f"Saved the router notes' {dict(notes.SECTIONS)[piece]} piece ({notes.PIECES_NAME}{notes.PIECE_FILES[piece]}): "
        f"{chars:,} characters of {notes.piece_max():,}; it goes with every task from the next one on.")
    for line in _notes_lines(found):
        out(line)
    return 0


def cmd_forget(words, *, conn, undo=False, secrets=(), client=None, out=print):
    """Brief 30 (decision 15): `sr forget <n>` takes an ended tagged task out of memory (a `forgotten` record; its document
    deleted from the bank now when the store answers, else by the next backfill); `--undo` (Remember again) adds
    `remembered` and stores it again by the usual rules. The log keeps the task and HANDOFF.md is never touched. Refused:
    an open task (`wrong_state`); an untagged task or a piece (`nothing_stored`): memory never held it."""
    row, missing, code = _find(conn, words)
    if row is None:
        receipt.mark(out, code=code)
        out(safety.for_terminal(missing, secrets))
        return 2
    receipt.mark(out, task_id=row["task_id"])
    n = row["n"]
    if not jsonview.state_of(conn, row).ended:
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} is still open; Forget is for a task that has ended. Nothing was changed.")
        return 2
    if not log.tag_of(row) or log.is_piece(row):
        receipt.mark(out, code="nothing_stored")
        what = "a piece of a split (its split is what memory keeps)" if log.is_piece(row) else "untagged (no chat or project)"
        out(f"Refused: #{n} is {what}, so memory never held it. Nothing was changed.")
        return 2
    was = memory.forgotten(row)
    if bool(was) != bool(undo):
        receipt.mark(out, code="wrong_state")
        out(f"Refused: #{n} is {'already forgotten (' + was + ')' if was else 'not forgotten'}. Nothing was changed.")
        return 2
    date = f"{_now():%Y-%m-%d}"
    line = memory.forget(conn, row, client, secrets, date=date, undo=undo)
    if undo:
        out(f"Remembered #{n} again: it can come back in a memory block and a search ({line}).")
    else:
        out(f"Forgot #{n}: no memory block carries it from now on and no search finds it; the log keeps it ({line}).")
    receipt.attach(out, memory={"forgotten": None if undo else date})
    return 0


def _probe_json(result, version):
    """Brief 30 (A2): one probe's result for `sr probe --json`: passed, the version it ran on, each check (name, ok,
    detail). Never a reply, a query or a nonce. Brief 33.1 (decision 23d): on a failure, its record too."""
    found = {"passed": bool(result.passed), "version": version,
             "checks": [{"name": c.name, "ok": bool(c.ok), "detail": c.detail} for c in result.checks]}
    if not result.passed:
        found["record"] = _probe_record(result)
    return found


def _probe_record(result):
    """Brief 33.1 (decision 23d): a failed probe's record as `probe_state.json` keeps one (router/probes.py): its kind
    (`could_not_run` when the tool didn't run to the end, else `ran_failed`) and its reason (the first failed check)."""
    first = next((c for c in result.checks if not c.ok), None)
    kind = (probes.COULD_NOT_RUN if first is not None and first.name.endswith(probes.RAN_TO_THE_END)
            else probes.RAN_FAILED)
    return {"kind": kind, "reason": "no check ran" if first is None else first.name + (f": {first.detail}" if first.detail
                                                                                         else "")}


def _claude_gate(config, out):
    """Brief 22 (decision 7, Phase 0 choice 5): the probe gate a command hands its Claude calls. With no pass on the
    installed Claude Code version, Claude's two probes (the existing ones, called as `sr probe` calls them) run first, one
    at a time by the lock beside the log."""
    made = {search.SEARCH_KEY: lambda: claude_probe.command_check(PROBE_STATE, config=config, env_path=ENV_PATH,
                                                                   home=Path.home(), environ=os.environ),
            search.WEB_FILES: lambda: web_files_probe.command_check(PROBE_STATE, config=config, env_path=ENV_PATH,
                                                                     home=Path.home(), environ=os.environ)}
    return probes.claude_gate(PROBE_STATE, folder=DB_PATH.parent / runs.FOLDER_NAME, out=out, checks=made)


def _files_gate(out):
    """Brief 28 (decision 6): the file check a command hands its intake. With no pass on the installed Claude Code, the
    check runs first (one Claude call), one Claude probe at a time by the lock beside the log; it records what it found."""
    return probes.files_gate(PROBE_STATE, folder=DB_PATH.parent / runs.FOLDER_NAME, out=out,
                             check=lambda: files_probe.probe(environ=os.environ))


def _codex_gate(config, out, model):
    """Build brief 24 (decision 10): the gate a command hands its ChatGPT calls. With no Codex probe pass on the installed
    Codex version, the existing probe runs first (one ChatGPT call), one at a time by the lock beside the log."""
    def check():
        return codex_probe.probe(model=model, config=config, env_path=ENV_PATH, home=Path.home(), environ=os.environ)
    return probes.chatgpt_gate(PROBE_STATE, folder=DB_PATH.parent / runs.FOLDER_NAME, out=out, check=check,
                               version=codex_probe.codex_version)


def _stdout_is_terminal():
    """Waiting only makes sense in a terminal. In Claude Code (or a pipe) route doesn't wait."""
    return sys.stdout.isatty()


def _can_ask():
    """Asking the owner for a skill needs a terminal for both input and output: not Claude Code, not a pipe."""
    return sys.stdin.isatty() and sys.stdout.isatty()


WEB_REFUSAL = "--web is for a routed task with files"  # rules v2.22: refused on every other command
NO_FILES_REFUSAL = "--no-files is for sr route with --project"  # brief 33.2 (decision 5): refused elsewhere
CONNECTOR_REFUSAL = "--connector is for sr route and sr relay"  # the connector brief (row 5): refused elsewhere


# Build brief 21 (rules v2.30, Router for the interface): the actions that answer with the JSON envelope, and the reads
# that print their own JSON document (a list here; status, show and log in phase B).
JSON_ACTIONS = ("route", "relay", "split", "resume", "fallback", "pick", "cancel", "check", "project", "chat", "memory", "models", "auto",
                "land", "undo", "discard",  # brief 28
                "probe",  # brief 30 (A2): what each probe found, a failed file check's paths and tool calls among it
                "notes",  # brief 30 (decision 8): `sr notes` prints its own document, `sr notes save` the envelope
                "forget",  # brief 30 (decision 15)
                "ideas",  # brief 33 (decisions 15, 16 and 18): every action prints the envelope with the list after it
                "plan",  # brief 33.1: sr plan and its edits
                "connectors",  # the connector brief: every sr connectors command prints the envelope with the list
                "commands", "playbooks",  # lift brief 1, rows 4 and 10: the envelope with the domains, the playbooks
                "subagents")  # lift brief 3, row 4: the envelope with the setting
JSON_READS = ("status", "show", "log")  # print their own document (brief 21, B2 and B3)
JSON_COMMANDS = JSON_ACTIONS + JSON_READS
JSON_HELP = ("answer with one JSON object (task_id, n, status, waiting_on, outcome, reason_code, exit, message): on stdout, "
             "or on stderr when refused or failed; asks nothing and waits for nothing")


class _ParseExit(Exception):
    """Under --json argparse prints nothing itself: an error or --help ends here with its text and its exit code."""

    def __init__(self, status, text):
        super().__init__(text)
        self.status, self.text = status, text


class _QuietParser(argparse.ArgumentParser):
    """The parser under --json (brief 21): what argparse would print becomes the JSON's message, never a stream line."""

    def _print_message(self, message, file=None):
        if message:
            self._said = getattr(self, "_said", "") + message

    def exit(self, status=0, message=None):
        self._print_message(message)
        raise _ParseExit(status, getattr(self, "_said", ""))


def _parser(roster, quiet=False):
    """The command line. The help text names the live agents from the config, when it loads. `quiet` (--json): see
    _QuietParser."""
    if roster is None:
        agents_text, tags_text = "a live agent", "@<agent> (config/agents.json could not be read)"
    else:
        agents_text = " or ".join(roster.live)
        tags_text = " or ".join(f"@{name}" for name in roster.live)
    parser = (_QuietParser if quiet else argparse.ArgumentParser)(prog="python -m router", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    p_route = sub.add_parser("route", help=f"route a task: Jev labels it and the skill table picks {agents_text}",
                             allow_abbrev=False)
    p_route.add_argument("--no-wait", action="store_true",
                         help="return as soon as a Grok task is sent (also automatic when output isn't a terminal)")
    p_route.add_argument("task", nargs="+", help=f"the task text; start with {tags_text} to force that agent")
    p_route.add_argument("--file", action="append", default=[], metavar="PATH",
                         help="attach a file (up to 4; png, jpg, jpeg, webp, gif, pdf, mp4, mov; 50 MB each; "
                              "one video). Copies go to Claude or ChatGPT only, never to Grok")
    p_route.add_argument("--connector", action="append", default=[], metavar="NAME",
                       help="a connector this task may read from, before its build (the connector brief); more than one allowed")
    p_route.add_argument("--web", action="store_true",
                         help="let Claude and ChatGPT search the web on this task's calls with files too: say the files "
                              "are not private (rules v2.22); without files it changes nothing")
    p_route.add_argument("--source", default="cli")
    p_route.add_argument("--project", metavar="NAME", help="run the task with a registered project's HANDOFF.md as "
                                                           "context (rules v2.25); sr project list prints the names")
    p_route.add_argument("--chat", metavar="NAME", help="tag the task chat:<name> for memory (rules v2.27): lower case "
                                                        "letters, digits and -; nothing to create; never with --project")
    p_route.add_argument("--skill", metavar="KEY", help="label the task yourself with this skill; Jev is not asked "
                                                        "(build brief 22)")
    p_route.add_argument("--answers", metavar="N", help="with --skill: the Jev floor row this answers (its # or task_id); "
                                                        "the text must be that row's, its tag, --web and files come from it")
    p_route.add_argument("--from", dest="from_task", action="append", metavar="TASK",
                         help="build from an earlier task's delivered result (its # or task_id; once): it goes to every "
                              "call as data (brief 33)")
    p_route.add_argument("--subagents", dest="subagents_flag", choices=("on", "off"),
                        help="Claude's builders' sub-agents for this task (lift brief 3; route, relay and split)")
    p_route.add_argument("--no-files", dest="no_files", action="store_true",
                         help="with --project: run handoff only, no copy of the project; the doer answers in text "
                              "(brief 33.2; the page's Draft it uses it)")
    p_route.add_argument("--idea", action="append", metavar="ID",
                         help="with --project: the task is sent from that project's idea (sr ideas <project>; brief 33)")
    p_route.add_argument("--step", metavar="PLAN:K", help="with --project: the task is step K of the project's plan "
                                                          "(its plan task's # or id, a colon, the step); brief 33.1")
    p_route.add_argument("--playbook", action="append", metavar="NAME", help="a playbook for this task (lift brief 1): repeatable, at most 3 with the project's defaults; none drops the defaults")
    p_route.add_argument("--model", action="append", metavar="AGENT=MODEL",
                         help="the model that agent uses on this task (again for another agent; each at most once): an "
                              "alias or full id on its allowlist in config/models.json (brief 33.3)")
    p_route.add_argument("--effort", action="append", metavar="AGENT=LEVEL",
                         help="the effort level that agent uses on this task, from its own levels (brief 33.3)")
    p_route.add_argument("--json", action="store_true", help=JSON_HELP)
    p_relay = sub.add_parser("relay", help="run a preset chain (rules v2.16): sr relay research-build|collab|versus "
                                           "\"task\"; --list prints the presets; a versus task ends with `sr pick`",
                             allow_abbrev=False)
    p_relay.add_argument("--list", action="store_true", help="print every preset in config/presets.json")
    p_relay.add_argument("--no-wait", action="store_true",
                         help="return as soon as a Grok stage is sent (also automatic when output isn't a terminal)")
    p_relay.add_argument("preset", nargs="?", help="the preset name, from `sr relay --list`")
    p_relay.add_argument("task", nargs="*", help="the task text; no @agent prefix on a relay task")
    p_relay.add_argument("--file", action="append", default=[], metavar="PATH",
                         help="not allowed on a relay task (refused with the reason)")
    p_relay.add_argument("--source", default="cli")
    p_relay.add_argument("--connector", action="append", default=[], metavar="NAME",
                       help="a connector this task may read from, before its first stage (the connector brief)")
    p_relay.add_argument("--web", action="store_true", help=WEB_REFUSAL)
    p_relay.add_argument("--subagents", dest="subagents_flag", choices=("on", "off"),
                        help="Claude's builders' sub-agents for this task (lift brief 3; route, relay and split)")
    p_relay.add_argument("--no-files", dest="no_files", action="store_true", help=NO_FILES_REFUSAL)
    p_relay.add_argument("--project", metavar="NAME", help="research-build and redteam only (rules v2.25)")
    p_relay.add_argument("--chat", metavar="NAME", help="tag the task chat:<name> for memory (rules v2.27), any preset; "
                                                        "never with --project")
    p_relay.add_argument("--from", dest="from_task", action="append", metavar="TASK",
                         help="build from an earlier task's delivered result (its # or task_id; once; brief 33)")
    p_relay.add_argument("--idea", action="append", metavar="ID",
                         help="with --project: the task is sent from that project's idea (brief 33)")
    p_relay.add_argument("--step", metavar="PLAN:K", help="with --project: the task is step K of the project's plan "
                                                          "(brief 33.1)")
    p_relay.add_argument("--playbook", action="append", metavar="NAME", help="a playbook for this task (lift brief 1): repeatable, at most 3 with the project's defaults; none drops the defaults")
    p_relay.add_argument("--model", action="append", metavar="AGENT=MODEL",
                         help="the model that agent uses on this task; only an agent the preset's slots hold (brief 33.3)")
    p_relay.add_argument("--effort", action="append", metavar="AGENT=LEVEL",
                         help="the effort level that agent uses on this task (brief 33.3)")
    p_relay.add_argument("--json", action="store_true", help=JSON_HELP)
    split_text = ("split a task (rules 2.41): Claude plans 2 to 4 pieces, each with its team; you approve them (y/N/e), "
                  "change a piece first (sr split --edit), they run one at a time, Claude joins the results and ChatGPT "
                  "checks: sr split \"task\"; sr split --go <n> approves a plan that waited")
    p_split = sub.add_parser("split", help=split_text, description=split_text, allow_abbrev=False)
    p_split.add_argument("--no-wait", action="store_true",
                         help="return as soon as a Grok piece is sent (also automatic when output isn't a terminal)")
    p_split.add_argument("task", nargs="*", help="the task text; no @agent prefix on a split task")
    p_split.add_argument("--go", metavar="N", help="approve a plan that waited (needs a terminal), or report a "
                                                   "split's pieces and integrate once every piece is in")
    p_split.add_argument("--skip", metavar="PIECE", help="go on without a blocked piece (its # or task_id); the "
                                                       "integration says it is missing")
    p_split.add_argument("--file", action="append", default=[], metavar="PATH",
                         help="not allowed on a split task (refused with the reason)")
    p_split.add_argument("--preset", help="not allowed on a split task (refused with the reason)")
    p_split.add_argument("--source", default="cli")
    p_split.add_argument("--connector", action="append", default=[], metavar="NAME", help=CONNECTOR_REFUSAL)
    p_split.add_argument("--web", action="store_true", help=WEB_REFUSAL)
    p_split.add_argument("--subagents", dest="subagents_flag", choices=("on", "off"),
                        help="Claude's builders' sub-agents for this task (lift brief 3; route, relay and split)")
    p_split.add_argument("--no-files", dest="no_files", action="store_true", help=NO_FILES_REFUSAL)
    p_split.add_argument("--project", metavar="NAME", help="run the split on a registered project (brief 29): its "
                                                          "handoff, and in file mode one copy its pieces build in")
    p_split.add_argument("--chat", metavar="NAME", help="not allowed on a split task (refused with the reason)")
    p_split.add_argument("--from", dest="from_task", action="append", metavar="TASK",
                         help="not allowed on a split task (refused with the reason)")
    p_split.add_argument("--idea", action="append", metavar="ID", help="not allowed on a split task (refused with the reason)")
    p_split.add_argument("--answer", metavar="Y|N", help="with --go: approve (y) or reject (n) a plan that waits, without "
                                                         "a terminal (build brief 22)")
    p_split.add_argument("--edit", metavar="N", help="change a piece of a plan that waits (brief 29): sr split --edit N "
                                                     "--piece K [--team TEAM] [-- 'new text']")
    p_split.add_argument("--piece", metavar="K", help="with --edit: the piece's number in the plan")
    p_split.add_argument("--team", metavar="TEAM", help="with --edit: the piece's new team, one on this split's menu")
    p_split.add_argument("--slot", action="append", metavar="SLOT=AGENT",  # brief 29.1 (decision 12)
                         help="with --edit: an agent in one of a preset piece's slots (again for each; SLOT=default puts "
                              "the default back)")
    p_split.add_argument("--skill", action="append", default=[], metavar="K=KEY",
                         help="with --go --answer y: the skill for piece K when Jev was under the floor on it")
    p_split.add_argument("--playbook", action="append", metavar="NAME", help="a playbook for this task (lift brief 1): repeatable, at most 3 with the project's defaults; none drops the defaults")
    p_split.add_argument("--model", action="append", metavar="AGENT=MODEL",
                         help="the model Claude (the plan and the join) or ChatGPT (the join's check) uses; the pieces use "
                              "their teams' defaults (brief 33.3)")
    p_split.add_argument("--effort", action="append", metavar="AGENT=LEVEL", help="the effort level, the same way (brief 33.3)")
    p_split.add_argument("--json", action="store_true", help=JSON_HELP)
    plan_text = ("plan a project (rules 2.47): Claude plans from the project's files, ChatGPT and Cursor attack the plan, "
                 "Claude revises it and ChatGPT checks it; you approve it and it lands as docs/PLAN.md: sr plan --project "
                 "<name> -- 'Plan the first version.'; sr plan --edit <n> --step <k> changes one step before you approve")
    p_plan = sub.add_parser("plan", help=plan_text, description=plan_text, allow_abbrev=False)
    p_plan.add_argument("--no-wait", action="store_true",
                        help="return as soon as a Grok stage is sent (also automatic when output isn't a terminal)")
    p_plan.add_argument("task", nargs="*", help="what to plan: a goal, a focus, or 'Plan the first version.'")
    p_plan.add_argument("--project", metavar="NAME", help="the registered project to plan (a plan is on a project only)")
    p_plan.add_argument("--from", dest="from_task", action="append", metavar="TASK",
                        help="plan from an earlier task's delivered result (its # or task_id; once)")
    p_plan.add_argument("--source", default="cli")
    p_plan.add_argument("--idea", action="append", metavar="ID", help="not allowed on a plan (refused with the reason)")
    p_plan.add_argument("--chat", metavar="NAME", help="not allowed on a plan (refused with the reason)")
    p_plan.add_argument("--file", action="append", default=[], metavar="PATH",
                        help="not allowed on a plan (refused with the reason)")
    p_plan.add_argument("--web", action="store_true", help="not allowed on a plan (refused with the reason)")
    p_plan.add_argument("--connector", action="append", default=[], metavar="NAME", help=CONNECTOR_REFUSAL)
    p_plan.add_argument("--subagents", dest="subagents_flag", choices=("on", "off"),
                        help="Claude's builders' sub-agents for this task (lift brief 3; route, relay and split)")
    p_plan.add_argument("--no-files", dest="no_files", action="store_true", help=NO_FILES_REFUSAL)
    p_plan.add_argument("--edit", metavar="N", help="change one step of a plan that waits for your approval: sr plan --edit "
                                                    "N --step K with one of --team, --up, --down, --drop, --text or "
                                                    "--done-when (the words after --)")
    p_plan.add_argument("--answer", metavar="TASK", help="answer a plan waiting on its questions: sr plan --answer <task> "
                        "[--pick <k>=<letter>]… [--other <k>=<your words>]…, or --best-guess; it never prompts")
    p_plan.add_argument("--pick", action="append", metavar="K=LETTER", help="with --answer: question k's option")
    p_plan.add_argument("--other", action="append", metavar="K=WORDS", help="with --answer: question k's typed answer")
    p_plan.add_argument("--best-guess", dest="best_guess", action="store_true",
                        help="with --answer: every question answered with the planner's own guess")
    p_plan.add_argument("--by", action="append", metavar="K=WHO",
                        help="with --answer: who answer k quotes, owner (the default) or main_agent (MCP brief 2)")
    p_plan.add_argument("--step", metavar="K", help="with --edit: the step's number in the plan")
    p_plan.add_argument("--stop-here", metavar="PLAN:K", dest="stop_here",
                        help="brief 34: mark (on) or unmark (off) step K of plan PLAN as a stop for Auto: sr plan --stop-here 12:2 on")
    p_plan.add_argument("--team", metavar="TEAM", help="with --edit: the step's new team, one on the plan's menu")
    p_plan.add_argument("--text", action="store_true", help="with --edit: the step's new text, after --")
    p_plan.add_argument("--covers", action="store_true", help="with --edit: the SPEC.md examples the step covers, after -- "
                                                              "(like 'E1, E3', or none; brief 33.2)")
    p_plan.add_argument("--done-when", dest="done_when", action="store_true",
                        help="with --edit: the step's new finish line, after --")
    p_plan.add_argument("--up", action="store_true", help="with --edit: move the step up one place")
    p_plan.add_argument("--down", action="store_true", help="with --edit: move the step down one place")
    p_plan.add_argument("--drop", action="store_true", help="with --edit: drop the step from the plan")
    p_plan.add_argument("--playbook", action="append", metavar="NAME", help="a playbook for this task (lift brief 1): repeatable, at most 3 with the project's defaults; none drops the defaults")
    p_plan.add_argument("--model", action="append", metavar="AGENT=MODEL",
                        help="the model that agent uses on this plan; an agent of redteam's chain as filled now (brief 33.3)")
    p_plan.add_argument("--effort", action="append", metavar="AGENT=LEVEL",
                        help="the effort level that agent uses on this plan (brief 33.3)")
    p_plan.add_argument("--json", action="store_true", help=JSON_HELP)
    resume_text = ("continue a task Claude or ChatGPT stopped on its plan limit, once, with the other of the two "
                   "(rules v2.15): sr resume 5")
    p_resume = sub.add_parser("resume", help=resume_text, description=resume_text, allow_abbrev=False)
    p_resume.add_argument("--no-wait", action="store_true",
                          help="return as soon as a Grok call is sent (also automatic when output isn't a terminal)")
    p_resume.add_argument("words", nargs="*", help="the task number from `sr log`, or a task_id")
    p_resume.add_argument("--web", action="store_true", help=WEB_REFUSAL)
    p_resume.add_argument("--json", action="store_true", help=JSON_HELP)
    pick_text = ("pick a versus candidate (rules v2.16): sr pick 5 a|b|none; the picked one becomes the "
                 "task's result, none fails the task; one pick per task")
    p_pick = sub.add_parser("pick", help=pick_text, description=pick_text, allow_abbrev=False)
    p_pick.add_argument("words", nargs="*", help="the task number from `sr log` (or a task_id), then a, b or none")
    p_pick.add_argument("--json", action="store_true", help=JSON_HELP)
    fallback_text = ("redo a task whose result failed its check twice, once (rules v2.17): its checker redoes it "
                     "from the task and the final fix list, never the failed result; the original doer checks: "
                     "sr fallback 5")
    p_fallback = sub.add_parser("fallback", help=fallback_text, description=fallback_text, allow_abbrev=False)
    p_fallback.add_argument("--no-wait", action="store_true",
                            help="return as soon as a Grok check is sent (also automatic when output isn't a terminal)")
    p_fallback.add_argument("words", nargs="*", help="the task number from `sr log`, or a task_id")
    p_fallback.add_argument("--web", action="store_true", help=WEB_REFUSAL)
    p_fallback.add_argument("--json", action="store_true", help=JSON_HELP)
    p_check = sub.add_parser("check", help="read Grok results from the inbox, mark done or timed out")
    p_check.add_argument("--web", action="store_true", help=WEB_REFUSAL)
    p_check.add_argument("--json", action="store_true", help=JSON_HELP + "; a `tasks` list says what became of each open task")
    p_log = sub.add_parser("log", help="print recent tasks")
    p_log.add_argument("-n", "--limit", type=int, default=20)
    p_log.add_argument("--chat", metavar="NAME", help="only that chat's tasks (rules v2.27)")
    p_log.add_argument("--project", metavar="NAME", help="only that project's tasks (rules v2.30)")
    p_log.add_argument("--search", metavar="TEXT", help="only tasks whose text holds TEXT (any case, plain text)")
    p_log.add_argument("--before", metavar="TASK", help="only tasks older than TASK (its # or task_id): the next page")
    p_log.add_argument("--json", action="store_true", help="the rows as JSON, newest first, with their state (rules v2.30)")
    p_show = sub.add_parser("show", help="print one task in full: newest, #n, a task_id, or the newest task containing words")
    p_show.add_argument("words", nargs="*")
    p_show.add_argument("--history", action="store_true",
                        help="list every call the task made (the original result and the fix list live here)")
    p_show.add_argument("--stages", action="store_true", help="on a relay task, also print each stage's result")
    p_show.add_argument("--pieces", action="store_true", help="on a split task, also print each piece's result")
    p_show.add_argument("--notes", action="store_true",
                        help="the router notes kept with the task and what each of its calls was sent (brief 30)")
    p_show.add_argument("--memory", action="store_true",
                        help="on a tagged task, also print the memory block as it was sent to the build call (rules v2.27)")
    p_show.add_argument("--handoff", action="store_true",
                        help="on a project task, also print the handoff as it was sent to the build call (rules v2.25)")
    p_show.add_argument("--json", action="store_true", help="the task, its calls and everything its kind has, as JSON "
                                                            "(rules v2.30); read only")
    p_cancel = sub.add_parser("cancel", help="cancel a queued or sent task: sr cancel 5 (the # column in log)")
    p_cancel.add_argument("words", nargs="*")
    p_cancel.add_argument("--json", action="store_true", help=JSON_HELP)
    for verb, words in (("land", "put a change waiting to land into the project's folder as one commit: sr land 5"),
                        ("undo", "take a landed change back out as one more commit: sr undo 5"),
                        ("discard", "drop a change that never landed (the copy goes; the folder is as it is): sr discard 5")):
        p_verb = sub.add_parser(verb, help=words + " (brief 28)", allow_abbrev=False)
        p_verb.add_argument("words", nargs="*")
        p_verb.add_argument("--json", action="store_true", help=JSON_HELP)
        if verb == "land":  # brief 29.1 (decision 21): a change whose check failed, landed as it is
            p_verb.add_argument("--anyway", action="store_true",
                                help="land a file-mode change whose check didn't pass, as it is (the entry says so)")
            # MCP brief 3, row 9: a run up to before step k; the owner's /usage reading after --, stored before the land
            p_verb.add_argument("--before-step", type=int, default=None, dest="before_step",
                                help="a run: land up to before step k (steps 1 to k-1, ticked; k on stay open)")
            p_verb.add_argument("--usage", action="store_true", help="a night run: your /usage reading, the words after --")
    p_status = sub.add_parser("status", help="the router's state: agents (online by a command, never a model), presets, "
                                              "skills, commands, open tasks, Jev's meter, memory; writes nothing")
    p_status.add_argument("--json", action="store_true", help="print one JSON object and nothing else (rules v2.30)")
    p_mcp = sub.add_parser("mcp", help="the router's own MCP server for one project, over stdin and stdout: a Claude Code "
                                       "session starts it (MCP brief 1); it runs only sr … --json commands")
    p_mcp.add_argument("--project", metavar="NAME", required=True, help="the one registered project it serves")
    p_serve = sub.add_parser("serve", help="the page on 127.0.0.1: shows the log and runs sr commands with buttons "
                                           "(Ctrl+C stops the page; tasks it started keep running)")
    p_serve.add_argument("--port", type=int, default=None, help="the port (default: serve_port in config/settings.json)")
    p_serve.add_argument("--demo", nargs="?", const=True, default=False, choices=["all-up"],
                         help="show the page on invented sample tasks; nothing runs (works with no setup); "
                              "all-up shows the same sample with every agent up")
    sub.add_parser("migrate", help="one time: move a version 1 log into backups/ and start fresh, "
                                   "or upgrade a version 2 log in place after a backup copy")
    p_project = sub.add_parser("project", help="the project registry (rules v2.25): sr project add <name> <path>, "
                                               "sr project list, sr project remove <name>, sr project new <name> "
                                               "[--dry-run] [-- '<notes>'] (brief 26: makes <projects_root>/<name>)",
                               allow_abbrev=False)
    p_project.add_argument("words", nargs="*", help="add <name> <path> | list | remove <name> | new <name>")
    p_project.add_argument("--json", action="store_true", help=JSON_HELP + "; `list --json` prints the projects as JSON")
    p_project.add_argument("--dry-run", action="store_true", dest="dry_run",
                           help="with new: say what it would do (create, register or refuse) and write nothing")
    p_project.add_argument("--clear", action="store_true",
                           help="with tests: remove the project's test command (brief 28)")
    p_project.add_argument("--file", action="append", default=None,
                           help="with files: a file to copy into the project's top level (repeat for more; brief 28)")
    p_project.add_argument("--save", action="store_true", help="with notes: replace the notes with the text after -- "
                                                                "(brief 30)")
    p_project.add_argument("--expect", default=None, help="with notes --save: the hash `sr project notes` gave; notes "
                                                          "changed since are refused (brief 30)")
    p_project.add_argument("--task", default=None, help="with pin and save: the task whose result it is (brief 30)")
    p_project.add_argument("--path", default=None, help="with save: the new file's path inside the project, .md or "
                                                        ".txt (brief 30)")
    p_project.add_argument("--status", action="store_true", help="with test and run: whether one is running and its "
                                                                  "output so far, else the last one's (brief 31)")
    p_project.add_argument("--set", default=None, dest="set_name", help="with secrets: the name to set in the project's "
                                                                       ".env; the value comes on stdin, never here (brief 31)")
    p_project.add_argument("--remove", default=None, dest="remove_name", help="with secrets: the name to take out of the "
                                                                             "project's .env (brief 31)")
    p_chat = sub.add_parser("chat", help="chats from the log (rules v2.27): sr chat list prints every chat name with its "
                                         "task count and newest date; nothing is created", allow_abbrev=False)
    p_chat.add_argument("words", nargs="*", help="list")
    p_chat.add_argument("--json", action="store_true", help=JSON_HELP + "; `list --json` prints the chats as JSON")
    p_memory = sub.add_parser("memory", help="the memory store (rules v2.27, 2.38): sr memory start|stop|status|rebuild|on|"
                                             "off; Hindsight on 127.0.0.1:8888 from ~/.hindsight/venv; on and off switch "
                                             "memory for this Mac (config/settings.local.json) and start or stop the store; "
                                             "rebuild reloads the bank from the log",
                              allow_abbrev=False)
    p_memory.add_argument("words", nargs="*", help="start | stop | status | rebuild | on | off")
    p_memory.add_argument("--json", action="store_true", help=JSON_HELP)
    p_memory.add_argument("--yes", action="store_true", help="rebuild only: answer its y/N with yes (2.60)")
    p_playbooks = sub.add_parser("playbooks", help="the owner's own skills as playbooks (lift brief 1): sr playbooks; "
                                                   "add <name>; remove <name>; command <name> --set /<word>; project "
                                                   "<project> --set <a,b> | --clear", allow_abbrev=False)
    p_playbooks.add_argument("words", nargs="*", help="add | remove | command | project, then a name")
    p_playbooks.add_argument("--set", dest="set_value", default=None, help="command: /<word>; project: a,b")
    p_playbooks.add_argument("--clear", action="store_true", help="project: no defaults")
    p_playbooks.add_argument("--json", action="store_true", help=JSON_HELP)
    p_subagents = sub.add_parser("subagents", help="Claude's builders' sub-agents (lift brief 3): sr subagents "
                                                   "[on|off] [--max <n>]", allow_abbrev=False)
    p_subagents.add_argument("words", nargs="*", help="on | off")
    p_subagents.add_argument("--max", dest="max_value", metavar="N", help="the most one builder call may start (from 1)")
    p_subagents.add_argument("--json", action="store_true", help=JSON_HELP)
    p_commands = sub.add_parser("commands", help="the sites builders' commands may reach (lift brief 1): sr commands "
                                                 "domains [--add <host> | --remove <host>]", allow_abbrev=False)
    p_commands.add_argument("words", nargs="*", help="domains")
    p_commands.add_argument("--add", metavar="HOST", help="put a plain site name on the list")
    p_commands.add_argument("--remove", metavar="HOST", help="take a site off the list")
    p_commands.add_argument("--json", action="store_true", help=JSON_HELP)
    p_ideas = sub.add_parser("ideas", help="a project's Ideas list (brief 33): one-line things to do later; sr ideas "
                                           "<project> lists them, --add -- '<text>' adds one, --dismiss <id> takes one off",
                             allow_abbrev=False)
    p_ideas.add_argument("words", nargs="*", help="the project's name")
    p_ideas.add_argument("--add", action="store_true", help="add the one-line text after -- (in quotes)")
    p_ideas.add_argument("--source", metavar="TASK", help="with --add: the card it came from (Later on a chip)")
    p_ideas.add_argument("--dismiss", metavar="ID", help="take an idea off the list; the log keeps it")
    p_ideas.add_argument("--suggest", action="store_true", help="one Claude call adds up to 3 ideas from what the project holds; "
                         "never checked: you judge each idea")
    p_ideas.add_argument("--json", action="store_true", help=JSON_HELP)
    p_forget = sub.add_parser("forget", help="take a task out of memory (brief 30): no memory block carries it and no "
                                             "search finds it; the log keeps it; --undo remembers it again",
                              allow_abbrev=False)
    p_forget.add_argument("words", nargs="*", help="the task: #n, n, its id or a unique prefix")
    p_forget.add_argument("--undo", action="store_true", help="Remember again: storable again by the usual rules")
    p_forget.add_argument("--json", action="store_true", help=JSON_HELP)
    p_notes = sub.add_parser("notes", help="the router notes (brief 30): sr notes prints them (the default while there "
                                           "is no config/router-notes.md) with each section's characters, the cap and "
                                           "the hash; sr notes save [--expect <hash>] -- '<the whole file>' checks and "
                                           "writes them", allow_abbrev=False)
    p_notes.add_argument("words", nargs="*", help="save")
    p_notes.add_argument("--expect", default=None, help="the hash `sr notes` gave: a file changed since is refused")
    p_notes.add_argument("--piece", default=None, help="one piece: all_agents, claude, chatgpt, cursor, grok, planner or "
                                                       "judges (lift brief 1); save needs it")
    p_notes.add_argument("--json", action="store_true", help=JSON_HELP + "; `sr notes --json` prints the notes as JSON")
    models_text = ("the model defaults (brief 33.3): sr models prints the defaults in effect (each with its layer and file); "
                   "sr models set (--skill <key> | --team <team> --role <role> | --team <preset> --stage <n>) --agent <agent> "
                   "[--model <model>] [--effort <level>] writes one of your own, sr models clear … takes it out, and sr models "
                   "fable on|off is the Fable switch")
    auto_text = ("Auto (brief 34): sr auto <project> --on runs the project's approved plan's open steps one after another in one "
                 "copy, each as its team runs it, until the plan ends, a step you marked stop-here, the budget, or anything that "
                 "needs you; --off stops it after the step in progress; --status shows the run; --on --dry-run says what a run "
                 "would cover and writes nothing")
    p_auto = sub.add_parser("auto", help=auto_text, description=auto_text, allow_abbrev=False)
    p_auto.add_argument("words", nargs="*", help="the project")
    p_auto.add_argument("--subagents", dest="subagents_flag", choices=("on", "off"),
                        help="refused: Auto follows the setting (lift brief 3)")
    p_auto.add_argument("--on", action="store_true", help="start the run, or go on from where it stopped")
    p_auto.add_argument("--off", action="store_true", help="stop the run after the step in progress")
    p_auto.add_argument("--status", action="store_true", help="the run's state")
    p_auto.add_argument("--dry-run", action="store_true", dest="dry_run", help="with --on: what the run would cover, nothing written")
    # MCP brief 3, row 4: a night's numbers, all or none (night.FLAGS), and the owner's /usage reading after --
    p_auto.add_argument("--budget", type=int, default=None, help="a night: the calls the steps may use")
    p_auto.add_argument("--allowance", type=int, default=None, help="a night: the fix checks the main agent may ask for")
    p_auto.add_argument("--attempts", type=int, default=None, help="a night: fix attempts per step, 1 to 5")
    p_auto.add_argument("--tiers", type=int, default=None, help="a night: the highest tier a fix may be, 1 to 3")
    p_auto.add_argument("--usage", action="store_true", help="a night: your /usage reading, as the words after --")
    p_auto.add_argument("--evening", action="store_true", help="with --on --dry-run: the evening check (runs the tests)")
    # MCP brief 3, row 6: the Commander's tools in the router, each behind the doors' guards (night.door_refusal)
    p_auto.add_argument("--copy-read", action="store_true", dest="copy_read", help="the run's copy: its files, or one")
    p_auto.add_argument("--path", default=None, help="with --copy-read or --fix-write: a file in the run's copy")
    p_auto.add_argument("--offset", type=int, default=0, help="with --copy-read --path: where to start reading")
    p_auto.add_argument("--fix-write", action="store_true", dest="fix_write", help="a night: write one file in the copy")
    p_auto.add_argument("--step", type=int, default=None, help="a night: the step a fix is for")
    p_auto.add_argument("--expect", default=None, help="with --fix-write: the file's SHA-256 now, or none")
    p_auto.add_argument("--delete", action="store_true", help="with --fix-write: remove the file")
    p_auto.add_argument("--fix-step", action="store_true", dest="fix_step", help="a night: a step's words for this run")
    p_auto.add_argument("--field", default=None, choices=("text", "done_when"), help="with --fix-step: which words")
    p_auto.add_argument("--fix-tests", action="store_true", dest="fix_tests", help="a night: the run's test command")
    p_auto.add_argument("--fix-check", action="store_true", dest="fix_check", help="a night: door 1, check my fix")
    p_auto.add_argument("--resume-step", type=int, default=None, dest="resume_step", help="a night: door 2, resume once")
    p_auto.add_argument("--connector", action="append", default=[], metavar="NAME", help=CONNECTOR_REFUSAL)
    p_auto.add_argument("--source", default="cli")
    p_auto.add_argument("--json", action="store_true", help=JSON_HELP)
    p_models = sub.add_parser("models", help=models_text, description=models_text, allow_abbrev=False)
    p_models.add_argument("words", nargs="*", help="set | clear | fable on|off")
    p_models.add_argument("--skill", metavar="KEY", help="a skill default (its doer's do and fix calls)")
    p_models.add_argument("--team", metavar="TEAM", help="route, split, plan, file or a preset name")
    p_models.add_argument("--role", metavar="ROLE", help=f"with --team: one of {', '.join(models.ROLE_WORDS)}")
    p_models.add_argument("--stage", metavar="N", help="with --team <preset>: the stage's number")
    p_models.add_argument("--agent", metavar="AGENT", help="claude, chatgpt or cursor")
    p_models.add_argument("--model", metavar="MODEL", help="an alias or full id on the agent's allowlist")
    p_models.add_argument("--effort", metavar="LEVEL", help="one of the agent's effort levels")
    p_models.add_argument("--json", action="store_true", help=JSON_HELP + "; `sr models --json` prints the defaults as JSON")
    connectors_text = ("this Mac's connectors (the connector brief): sr connectors lists them; add <name> <url> "
                       "[--key-name <NAME>] (the key on stdin); tools <name> --allow <tool>=read|write | --off <tool>; "
                       "auto <name> <tool> --pin <arg>=<value>… (Terminal only); remove <name>")
    p_conn = sub.add_parser("connectors", help=connectors_text, description=connectors_text, allow_abbrev=False)
    p_conn.add_argument("words", nargs="*", help="add | tools | auto | remove, and their names")
    p_conn.add_argument("--key-name", dest="key_name", metavar="NAME", help="with add: the name the key goes under in .env")
    p_conn.add_argument("--allow", action="append", default=[], metavar="TOOL=KIND", help="with tools: read or write")
    p_conn.add_argument("--off", action="append", default=[], metavar="TOOL", help="with tools: switch a tool off")
    p_conn.add_argument("--pin", action="append", default=[], metavar="ARG=VALUE", help="with auto: a pinned argument")
    p_conn.add_argument("--run", type=int, metavar="K", help="with write <task>: make waiting write k")
    p_conn.add_argument("--skip", type=int, metavar="K", help="with write <task>: skip waiting write k")
    p_conn.add_argument("--source", default="cli")
    p_conn.add_argument("--json", action="store_true", help=JSON_HELP + "; adds `connectors`, the list")
    p_probe = sub.add_parser("probe", help="one real Codex run that must fail to read .env, list your home folder or write a "
                                           "file; run it after every Codex update, before routing tasks to ChatGPT; then one "
                                           "real Claude run that must web-search and do nothing else (run it after every "
                                           "Claude Code update: Claude's search stays off until it passes)")
    p_probe.add_argument("--json", action="store_true", help=JSON_HELP + "; adds `probe`, what each probe found")
    return parser


def _workers(environ, model, cursor_model=None):
    """The Claude, ChatGPT and Cursor workers main hands on (ChatGPT and Cursor None without a pinned model). With
    SR_INJECT_PLAN_LIMIT set (test-only, build brief 7) the named agent's next call stops on an
    injected plan limit at the worker's process boundary; plan_limit.injected raises InjectRefused
    on the real log, before anything runs. SR_INJECT_FAIL=cursor (brief 32) fails Cursor's next call the same way."""
    agent = environ.get(plan_limit.ENV_NAME)
    hook = plan_limit.injected(agent, DB_PATH, root=ROOT) if agent is not None else None
    claude = functools.partial(claude_worker.run, run=hook(subprocess.run)) if agent == "claude" else claude_worker.run
    cursor = functools.partial(cursor_worker.run, model=cursor_model) if cursor_model else None  # rules v2.28, brief 20
    if environ.get(plan_limit.QUESTIONS_ENV) is not None:  # brief 33.4 (decision 17): refused on the real log
        plan_limit.questions_injected(environ[plan_limit.QUESTIONS_ENV], DB_PATH, root=ROOT)
    failed = environ.get(plan_limit.FAIL_ENV)  # brief 32 (D's step 4): SR_INJECT_FAIL, refused on the real log
    if failed is not None:
        fail = plan_limit.failing(failed, DB_PATH, root=ROOT)
        cursor = functools.partial(cursor_worker.run, model=cursor_model, run=fail(subprocess.run)) if cursor_model else None
    stuck = environ.get(plan_limit.STUCK_ENV)  # lift brief 1, row 2 (the owner's Q3): SR_INJECT_STUCK, scratch log only
    if stuck is not None:
        silent = plan_limit.stuck_hook(stuck, DB_PATH, root=ROOT)(callrun.runner())
        if stuck == "claude":
            claude = functools.partial(claude_worker.run, run=silent)
        elif cursor_model:
            cursor = functools.partial(cursor_worker.run, model=cursor_model, run=silent)
    if not model:
        return claude, None, cursor
    if agent == "chatgpt":
        return claude, functools.partial(chatgpt_worker.run, model=model, run=hook(subprocess.run)), cursor
    return claude, functools.partial(chatgpt_worker.run, model=model), cursor


def _presets_or_none(roster, warn=False, out=print):
    """The checked presets for commands that only read them (`check`, `serve`): None when the
    file can't be used, with a warning when asked, so those commands still run."""
    if roster is None:
        return None
    try:
        return presets.load_presets(roster, tuple(SENDERS), relay.CONTRACTS, roles=relay.ROLES,
                                    verdicts=relay.VERDICTS)
    except presets.PresetsError as e:
        if warn:
            out(f"Warning: {' '.join(e.problems)} Relay tasks can't move on until it is fixed.")
        return None


# `sr relay`'s own flags; any other `--name` on a relay command is a slot flag (the owner's D2, brief 15).
RELAY_FLAGS = ("--list", "--no-wait", "--help", "-h", "--web", "--json")  # --web is refused on relay, not a slot
RELAY_VALUE_FLAGS = ("--file", "--source", "--project", "--chat", "--from", "--idea",
                     "--step", "--model", "--effort", "--playbook",
                     "--connector")  # intake's, never a slot (brief 33.1: --step; 33.3: --model, --effort; lift brief 1, L6:
# --connector, refused as a slot since the connector brief)


def _take_slot_flags(argv):
    """(argv without the slot flags, [(slot, agent or None)]) for a relay command; any other command unchanged.
    `--name agent` and `--name=agent` both count; a bare `--` ends the flags. Intake judges each one, so an
    unknown slot gets its own reason instead of argparse's."""
    argv = list(argv)
    if not argv or argv[0] != "relay":
        return argv, []
    rest, found, i = [argv[0]], [], 1
    while i < len(argv):
        token = argv[i]
        if token == "--":
            rest += argv[i:]
            break
        name = token.split("=", 1)[0]
        if not token.startswith("--") or name in RELAY_FLAGS or name in RELAY_VALUE_FLAGS:
            rest.append(token)
            if name in RELAY_VALUE_FLAGS and "=" not in token and i + 1 < len(argv):
                rest.append(argv[i + 1])
                i += 1
            i += 1
            continue
        if "=" in token:
            value = token.split("=", 1)[1] or None
        elif i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            value = argv[i + 1]
            i += 1
        else:
            value = None
        found.append((name[2:], value))
        i += 1
    return rest, found


def _serve_demo(argv, out):
    """`sr serve --demo [all-up]` (build brief 23, decision 15): the page on the invented sample in demo/, with nothing run,
    started before anything that needs setup (the config, the host check, the billing switches, .env, the log), so a
    fresh clone with its requirements installed shows it on any system. The port: --port, else serve_port, else 8765."""
    args = _parser(None).parse_args(argv)
    port = args.port
    if port is None:
        try:
            port = settings.serve_port()
        except (OSError, ValueError):
            port = page.DEFAULT_PORT
    # Cleanup 2, row 13: `--demo all-up` only when asked, so plain `--demo` stays exactly as it is
    return page.serve_demo(port, out=out, **({"status_name": page.ALL_UP_STATUS} if args.demo == "all-up" else {}))


def _slot_flag_elsewhere(argv):
    """The first slot flag (`--build`) on `sr route`, `sr split` or (brief 33.1) `sr plan`, which take none (rules v2.21);
    else None."""
    if not argv or argv[0] not in ("route", "split", "plan"):
        return None
    names = presets.slot_names()
    for token in argv[1:]:
        if token == "--":
            return None
        if token.startswith("--") and token[2:].split("=", 1)[0] in names:
            return token.split("=", 1)[0]
    return None


def _main(argv, platform, out):
    """The command line, printing through `out`: print, or under --json a Receipt (brief 21), which keeps the prose for
    the JSON's message and asks nothing and waits for nothing, as when output isn't a terminal."""
    json_mode = isinstance(out, receipt.Receipt)
    if argv[:1] == ["serve"] and "--demo" in argv[1:]:  # brief 23 (decision 15): before the roster, host, .env and log
        return _serve_demo(argv, out)
    elsewhere = _slot_flag_elsewhere(argv)
    if elsewhere and argv[0] == "plan":  # brief 33.1 (decision 1): a plan runs redteam's chain as it is filled now
        receipt.mark(out, code="plan_refused", command=True)
        out(f"Refused: a slot flag on sr plan is refused ({elsewhere}): a plan runs redteam's chain as it is filled now. "
            "Nothing was logged or sent.")
        return 2
    if elsewhere:
        receipt.mark(out, code="slot_refused", command=True)
        out(f"Refused: slot flags are for sr relay only ({elsewhere} on sr {argv[0]}). Nothing was logged or sent.")
        return 2
    argv, slot_flags = _take_slot_flags(argv)
    argv, project_notes, notes_problem = _take_project_notes(argv)  # brief 26: the notes are never a flag
    if notes_problem:
        receipt.mark(out, code="usage", command=True)
        out(f"Refused: {notes_problem}. Nothing was changed.")
        return 2
    try:
        roster, roster_error = load_roster(send_paths=tuple(SENDERS)), None
    except RosterError as e:
        roster, roster_error = None, e
    args = _parser(roster, quiet=json_mode).parse_args(argv)
    global COMMANDS_READY, PAGES_READY, SUBAGENTS_READY, PLAYBOOK_FLAGS, CODEX_BUILD_READY, CODEX_JUDGE_READY, SUBAGENTS_FLAG  # lift brief 1, rows 4
    COMMANDS_READY, PAGES_READY, SUBAGENTS_READY = _commands_gate(out), _pages_gate(out), _subagents_gate(out)  # runs until a builder call asks; row 10: the
    CODEX_BUILD_READY = _codex_build_gate(out, roster.model("chatgpt") if roster else None)  # task's --playbook names;
    filecalls.WRITERS = _writes_copy  # lift brief 2, row 4: ChatGPT writes its copy once its build check passed
    CODEX_JUDGE_READY = _codex_judge_gate(out, roster.model("chatgpt") if roster else None)  # row 7: and judges in it
    filecalls.READERS = _reads_copy  # once its read-only check passed
    PLAYBOOK_FLAGS = tuple(getattr(args, "playbook", None) or ())
    SUBAGENTS_FLAG = getattr(args, "subagents_flag", None)  # lift brief 3, row 4
    if args.command not in ("route", "relay", "split") and SUBAGENTS_FLAG is not None:
        receipt.mark(out, code="flag_refused", command=True)
        why = "Auto follows the setting" if args.command == "auto" else "a plan's calls only read"
        out(f"Refused: --subagents is for sr route, relay and split ({why}). Nothing was logged or sent.")
        return 2
    if args.command != "route" and getattr(args, "no_files", False):  # brief 33.2 (decision 5): sr route --project only
        receipt.mark(out, code="flag_refused", command=True)
        out(f"Refused: {NO_FILES_REFUSAL}. Nothing was logged or sent.")
        return 2
    if args.command not in ("route", "relay") and getattr(args, "connector", None):  # the connector brief (row 5)
        receipt.mark(out, code="flag_refused", command=True)
        out(f"Refused: {CONNECTOR_REFUSAL}, never sr {args.command}: a split, a plan and an Auto run take no connector. "
            "Nothing was logged or sent.")
        return 2
    if args.command == "route" and getattr(args, "connector", None) and getattr(args, "answers", None) is not None:
        receipt.mark(out, code="flag_refused", command=True)
        out("Refused: --connector with --answers: the floor row's task goes again as it was, with no connector. "
            "Nothing was logged or sent.")
        return 2
    if args.command not in ("route", "plan") and getattr(args, "web", False):  # brief 33.1: sr plan refuses it itself
        receipt.mark(out, code="flag_refused", command=True)
        out(f"Refused: {WEB_REFUSAL} (sr route --file <path> --web). Nothing was logged or sent.")
        return 2
    if args.command == "split" and args.chat:  # rules v2.27, Memory: as --project
        receipt.mark(out, code="tag_refused", command=True)
        out(SPLIT_CHAT_REFUSAL)
        return 2
    if getattr(args, "chat", None) and getattr(args, "project", None) and args.command != "plan":  # rules v2.27: one tag
        receipt.mark(out, code="tag_refused", command=True)
        out(ONE_TAG_REFUSAL)
        return 2
    if args.command == "split" and getattr(args, "from_task", None):  # brief 33 (decision 8)
        receipt.mark(out, code="flag_refused", command=True)
        out("Refused: --from on sr split is refused: a split builds from no earlier result. Nothing was logged or sent.")
        return 2
    if len(getattr(args, "from_task", None) or []) > 1:  # brief 33 (decision 8): one source per task
        receipt.mark(out, code="usage", command=True)
        out("Refused: --from goes once: a task builds from one earlier result. Nothing was logged or sent.")
        return 2
    if args.command == "split" and getattr(args, "idea", None):  # brief 33 (decision 16)
        receipt.mark(out, code="flag_refused", command=True)
        out("Refused: --idea on sr split is refused: send an idea on Route or a team. Nothing was logged or sent.")
        return 2
    if len(getattr(args, "idea", None) or []) > 1 and args.command != "plan":  # brief 33.1: plan refuses --idea itself
        receipt.mark(out, code="usage", command=True)
        out("Refused: --idea goes once: a task is sent from one idea. Nothing was logged or sent.")
        return 2

    host_problems = safety.check_host(platform)
    if host_problems:
        receipt.mark(out, code="setup", command=True)
        for problem in host_problems:
            out(f"Refused: {problem}")
        out("Nothing was logged or sent.")
        return 2

    global BACKDATE_MINUTES
    BACKDATE_MINUTES = None  # one command's hook: never carried into the next command in the same process
    try:  # the test-only injected limit is refused on the real log before anything runs
        worker, chatgpt, cursor = _workers(os.environ, roster.model("chatgpt") if roster else None,
                                           roster.model("cursor") if roster else None)
        if os.environ.get(plan_limit.OVERDUE_ENV) is not None:  # brief 24 (C8): so is the injected overdue
            BACKDATE_MINUTES = plan_limit.overdue_minutes(os.environ[plan_limit.OVERDUE_ENV], DB_PATH,
                                                          settings.grok_timeout_minutes(), root=ROOT)
            out(f"Test hook: each Grok call this command sends is logged {BACKDATE_MINUTES} minutes early, so the next "
                "check reads it overdue (scratch log).")
    except plan_limit.InjectRefused as e:
        receipt.mark(out, code="setup", command=True)
        out(f"Refused: {e} Nothing was logged or sent.")
        return 2
    # rules v2.28 and brief 22 (decision 7): the sandbox pass and the login, once per command; the canaries first when the
    # installed agent has no pass
    cursor_ready = functools.partial(probes.cursor_ready, PROBE_STATE, model=roster.model("cursor") if roster else None,
                                     folder=DB_PATH.parent / runs.FOLDER_NAME, out=out)
    if os.environ.get(plan_limit.ENV_NAME) is not None:
        out(f"Test hook: the next {os.environ[plan_limit.ENV_NAME]} call stops on an injected plan limit "
              f"(scratch log {DB_PATH}).")
    if os.environ.get(plan_limit.FAIL_ENV) is not None:  # brief 32 (D's step 4)
        out(f"Test hook: the next {os.environ[plan_limit.FAIL_ENV]} call fails (an injected failure; scratch log "
            f"{DB_PATH}).")

    # Only route, relay, resume, serve and probe need the config, so log, show, cancel and check still work if it breaks.
    if args.command in ("route", "relay", "split", "resume", "fallback", "serve", "probe", "plan", "auto") and roster_error:
        receipt.mark(out, code="setup", command=True)
        for problem in roster_error.problems:
            out(f"Refused: {problem}")
        out("Nothing was logged or sent.")
        return 2

    if args.command == "notes":  # brief 30 (decision 8): the router notes; no log, no agent
        return cmd_notes(args.words, text=project_notes, expect=args.expect, as_json=json_mode, piece=args.piece,
                         secrets=_secrets(dotenv_values(ENV_PATH)), out=out)

    if args.command == "connectors" and args.words[:1] == ["write"]:  # row 9: the owner's click on a waiting write
        conn = log.init_db(DB_PATH)
        try:
            return cmd_connectors_write(conn, args.words[1:], run=args.run, skip=args.skip,
                                        secrets=_secrets(dotenv_values(ENV_PATH)), out=out)
        finally:
            conn.close()
    if args.command == "connectors":  # the connector brief (row 4): the local connectors file and the router .env's key
        return connectors.command(args.words, key_name=args.key_name, allow=args.allow, off=args.off, pin=args.pin,
                                  source=args.source, json_mode=json_mode, stdin=sys.stdin, out=out, env_path=ENV_PATH,
                                  run_folder=DB_PATH.parent / runs.FOLDER_NAME)

    if args.command == "models":  # brief 33.3 (decision 3): the local models file; no log, no agent
        return cmd_models(args.words, roster=roster, loaded=_presets_or_none(roster) if roster is not None else None,
                          as_json=json_mode, skill=args.skill, team=args.team, role=args.role, stage=args.stage,
                          agent=args.agent, model=args.model, effort=args.effort, out=out)

    if args.command == "status":  # brief 21: reads only; never a row, never an agent, nothing written
        return cmd_status(roster=roster, as_json=json_mode, out=out)

    if args.command == "serve":  # brief 21, B4: the page reads `sr status --json` and `sr log --json`, nothing else
        port = args.port if args.port is not None else settings.serve_port()  # brief 21: decision 7
        return page.serve(port, out=out,  # brief 22 (decision 8): `sr memory start` at launch when memory is auto
                          start_memory=page.start_memory if settings.memory_mode() == "auto" else None)

    if args.command == "migrate":
        return cmd_migrate(db_path=DB_PATH, backups_dir=BACKUPS_DIR)

    if args.command == "probe":  # runs codex in workspace/; needs no log
        try:
            safety.prepare_workspace()
        except safety.SafeError as e:
            out(f"Refused: {e}. Nothing was run.")
            return 2
        config = dotenv_values(ENV_PATH)
        return cmd_probe(model=roster.model("chatgpt"), config=config, environ=os.environ,
                         home=Path.home(), login=chatgpt_worker.login_status,
                         claude_check=claude_probe.command_check(PROBE_STATE, config=config, env_path=ENV_PATH,
                                                                 home=Path.home(), environ=os.environ),
                         web_files_check=web_files_probe.command_check(PROBE_STATE, config=config, env_path=ENV_PATH,
                                                                       home=Path.home(), environ=os.environ),
                         cursor_check=cursor_probe.command_check(PROBE_STATE, model=roster.model("cursor"), environ=os.environ),
                         files_check=lambda: files_probe.probe(environ=os.environ),  # brief 28: recorded by cmd_probe
                         commands_check=lambda: commands_probe.probe(environ=os.environ),  # lift brief 1, row 4
                         pages_check=lambda: pages_probe.probe(environ=os.environ),  # lift brief 1, row 6
                         subagents_check=lambda: subagents_probe.probe(environ=os.environ),  # lift brief 3, row 3
                         out=out)  # brief 33.1 (decision 23d, brief 32's D5): its receipt, so `--json` carries `probe`

    if args.command == "playbooks":  # lift brief 1, row 10: the owner's playbooks; no log is opened
        return cmd_playbooks(args.words, set_value=args.set_value, clear=args.clear,
                             secrets=_secrets(dotenv_values(ENV_PATH)), out=out)

    if args.command == "subagents":  # lift brief 3, row 4: the switch and the limit; no log is opened
        return cmd_subagents(args.words, max_value=args.max_value, out=out)

    if args.command == "commands":  # lift brief 1, row 4: the sites builders' commands may reach; no log is opened
        return cmd_commands(args.words, add=args.add, remove=args.remove, out=out)

    if args.command == "memory":  # rules v2.27: the store is the owner's to start and stop; no log is opened for it
        return cmd_memory(args.words, request=requests.request, environ=os.environ, home=Path.home(),
                          popen=subprocess.Popen, sleep=time.sleep, clock=time.monotonic, kill=os.kill, db_path=DB_PATH,
                          secrets=_secrets(dotenv_values(ENV_PATH)), ask=input if _can_ask() and not json_mode else None,
                          yes=args.yes, out=out)  # brief 27: memory takes --json, so its lines go through the receipt

    loaded = None
    # Cleanup 1 (2.0): `auto --on` too, whose steps run teams; never --off or --status, so a bad file can't take the Stop away
    if args.command in ("relay", "resume", "fallback", "plan") or (args.command == "auto" and args.on):  # the presets
        # are checked before anything is logged
        try:
            loaded = presets.load_presets(roster, tuple(SENDERS), relay.CONTRACTS, roles=relay.ROLES,
                                          verdicts=relay.VERDICTS)
        except presets.PresetsError as e:
            receipt.mark(out, code="bad_preset", command=True)
            for problem in e.problems:
                out(f"Refused: {problem}")
            out("Nothing was logged or sent.")
            return 2
    if args.command == "check" and roster is not None:  # an open relay task needs its preset to go on
        loaded = _presets_or_none(roster, warn=True, out=out)
    if args.command == "split" and roster is not None:  # brief 29: the piece menu and each team piece's preset
        loaded = _presets_or_none(roster)

    runs_agents = (args.command in ("route", "split", "check", "resume", "fallback", "pick", "cancel", "plan", "auto")  # brief
                   or (args.command == "ideas" and args.suggest)  # brief 33.4 (decisions 10 and 11): one Claude call
                   or (args.command == "relay" and not args.list))  # 29: a pick or a cancel of a piece goes on with its
    # split; brief 33.2 (decision 17, 34's E1): auto's steps keep their answer files too
    if runs_agents:  # all may run Claude in workspace/
        try:
            safety.prepare_workspace()
        except safety.SafeError as e:
            receipt.mark(out, code="setup", command=True)
            out(f"Refused: {e}. Nothing was logged or sent.")
            return 2

    try:  # brief 21: a JSON read opens the log read-only and never makes one
        conn = log.open_read_only(DB_PATH) if json_mode and args.command in JSON_READS else log.init_db(DB_PATH)
    except log.VersionError as e:
        receipt.mark(out, code="setup", command=True)
        out(f"Refused: {e}")
        return 2
    try:
        config = dotenv_values(ENV_PATH)
        gate = _gate(roster, config) if roster is not None else None  # brief 24 (decision 1): this command's checks
        codex = _codex_gate(config, out, roster.model("chatgpt") if roster else None)  # brief 24 (decision 10)
        if runs_agents:  # brief 21, C1 (rules v2.30, Round outputs): each call's output kept as its own file
            log.ROUND_WRITER = rounds.writer(secrets=safety.env_secrets(config), out=out, loaded=loaded)
        runs.FOLDER = DB_PATH.parent / runs.FOLDER_NAME  # brief 22: the run folder beside the log
        store = memory.client(requests.request)  # rules v2.27: the memory store, on the loopback address, no key
        if runs_agents:  # brief 22 (decision 8): memory starts on its own when a tagged task finds it down
            store = memory_auto.wrap(store, conn=conn, secrets=_secrets(config), out=out,
                                     folder=DB_PATH.parent / runs.FOLDER_NAME,
                                     start=memory_auto.starter(environ=os.environ, home=Path.home()))
        if args.command == "route":
            return cmd_route(
                " ".join(args.task), conn=conn, config=config, roster=roster, environ=os.environ,
                settings_paths=CLAUDE_SETTINGS,
                label=functools.partial(jev.label, roster=roster, api_key=config.get("JEV_API_KEY")),
                ask=input if _can_ask() and not json_mode else None, post=requests.post,
                worker=worker, chatgpt=chatgpt, codex_login=chatgpt_worker.login_status,
                cursor=cursor, cursor_ready=cursor_ready,
                fetch=inbox.fetch_issues, close=inbox.close_issue,
                sleep=time.sleep, clock=time.monotonic,
                wait=not args.no_wait and _stdout_is_terminal() and not json_mode, source=args.source,
                files=args.file, frames=media.extract_frames,
                drop_folder=drop.folder(), ask_attach=input if _can_ask() and not json_mode else None, convert=drop.convert_heic,
                pages=media.extract_pages, claude_ready=_claude_gate(config, out), hindsight=store, web=args.web,
                project=args.project, chat=args.chat, skill=args.skill, answers=args.answers, available=gate,
                chatgpt_ready=codex, files_ready=_files_gate(out), from_ref=(args.from_task or [None])[0],
                idea_ref=(args.idea or [None])[0], step_ref=args.step, model_flags=args.model or (),
                effort_flags=args.effort or (), no_files=args.no_files, out=out,  # brief 33.2 (decision 5)
                connector_names=tuple(args.connector or ()),  # the connector brief (row 5)
            )
        if args.command == "relay":
            if args.list:
                return cmd_relay_list(loaded=loaded, out=out)
            return cmd_relay(
                args.preset, " ".join(args.task), conn=conn, config=config, roster=roster, loaded=loaded,
                environ=os.environ, settings_paths=CLAUDE_SETTINGS, post=requests.post, worker=worker,
                chatgpt=chatgpt, codex_login=chatgpt_worker.login_status, cursor=cursor, cursor_ready=cursor_ready,
                fetch=inbox.fetch_issues, close=inbox.close_issue, sleep=time.sleep, clock=time.monotonic,
                wait=not args.no_wait and _stdout_is_terminal() and not json_mode, source=args.source, files=args.file, slots=slot_flags,
                claude_ready=_claude_gate(config, out), hindsight=store, project=args.project, chat=args.chat,
                available=gate, chatgpt_ready=codex, files_ready=_files_gate(out), from_ref=(args.from_task or [None])[0],
                idea_ref=(args.idea or [None])[0], step_ref=args.step, model_flags=args.model or (),
                effort_flags=args.effort or (), out=out, connector_names=tuple(args.connector or ()),
            )
        if args.command == "split":
            common = dict(conn=conn, config=config, roster=roster, environ=os.environ, settings_paths=CLAUDE_SETTINGS,
                          label=functools.partial(jev.label, roster=roster, api_key=config.get("JEV_API_KEY")),
                          ask=input if _can_ask() and not json_mode else None, post=requests.post, worker=worker, chatgpt=chatgpt,
                          codex_login=chatgpt_worker.login_status, fetch=inbox.fetch_issues, close=inbox.close_issue,
                          sleep=time.sleep, clock=time.monotonic, wait=not args.no_wait and _stdout_is_terminal() and not json_mode,
                          claude_ready=_claude_gate(config, out), hindsight=store, available=gate,
                          chatgpt_ready=codex, loaded=loaded, cursor=cursor, cursor_ready=cursor_ready,
                          out=out)  # brief 29: the teams' presets; brief 29.1 (D6): Cursor's worker for a piece's slot
            if args.edit is not None or args.piece is not None or args.team is not None or args.slot:  # brief 29 (8)
                if (args.edit is None or args.piece is None or args.go is not None or args.skip is not None
                        or args.answer is not None or args.skill or args.file or args.preset or args.project):
                    receipt.mark(out, code="usage", command=True)
                    out("Refused: sr split --edit <n> --piece <k> [--team <team>] [-- <text>] changes one piece of a "
                        "plan that waits, and takes nothing else. Nothing was logged or sent.")
                    return 2
                return cmd_split_edit([args.edit], piece=args.piece, team=args.team, slots=args.slot,
                                      text=" ".join(args.task) if args.task else None, **common)
            if (args.answer is not None or args.skill) and args.go is None:  # brief 22 (decision 9)
                receipt.mark(out, code="usage", command=True)
                out("Refused: --answer and --skill go with sr split --go <n>. Nothing was logged or sent.")
                return 2
            if args.go is not None or args.skip is not None:
                if args.task or args.file or args.preset or (args.go is not None and args.skip is not None):
                    receipt.mark(out, code="usage", command=True)
                    out("Refused: `sr split --go <n>` and `sr split --skip <piece>` take one number only. "
                        "Nothing was logged or sent.")
                    return 2
                if args.skip is not None:
                    return cmd_split_skip([args.skip], **common)
                return cmd_split_go([args.go], answer=args.answer, skills=args.skill, **common)
            return cmd_split(" ".join(args.task), source=args.source, files=args.file, preset=args.preset,
                             project=args.project, files_ready=_files_gate(out), model_flags=args.model or (),
                             effort_flags=args.effort or (), **common)  # brief 29 (decision 12); brief 33.3: the flags
        if args.command == "plan" and args.stop_here is not None:  # brief 34 (decision 6): a step's stop-here mark
            return cmd_plan_stop_here(args.stop_here, args.task, conn=conn, out=out)
        if args.command == "auto":  # brief 34: the run
            return cmd_auto(
                args.words, conn=conn, config=config, roster=roster, loaded=loaded, environ=os.environ,
                settings_paths=CLAUDE_SETTINGS,
                label=functools.partial(jev.label, roster=roster, api_key=config.get("JEV_API_KEY")), post=requests.post,
                worker=worker, chatgpt=chatgpt, codex_login=chatgpt_worker.login_status, cursor=cursor,
                cursor_ready=cursor_ready, fetch=inbox.fetch_issues, close=inbox.close_issue, sleep=time.sleep,
                clock=time.monotonic, claude_ready=_claude_gate(config, out), hindsight=store, available=gate,
                chatgpt_ready=codex, files_ready=_files_gate(out), on=args.on, off=args.off, status=args.status,
                dry_run=args.dry_run, source=args.source, out=out,
                night_flags={k: getattr(args, k) for k in night_mod.FLAGS}, usage=args.usage, text=project_notes,
                evening=args.evening, night_tool=("resume_step" if args.resume_step is not None else
                                                  next((t for t in NIGHT_TOOL_FLAGS if getattr(args, t)), None)),
                path=args.path, offset=args.offset, step=args.step, expect=args.expect, delete=args.delete,
                field=args.field, resume_k=args.resume_step,
            )
        if args.command == "plan" and (args.answer is not None or args.pick or args.other or args.best_guess
                                       or args.by):  # brief 33.4; MCP brief 2: --by
            if args.answer is None or args.task or args.project is not None:
                receipt.mark(out, code="usage")
                out("Refused: sr plan --answer <task> [--pick <k>=<letter>]… [--other <k>=<your words>]…, or sr plan --answer "
                    "<task> --best-guess. Nothing was changed.")
                return 2
            return cmd_plan_answer(
                args.answer, conn=conn, config=config, roster=roster, loaded=loaded, environ=os.environ,
                settings_paths=CLAUDE_SETTINGS, post=requests.post, worker=worker, chatgpt=chatgpt,
                codex_login=chatgpt_worker.login_status, cursor=cursor, cursor_ready=cursor_ready,
                fetch=inbox.fetch_issues, close=inbox.close_issue, sleep=time.sleep, clock=time.monotonic,
                wait=not args.no_wait and _stdout_is_terminal() and not json_mode, hindsight=store, available=gate,
                chatgpt_ready=codex, claude_ready=_claude_gate(config, out), picks=args.pick or (), others=args.other or (),
                best_guess=args.best_guess, by=args.by or (), out=out)
        if args.command == "plan":  # brief 33.1: Plan, a team on a project only, and its edits before the approval
            if args.edit is not None or args.step is not None or args.team is not None or args.text or args.done_when \
                    or args.up or args.down or args.drop:
                return cmd_plan_edit(args, conn=conn, config=config, roster=roster, loaded=loaded, available=gate,
                                     out=out)
            return cmd_plan(
                " ".join(args.task), conn=conn, config=config, roster=roster, loaded=loaded, environ=os.environ,
                settings_paths=CLAUDE_SETTINGS, post=requests.post, worker=worker, chatgpt=chatgpt,
                codex_login=chatgpt_worker.login_status, cursor=cursor, cursor_ready=cursor_ready,
                fetch=inbox.fetch_issues, close=inbox.close_issue, sleep=time.sleep, clock=time.monotonic,
                wait=not args.no_wait and _stdout_is_terminal() and not json_mode, source=args.source,
                project=args.project, from_ref=(args.from_task or [None])[0], hindsight=store, available=gate,
                chatgpt_ready=codex, files_ready=_files_gate(out), claude_ready=_claude_gate(config, out),
                idea_ref=(args.idea or [None])[0], chat=args.chat, files=args.file, web=args.web,
                model_flags=args.model or (), effort_flags=args.effort or (),
                inject_questions=os.environ.get(plan_limit.QUESTIONS_ENV) is not None, out=out,  # brief 33.4 (decision 17)
            )
        if args.command == "resume":
            return cmd_resume(
                args.words, conn=conn, config=config, roster=roster, loaded=loaded, environ=os.environ,
                settings_paths=CLAUDE_SETTINGS, post=requests.post, worker=worker, chatgpt=chatgpt,
                codex_login=chatgpt_worker.login_status, fetch=inbox.fetch_issues, close=inbox.close_issue,
                sleep=time.sleep, clock=time.monotonic, wait=not args.no_wait and _stdout_is_terminal() and not json_mode,
                claude_ready=_claude_gate(config, out), hindsight=store, cursor=cursor, cursor_ready=cursor_ready,
                available=gate, chatgpt_ready=codex, out=out,
            )
        if args.command == "fallback":
            return cmd_fallback(
                args.words, conn=conn, config=config, roster=roster, loaded=loaded, environ=os.environ,
                settings_paths=CLAUDE_SETTINGS, post=requests.post, worker=worker, chatgpt=chatgpt,
                codex_login=chatgpt_worker.login_status, fetch=inbox.fetch_issues, close=inbox.close_issue,
                sleep=time.sleep, clock=time.monotonic, wait=not args.no_wait and _stdout_is_terminal() and not json_mode,
                claude_ready=_claude_gate(config, out), hindsight=store, available=gate, chatgpt_ready=codex, out=out,
            )
        if args.command == "check":
            if json_mode:  # brief 21: what became of each task open before the check
                out.open_before = _open_task_ids(conn)
            return cmd_check(conn=conn, config=config, environ=os.environ, settings_paths=CLAUDE_SETTINGS,
                             post=requests.post, worker=worker, chatgpt=chatgpt,
                             codex_login=chatgpt_worker.login_status, cursor=cursor, cursor_ready=cursor_ready,
                             fetch=inbox.fetch_issues, close=inbox.close_issue, presets=loaded, roster=roster,
                             claude_ready=_claude_gate(config, out), hindsight=store, available=gate,
                             chatgpt_ready=codex, out=out)
        if args.command == "log":
            return cmd_log(conn=conn, limit=args.limit, chat=args.chat, project=args.project, search=args.search,
                           before=args.before, as_json=json_mode, live=roster.live if roster else None,
                           loaded=_presets_or_none(roster), out=out)
        if args.command == "show":
            return cmd_show(conn=conn, words=args.words, secrets=_secrets(config), history=args.history, stages=args.stages,
                            pieces=args.pieces, handoff=args.handoff, memory=args.memory, notes_flag=args.notes,
                            roster=roster, presets=_presets_or_none(roster), as_json=json_mode, config=config, out=out)
        going_on = functools.partial(_going_on, conn=conn, config=config, roster=roster, worker=worker, chatgpt=chatgpt,
                                     store=store, gate=gate, codex=codex, cursor=cursor, cursor_ready=cursor_ready,
                                     out=out)  # brief 29 (decision 11); brief 29.1 (D6)
        if args.command == "cancel":
            return cmd_cancel(conn=conn, words=args.words, kill=os.kill, sleep=time.sleep, clock=time.monotonic,
                              go_on=going_on, out=out)
        if args.command in ("land", "undo", "discard"):  # brief 28: the router's own commits in a project; nothing is sent
            return cmd_land(args.words, conn=conn, config=config, verb=args.command, out=out,
                            anyway=bool(getattr(args, "anyway", False)), hindsight=store,
                            before_step=getattr(args, "before_step", None), usage=bool(getattr(args, "usage", False)),
                            text=project_notes)
        if args.command == "project":  # rules v2.25: the registry and the handoff file; nothing is sent
            return cmd_project(args.words, conn=conn, as_json=json_mode, out=out, notes=project_notes,
                               dry_run=args.dry_run, secrets=_secrets(config), clear=args.clear, files=args.file or (),
                               save=args.save, expect=args.expect, task=args.task, path=args.path,  # brief 30
                               status=args.status, set_name=args.set_name, remove_name=args.remove_name,
                               json_mode=json_mode)  # brief 31
        if args.command == "chat":  # rules v2.27: from the log, no Hindsight call
            return cmd_chat(args.words, conn=conn, as_json=json_mode, out=out)
        if args.command == "ideas" and args.suggest:  # brief 33.4 (decision 13)
            if args.add or args.dismiss is not None or args.source is not None:
                receipt.mark(out, code="usage")
                out("Refused: --suggest goes alone: sr ideas <project> --suggest. Nothing was logged or sent.")
                return 2
            return cmd_suggest(args.words, conn=conn, config=config, roster=roster, environ=os.environ,
                               settings_paths=CLAUDE_SETTINGS, worker=worker, available=gate, hindsight=store, out=out)
        if args.command == "ideas":  # brief 33 (decisions 14 to 16): a project's Ideas list, in the log
            return cmd_ideas(args.words, conn=conn, add=args.add, source=args.source, dismiss=args.dismiss,
                             text=project_notes, secrets=_secrets(config), out=out)
        if args.command == "forget":  # brief 30 (decision 15): Forget and Remember again; the log keeps the task
            return cmd_forget(args.words, conn=conn, undo=args.undo, secrets=_secrets(config), client=store, out=out)
        if args.command == "pick":  # sends nothing itself; on a piece the split goes on (brief 29, decision 11)
            return cmd_pick(args.words, conn=conn, loaded=_presets_or_none(roster), secrets=_secrets(config), hindsight=store,
                            go_on=going_on, out=out)
    finally:
        log.ROUND_WRITER = None
        runs.FOLDER = None
        conn.close()
    return 1



def _going_on(row, *, conn, config, roster, worker, chatgpt, store, gate, codex, out, cursor=None, cursor_ready=None):
    """Brief 29 (decision 11): the split goes on after `sr pick` or `sr cancel` ended a piece, with this command's own
    agents, gate and checks, as `sr split --go` would run it."""
    if roster is None:
        return None
    deps = _split_deps(config, roster, label=functools.partial(jev.label, roster=roster, api_key=config.get("JEV_API_KEY")),
                       ask=None, post=requests.post, worker=worker, chatgpt=chatgpt,
                       codex_login=chatgpt_worker.login_status, fetch=inbox.fetch_issues, close=inbox.close_issue,
                       sleep=time.sleep, clock=time.monotonic, wait=False, claude_ready=_claude_gate(config, out),
                       hindsight=store, available=gate, chatgpt_ready=codex, loaded=_presets_or_none(roster),
                       cursor=cursor, cursor_ready=cursor_ready)
    return _go_on(conn, row, deps, _secrets(config), out, environ=os.environ, settings_paths=CLAUDE_SETTINGS)


# ---------- --json (build brief 21, rules v2.30: Router for the interface) ----------

ENVELOPE_STDOUT = (0, 3, 4, 5)  # the action happened, or the task came back: stdout; refused, failed, stopped: stderr


def _json_requested(argv):
    """`--json` before any bare `--` on a command that takes it."""
    head = argv[:argv.index("--")] if "--" in argv else argv
    return bool(argv) and argv[0] in JSON_COMMANDS and "--json" in head[1:]


def _read_log():
    """The log opened read-only, or None (no file yet, or not a current-version log): the JSON never writes."""
    try:
        conn = log._read_only(DB_PATH)
    except sqlite3.Error:
        return None
    try:
        if log._version(conn) == log.VERSION:
            return conn
    except sqlite3.Error:
        pass
    conn.close()
    return None


def _task_state(conn, row):
    """state.of for one row, with what it needs from around it (jsonview.state_of)."""
    return jsonview.state_of(conn, row)


def _open_task_ids(conn):
    """The tasks that have not ended (state.of gives no outcome), oldest first."""
    rows = conn.execute("SELECT rowid AS n, * FROM tasks WHERE status IN ('queued', 'sent', 'returned') ORDER BY rowid")
    return [r["task_id"] for r in rows if not _task_state(conn, r).ended]


def _task_brief(conn, row):
    found = _task_state(conn, row)
    return {"task_id": row["task_id"], "n": row["n"], "status": row["status"], "waiting_on": found.waiting_on,
            "outcome": found.outcome, "reason_code": row["reason_code"]}


def _envelope(out, code):
    """The one object an action answers with: the task it acted on as the log has it now (its state computed, never
    stored), the reason_code it marked or the row's, the exit code and the prose. `sr check` adds `tasks`."""
    found = {"task_id": None, "n": None, "status": None, "waiting_on": None, "outcome": None, "reason_code": out.code,
             "exit": code, "message": out.message}
    conn = _read_log()
    if conn is not None:
        try:
            row = log.get_task(conn, out.task_id) if out.task_id else None
            if row is not None:
                brief = _task_brief(conn, row)
                found.update(brief, reason_code=out.code or brief["reason_code"])
            if out.multi:
                ids_ = list(dict.fromkeys(list(getattr(out, "open_before", [])) + _open_task_ids(conn)))
                found["tasks"] = [_task_brief(conn, log.get_task(conn, t)) for t in ids_ if log.get_task(conn, t)]
        finally:
            conn.close()
    elif out.multi:
        found["tasks"] = []
    if code == 0:
        found.update(out.extra)  # brief 26: a new project's `project`, after the envelope's own keys
    found.update(getattr(out, "extra_any", {}))  # brief 30 (A2): `sr probe --json`'s `probe`, whatever the exit
    return found


def _emit_json(out, code):
    """Print the read command's document, or the envelope, through the redactor with every `.env` value: on stdout when
    the action happened or the task came back, else on stderr in the same shape."""
    secrets = safety.env_secrets(dotenv_values(ENV_PATH) or {})
    if out.document is not None and code == 0:
        print(jsonview.dumps(out.document, secrets))
        return
    print(jsonview.dumps(_envelope(out, code), secrets), file=sys.stdout if code in ENVELOPE_STDOUT else sys.stderr)


def _printer():
    """Build brief 22 (decision 10): the prose, line by line, through the redactor with every `.env` value of 8
    characters or more, so no line can show one whichever code printed it."""
    secrets = safety.env_secrets(dotenv_values(ENV_PATH) or {})

    def out(*args, **kwargs):
        print(*(safety.redact(a, secrets) for a in args), **kwargs)
    return out


def main(argv=None, platform=sys.platform):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["mcp"]:  # MCP brief 1, row 3: before the roster, the host checks, .env and the log, none of which
        from router import mcp_server  # it reads; stdout is the protocol's alone, so nothing here prints
        return mcp_server.main(argv[1:])
    if not _json_requested(argv):
        # brief 23 (hard limit): `sr serve` never reads .env; its lines are its own, and every command it runs redacts its own
        return _main(argv, platform, print if argv[:1] == ["serve"] else _printer())
    out = receipt.Receipt(multi=argv[0] == "check")
    try:
        code = _main(argv, platform, out)
    except _ParseExit as e:  # an argparse error, or --help: its text is the message
        code = e.status
        out.lines += e.text.rstrip("\n").splitlines()
        if code:
            receipt.mark(out, code="usage", command=True)
    except KeyboardInterrupt:
        code = 130
        receipt.mark(out, code="interrupted", command=True)
    except Exception as e:  # unexpected: its type name only, never its text, which could quote anything
        code = 1
        out.lines, out.code = [f"unexpected error: {type(e).__name__}"], "internal_error"
    if code == 130:
        receipt.mark(out, code="interrupted", command=True)
    _emit_json(out, code)
    return code

if __name__ == "__main__":
    sys.exit(main())
