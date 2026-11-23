"""What an action's JSON needs from inside the command (rules v2.30, Router for the interface: every action takes
`--json`; build brief 21). With `--json`, main hands the command a Receipt as its `out`: it keeps every prose line the
command prints (the JSON's `message`, so the words are the ones `sr` prints today) and what the command marks: the task
it acted on and the reason_code of a refusal or a return. Without `--json` the command's `out` is print, which has no
`mark`, so `mark()` does nothing and the prose is printed as it always was."""

# Every reason_code a refusal or a return may carry in the JSON (the brief 21 inventory). A return's code is also
# stored on the row (log.RETURN_CODES); a refusal writes no row, so its code lives in the JSON only.
REFUSAL_CODES = (
    "billing_switch", "setup", "not_live", "bad_task", "override_refused", "tag_refused", "project_unknown",
    "project_busy", "handoff_unreadable", "project_refused", "bad_name", "probe_failed", "signed_out", "not_configured",
    "bad_file", "files_to_agent", "flag_refused", "bad_preset", "slot_refused", "too_long", "usage", "unknown_task",
    "ambiguous_task", "wrong_state", "already_used", "not_resumable", "no_fallback", "memory_down", "inbox_unreadable",
    "state_changed", "stuck", "interrupted", "internal_error",
    "needs_label",  # brief 22 (decision 9): `sr split --go --answer y` with a piece Jev left under the floor and no --skill
    "unreachable",  # brief 24 (decision 1): an agent the task needs whose online check did not answer
    "project_partial",  # brief 26 (decision 7): `sr project new` stopped after the folder was made; what exists is named
    "memory_off",  # brief 27 (decision 8): `sr memory start` or `rebuild` while memory is off; `sr memory on` turns it on
    "land_refused",  # brief 28: land, undo or discard refused (a conflict, a key-scan hit); nothing written
    # brief 30: the router notes (invalid, or holding a key or a .env value; changed since `--expect`'s hash) and Forget on
    # a task memory never held (untagged, or a piece)
    "notes_invalid", "notes_key", "notes_changed", "nothing_stored",
    # brief 33 (decisions 8, 15 and 16): a --from source that can't be built from; an idea's text, --idea or --dismiss
    # refused; a project at ideas_max open ideas
    "bad_from", "bad_idea", "ideas_full", "bad_answers", "suggest_refused",
    # brief 33.1 (decisions 1 and 12): `sr plan` refused at intake; a step (`--step`) that isn't the current plan's next
    "plan_refused", "bad_step",
    # brief 33.3 (decisions 4 and 5): a --model or --effort the task can't take, or an sr models set the files refuse
    "bad_model",
    # brief 34 (decisions 1 and 7): `sr auto --on` refused with nothing written; a run stopped at its budget
    "auto_refused", "budget",
    # the connector brief (rows 4, 5 and 9): a bad name or URL, a server never_connect matches or a tool it won't run, a
    # server that didn't answer, a key refused; and the plan call's contract still missing after its re-ask
    "bad_connector", "connector_refused", "connector_down", "bad_key", "contract_miss",
    # lift brief 1 (rows 4, 9 and 10): a site `sr commands domains` won't put on the list; a project's CLAUDE.md or
    # AGENTS.md holding a key; a playbook Add, Remove or a task's --playbook refused
    "bad_domain", "instructions_refused", "playbook_refused",
    # MCP brief 3 (rows 6 to 9): the night tools' and the doors' refusals (night.door_refusal's in section 3.2's order,
    # then each tool's own), each with nothing changed but a tier-4 finding, which closes the night
    "other_project", "no_night", "night_closed", "no_door", "wrong_step", "allowance_spent", "attempts_spent",
    "resumed_once", "stale", "no_change", "bad_path", "bad_text", "tier_4", "bad_tests", "bad_reason", "tier_too_high",
    "no_checker", "context_refused", "check_failed", "resume_refused",
)


class Receipt:
    """`out` for one `--json` command. `multi` (sr check, which moves every open task): only a mark made with
    `command=True` counts, since the deeper marks are about one of the tasks it moved, not about the command."""

    def __init__(self, multi=False):
        self.lines, self.task_id, self.code, self.multi = [], None, None, multi
        self.document = None  # a read command's own JSON document (deliver), printed in place of the envelope
        self.extra = {}  # brief 26: keys added after the envelope's own (a new project's `project`)
        self.extra_any = {}  # brief 30 (A2): keys added whatever the exit (`sr probe --json`'s `probe`)

    def __call__(self, line=""):
        self.lines.append(str(line))

    def mark(self, *, task_id=None, code=None, command=False):
        if self.multi and not command:
            return
        if task_id is not None and self.task_id is None:
            self.task_id = task_id
        if code is not None and self.code is None:
            self.code = code

    @property
    def message(self):
        return "\n".join(self.lines)


def mark(out, *, task_id=None, code=None, command=False):
    """Tell a Receipt which task the command acted on, or why it refused or returned; nothing without one. The first
    mark of each kind wins: a command marks where it decides, and an outer site never overrides an inner one."""
    marker = getattr(out, "mark", None)
    if marker is not None:
        marker(task_id=task_id, code=code, command=command)


def attach(out, *, always=False, **keys):
    """Brief 26 (decision 11): keys the envelope carries after its own eight, such as `project` on a successful
    `sr project new`. `always` (brief 30, A2): carried on a failed or refused run too (`sr probe --json`: what a failed
    check found). Nothing without a Receipt."""
    if isinstance(out, Receipt):
        out.extra.update(keys)  # every key attached, whatever the exit (what the code read in process)
        if always:
            out.extra_any.update(keys)


def deliver(out, document):
    """A read command's JSON document (`sr project list --json`, `sr status --json`, ...): main prints it in place of the
    action envelope. Nothing without a Receipt."""
    if isinstance(out, Receipt):
        out.document = document
