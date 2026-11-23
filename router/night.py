"""MCP brief 3 (nights), section 3.1: a night run's record, `tasks.auto`'s `night`, made by `sr auto --on` with the
owner's numbers (`--budget`, `--allowance`, `--attempts`, `--tiers`, all or none, and an optional `--usage -- '<words>'`).
Only a night record opens one of a run's two doors (rows 6 to 8). Pure, as auto.py's parts are: the record changes only
through the night commands, under the run's lock, never by a page or a model writing JSON."""
import copy as _copy
import math

from router import safety

FLAGS = ("budget", "allowance", "attempts", "tiers")
ATTEMPTS = (1, 5)          # fix attempts per step, held in code
ATTEMPTS_DEFAULT = 2
TIERS = (1, 3)             # the highest tier the Commander may fix tonight; 4 is never a value (A1: narrow, never widen)
TIERS_DEFAULT = 3
USAGE_MAX = 80             # the owner's own /usage reading, as his words
REFUSED = "night_refused"  # a door's refusal (section 3.2)


class NightError(ValueError):
    """A night flag the router refuses, with nothing written: why, and the code (`usage`)."""

    def __init__(self, message, code="usage"):
        super().__init__(message)
        self.code = code


def suggested_allowance(steps):
    """Row 4: the fix checks suggested for a night of `steps` covered steps, `2 × ceil(steps / 4)` calls."""
    return 2 * math.ceil(max(0, int(steps)) / 4)


def allowance_words(calls, attempts=None):
    """"12 calls, about 6 fix attempts": an attempt is a check and, most often, one re-check."""
    about = max(0, int(calls)) // 2
    return f"{calls} call{'' if calls == 1 else 's'}, about {about} fix attempt{'' if about == 1 else 's'}"


def suggestions(budget, steps):
    """The dry run's `suggested`: the router's own numbers beside which the owner says his."""
    return {"budget": int(budget), "allowance": suggested_allowance(steps), "attempts": ATTEMPTS_DEFAULT,
            "tiers": TIERS_DEFAULT}


def _whole(name, value, low=None, high=None):
    if not isinstance(value, int) or isinstance(value, bool):
        raise NightError(f"--{name} takes a whole number")
    if (low is not None and value < low) or (high is not None and value > high):
        span = f"{low} to {high}" if high is not None else f"at least {low}"
        raise NightError(f"--{name} is {span}, not {value}")
    return value


def numbers(given, *, usage=None, secrets=()):
    """The night flags checked: all four or none (None), each in its range, the usage words one line of at most 80
    characters with no key shape or `.env` value. Raises NightError (nothing written)."""
    given = {k: given.get(k) for k in FLAGS}
    if all(v is None for v in given.values()):
        if usage is not None:
            raise NightError("--usage goes with the night flags (--budget, --allowance, --attempts and --tiers)")
        return None
    missing = [k for k, v in given.items() if v is None]
    if missing:
        raise NightError("the night flags go all or none: " + ", ".join(f"--{k}" for k in missing) + " missing")
    _whole("budget", given["budget"], 1)
    _whole("allowance", given["allowance"], 0)
    _whole("attempts", given["attempts"], *ATTEMPTS)
    _whole("tiers", given["tiers"], *TIERS)
    return {**given, "usage": usage_words(usage, secrets=secrets)}


def usage_words(text, *, secrets=()):
    """The owner's /usage reading as his words: None, or one line of at most 80 characters; never a key or a `.env`
    value (refused by kind, never echoed)."""
    if text is None:
        return None
    if not isinstance(text, str) or "\n" in text or "\r" in text or "\x00" in text:
        raise NightError("--usage takes one line of words")
    if len(text) > USAGE_MAX:
        raise NightError(f"--usage takes at most {USAGE_MAX} characters, not {len(text)}")
    if safety.redact(text, secrets) != text or safety.key_like(text) is not None:
        raise NightError("--usage holds a key or a value from .env")
    return text


def new_night(flags, suggested):
    """A night record at its first `--on`: the owner's numbers, the router's suggestions beside them, nothing used."""
    return {"allowance": flags["allowance"], "attempts": flags["attempts"], "tiers": flags["tiers"], "used": 0,
            "suggested": dict(suggested), "usage_before": flags.get("usage"), "usage_after": None,
            "fixes": [], "overrides": {"steps": {}, "tests": None}, "resumed": [], "closed": None}


def renewed(night, flags, suggested):
    """A night record at a later `--on` with the flags: the new numbers, the suggestions now; the night's fixes, used
    count, overrides and resumes kept; a closed night opened again (section 3.2: his next `auto_on` clears it); the first
    `/usage` reading kept unless the owner gives one now."""
    found = _copy.deepcopy(night or {})
    found.update({"allowance": flags["allowance"], "attempts": flags["attempts"], "tiers": flags["tiers"],
                  "suggested": dict(suggested), "closed": None})
    if flags.get("usage") is not None:
        found["usage_before"] = flags["usage"]
    for key, empty in (("used", 0), ("fixes", []), ("overrides", {"steps": {}, "tests": None}), ("resumed", []),
                       ("usage_after", None)):
        found.setdefault(key, empty)
    return found


def of(record):
    """A run record's night, or None (a run turned on from the page, or from Terminal without the flags)."""
    found = (record or {}).get("night")
    return found if isinstance(found, dict) else None


def left(night):
    """The fix checks left tonight."""
    return max(0, int((night or {}).get("allowance") or 0) - int((night or {}).get("used") or 0))


# ---------- the doors (section 3.2): what each refuses, in order ----------

NO_DOOR = ("budget", "blocked", "need", "stop_here", "spec_changed", "off", "cancelled", "unchecked", "label", "credits",
           "unavailable", "refused", "copy", "fix_failed")
FIX_TOOLS = ("fix_write", "fix_step", "fix_tests", "fix_check")
RESUME_TOOL = "resume_step"
PROCESS_ENDED = "the process ended"  # the words `sr check` puts on a run whose process ended (stop `stopped`)
FIELDS = ("text", "done_when")
LIMITS = {"text": 400, "done_when": 300}  # a step's line, as the plan's contract holds it (plan.MAX_STEP_CHARS and done)


def door_of(stop):
    """The door a stop may open: `fix` (a step that failed twice), `resume` (a stuck call, a sub-agent limit, a process
    that ended) or None."""
    stop = stop or {}
    code = stop.get("code")
    if code == "failed":
        return "fix"
    if code in ("stuck", "subagent_limit") or (code == "stopped" and PROCESS_ENDED in str(stop.get("why") or "")):
        return "resume"
    return None


def attempts_on(night, k):
    """Step k's fix entries tonight, oldest first."""
    return [f for f in (night or {}).get("fixes") or () if f.get("step") == k]


def open_attempt(night, k):
    """Step k's attempt in progress (written to, or checked with a FIX verdict waiting on the Commander), or None."""
    return next((f for f in reversed(attempts_on(night, k)) if f.get("state") in ("open", "waiting")), None)


def failed_attempts(night, k):
    return sum(1 for f in attempts_on(night, k) if f.get("state") == "failed")


def door_refusal(run, record, tool, step, *, project, state):
    """(code, words) for the first guard of section 3.2 that holds, or None: nothing is changed by a refusal. `run` the
    run row (or None), `record` its auto record, `state` its `auto.run_state`, `step` the step the call names."""
    if run is None or (run["mode"] if "mode" in run.keys() else None) != "auto" or run["project"] != project:
        return "other_project", f"no run of {project} is named here"
    night = of(record)
    if night is None:
        return "no_night", "this run has no night record: it was turned on from the page or Terminal without the numbers"
    if state != "stopped":
        return "wrong_state", f"the run is {state}, not stopped"
    if night.get("closed"):
        return "night_closed", f"the night is closed: {night['closed']}"
    stop = (record or {}).get("stop") or {}
    door = door_of(stop)
    if stop.get("code") in NO_DOOR or door is None:
        return "no_door", f"no door opens after a {stop.get('code') or 'this'} stop: it waits for the owner"
    if tool in FIX_TOOLS:
        if door != "fix":
            return "no_door", f"a {stop.get('code')} stop opens resume_step, not a fix"
        if step != stop.get("step"):
            return "wrong_step", f"the run stopped on step {stop.get('step')}, not step {step}"
        if left(night) < 1:  # section 3.2's order: the allowance, then the step's attempts
            return "allowance_spent", f"the allowance of {night.get('allowance')} fix checks is spent"
        if open_attempt(night, step) is None and failed_attempts(night, step) >= int(night.get("attempts") or 0):
            return "attempts_spent", f"step {step}'s {night.get('attempts')} fix attempts are spent"
        return None
    if tool == RESUME_TOOL:
        if door != "resume":
            return "no_door", f"a {stop.get('code')} stop opens a fix, not resume_step"
        if step != stop.get("step"):
            return "wrong_step", f"the run stopped on step {stop.get('step')}, not step {step}"
        if step in (night.get("resumed") or []):
            return "resumed_once", f"step {step} was resumed once already tonight"
        return None
    return "usage", f"no night tool {tool}"


def door_may_open(run, record, *, project):
    """Row 10: True when a stopped night run has a door the main agent may still open (a failed step with the allowance
    and its attempts left, or a stuck call, a sub-agent limit or an ended process not yet resumed): what the after-stop
    awake hold waits for. Read by the same guards the doors run."""
    stop = (record or {}).get("stop") or {}
    tool = {"fix": "fix_check", "resume": RESUME_TOOL}.get(door_of(stop))
    if tool is None:
        return False
    return door_refusal(run, record, tool, stop.get("step"), project=project, state="stopped") is None


def start_attempt(night, k, *, snapshot, overrides_before):
    """A new attempt at step k (its first write): the entry `night.fixes` keeps, open until fix_check closes it."""
    entry = {"step": k, "attempt": len(attempts_on(night, k)) + 1, "state": "open", "tier": None, "why": [], "files": [],
             "overrides": {"before": overrides_before, "after": None}, "reason": None, "task": None, "verdict": None,
             "calls": 0, "snapshot": snapshot}
    night.setdefault("fixes", []).append(entry)
    return entry


def step_line_problem(field, words):
    """Why `words` can't be a step's text or done-when tonight, or None: one line under the plan's limit, not starting
    with @ or /, never empty."""
    if field not in FIELDS:
        return f"--field is text or done_when, not {field}"
    if not isinstance(words, str) or not words.strip():
        return "the step's words are empty"
    if "\n" in words or "\r" in words or "\x00" in words:
        return "a step's line is one line"
    if len(words) >= LIMITS[field]:
        return f"a step's {field.replace('_', '-')} is under {LIMITS[field]} characters, not {len(words)}"
    if words.lstrip().startswith(("@", "/")):
        return "a step's line never starts with @ or /"
    return None


def step_words(night, plan_record, k):
    """Step k's text and done-when tonight: the night's override, else the plan record's."""
    steps = (plan_record or {}).get("steps") or []
    base = steps[k - 1] if 1 <= k <= len(steps) else {}
    over = (((night or {}).get("overrides") or {}).get("steps") or {}).get(str(k)) or {}
    return {f: over.get(f, base.get(f)) for f in FIELDS}


def step_changes(night, plan_record):
    """{k: [{field, was, now, tier}]} of every step whose words the night changed, for docs/PLAN.md's line under it:
    tier 2 when the change is whitespace only, else 3 (section 3.3)."""
    found = {}
    steps = (plan_record or {}).get("steps") or []
    for k, fields in ((((night or {}).get("overrides") or {}).get("steps")) or {}).items():
        kk = int(k)
        if not 1 <= kk <= len(steps):
            continue
        for f in FIELDS:
            if f not in (fields or {}):
                continue
            was, now = steps[kk - 1].get(f), fields[f]
            if was == now:
                continue
            tier = 2 if "".join(str(was or "").split()) == "".join(str(now or "").split()) else 3
            found.setdefault(kk, []).append({"field": f, "was": was, "now": now, "tier": tier})
    return found
