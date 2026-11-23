"""MCP brief 2, section 8: the counts for chat approval and phase 3's gate. Reads the MCP server's ledger
(`run/mcp/ledger.jsonl`, beside the log) and `sr show <job> --json`; writes nothing.

    python scripts/mcp_counts.py --project <name> [--since <YYYY-MM-DD>]

It prints five lines: the plans approved from chat; the edits and Stop here marks each held; the plans that need the
owner's row in the handoff's "Phase 2 counts" (whether the main agent's retelling missed or misread a step, and whether
the plan waited because the owner was away: no code can tell either); each plan's wait before its approval, to help him
remember; and phase 3's gate (five jobs of the project sent and landed from chat, one of them a plan's run).

The MCP cleanup's row 6 (D2, brief 3's section 8) adds the nights: a line for each night run turned on from chat (an
`auto_on` line carrying the night's numbers), the first three nights' /usage pairs, and the finish line (a night of 12 or
more steps, turned on and landed from chat, with both /usage readings)."""
import datetime
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "run" / "mcp" / "ledger.jsonl"
GATE = 5
LANDS = ("land", "approve", "land_run")
NIGHT_KEYS = ("budget", "allowance", "attempts", "tiers")  # an auto_on line with these is a night run's
DOORS = ("fix_check", "resume_step")
FINISH_STEPS = 12


def _lines(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    found = []
    for raw in text.splitlines():
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if isinstance(line, dict):
            found.append(line)
    return found


def _show(ref):
    """`sr show <ref> --json`, through the router's own command; None when it can't be read."""
    proc = subprocess.run([sys.executable, "-m", "router", "show", ref, "--json"], cwd=str(ROOT), capture_output=True,
                          text=True, timeout=120)
    try:
        return json.loads(proc.stdout) if proc.returncode == 0 else None
    except ValueError:
        return None


def _since(value):
    return datetime.datetime.fromisoformat(value).replace(tzinfo=datetime.timezone.utc).timestamp() if value else None


def _iso(value):
    try:
        return datetime.datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def _ready(doc):
    """When a plan began waiting for its approval: its last call's `finished_at` (MCP brief 3, row 1, A14: `sr show
    --json` has no top-level end time, only each call's). None when no call holds one."""
    ends = [t for t in (_iso(c.get("finished_at")) for c in (doc.get("calls") or []) if isinstance(c, dict))
            if t is not None]
    return max(ends) if ends else None


def counts(lines, show, project, since=None):
    calls = [r for r in lines if r.get("kind") == "call" and r.get("exit") == 0 and r.get("job")
             and (since is None or (r.get("t") or 0) >= since)]
    jobs = {}
    for r in calls:
        if r["job"] not in jobs:
            jobs[r["job"]] = show(r["job"])
    mine = {j: doc for j, doc in jobs.items() if isinstance(doc, dict) and doc.get("project") == project}
    approved = [r for r in calls if r.get("tool") == "approve" and r["job"] in mine]
    plans = []
    for r in approved:
        doc = mine[r["job"]]
        view = doc.get("plan") if isinstance(doc.get("plan"), dict) else {}
        ready = _ready(doc)
        plans.append({"n": doc.get("n"), "edits": len(view.get("edits") or []), "marks": list(view.get("stop_here") or []),
                      "waited": (r.get("t") - ready) if ready is not None and r.get("t") else None})
    landed = sorted({r["job"] for r in calls if r.get("tool") in LANDS and r["job"] in mine
                     and mine[r["job"]].get("source") == "mcp"}, key=lambda j: mine[j].get("n") or 0)
    runs = [j for j in landed if mine[j].get("mode") == "auto"]
    return {"plans": plans, "landed": [mine[j].get("n") for j in landed], "runs": [mine[j].get("n") for j in runs],
            "nights": _nights(calls, mine)}


def _nights(calls, mine):
    """Row 6: each night run of the project turned on from chat, in order, with the facts its counts need."""
    found = []
    for r in calls:
        doc = mine.get(r["job"])
        facts = r.get("facts") if isinstance(r.get("facts"), dict) else {}
        if r.get("tool") != "auto_on" or doc is None or not all(k in facts for k in NIGHT_KEYS):
            continue
        if any(n["job"] == r["job"] for n in found):
            continue
        view = doc.get("auto") if isinstance(doc.get("auto"), dict) else {}
        recap = view.get("recap") if isinstance(view.get("recap"), dict) else {}
        k0 = view.get("from_step") or 1
        steps = [s for s in view.get("steps") or [] if isinstance(s, dict) and (s.get("k") or 0) >= k0]
        doors = {d: sum(1 for x in calls if x.get("tool") == d and x["job"] == r["job"]) for d in DOORS}
        found.append({"job": r["job"], "n": doc.get("n"), "steps": len(steps),
                      "run": sum(1 for s in steps if s.get("state") != "open"),
                      "passed": sum(1 for s in steps if s.get("outcome") in ("passed", "fixed")),
                      "after_fix": sum(1 for s in steps if s.get("outcome") == "fixed"),
                      "fixes": [f for f in recap.get("fixes") or [] if isinstance(f, dict)],
                      "calls": recap.get("calls") or {}, "stop": view.get("stop"), "doors": doors,
                      "usage": recap.get("usage") or {}, "numbers_from": facts.get("numbers_from"),
                      "landed": any(x.get("tool") == "land_run" and x["job"] == r["job"] for x in calls)})
    return found


def _quoted(words):
    return json.dumps(words, ensure_ascii=False) if words else "not given"


def _night_line(night):
    passed = [f for f in night["fixes"] if f.get("state") == "passed"]
    tiers = sorted({f.get("tier") for f in passed if isinstance(f.get("tier"), int)})
    by_tier = ", ".join(f"tier {t}: {sum(1 for f in passed if f.get('tier') == t)}" for t in tiers) or "none"
    others = len(night["fixes"]) - len(passed)
    calls, stop = night["calls"], night["stop"]
    stop_words = (f"stopped: {stop.get('code')}" + (f" (step {stop['step']})" if stop.get("step") else "")
                  if isinstance(stop, dict) and stop.get("code") else "finished")
    doors = ", ".join(f"{c} {d}" for d, c in night["doors"].items() if c) or "none"
    usage = night["usage"]
    return (f"Night #{night['n']}: {night['run']} steps run, {night['passed']} passed"
            + (f" ({night['after_fix']} after a fix)" if night["after_fix"] else "")
            + f"; the main agent's fixes that passed: {by_tier}"
            + (f" ({others} more didn't)" if others else "")
            + f"; {calls.get('used')} of {calls.get('budget')} calls for the steps, {calls.get('fix_checks')} of "
            f"{calls.get('allowance')} fix checks; {stop_words}; doors opened: {doors}; /usage before "
            f"{_quoted(usage.get('before'))}, after {_quoted(usage.get('after'))}; numbers from"
            + (f" {night['numbers_from']}." if night["numbers_from"] else ": not recorded."))


def _missing(night):
    """What keeps a night from the finish line, in words; empty when it is met."""
    gaps = []
    if night["steps"] < FINISH_STEPS:
        gaps.append(f"{night['steps']} steps ({FINISH_STEPS} or more needed)")
    if not night["landed"]:
        gaps.append("not landed from chat")
    for side in ("before", "after"):
        if not night["usage"].get(side):
            gaps.append(f"no /usage {side}")
    return gaps


def _numbers(ns):
    return ", ".join(f"#{n}" for n in ns)


def main(argv, *, ledger=LEDGER, show=_show, out=print):
    if len(argv) not in (2, 4) or argv[0] != "--project" or (len(argv) == 4 and argv[2] != "--since"):
        out("usage: python scripts/mcp_counts.py --project <name> [--since <YYYY-MM-DD>]")
        return 2
    project, since = argv[1], _since(argv[3]) if len(argv) == 4 else None
    found = counts(_lines(ledger), show, project, since)
    plans = found["plans"]
    out(f"Plans approved from chat: {len(plans)}" + (f" ({_numbers(p['n'] for p in plans)})" if plans else ""))
    if plans:
        out("Edits and Stop here marks each held (the page's edits before the approval; the marks as the plan holds them "
            "now): " + "; ".join(f"#{p['n']}: {p['edits']} edit{'s' if p['edits'] != 1 else ''}, "
                                 + (f"Stop here on {', '.join(map(str, p['marks']))}" if p['marks'] else "no Stop here")
                                 for p in plans))
        out(f"Your row in the handoff's Phase 2 counts: {_numbers(p['n'] for p in plans)} (whether the retelling missed "
            "or misread a step, and whether it waited because you were away)")
        out("To help you remember: " + "; ".join(
            f"#{p['n']} waited {round(p['waited'] / 60)} minutes for its approval" if p["waited"] is not None
            else f"#{p['n']}'s wait isn't known" for p in plans))
    else:
        out("Edits and Stop here marks: none (no plan approved from chat yet)")
        out("Your row in the handoff's Phase 2 counts: none needed yet")
        out("Waits before an approval: none yet")
    nights = found["nights"]
    for night in nights:
        out(_night_line(night))
    if not nights:
        out("Night runs from chat: none yet")
    else:
        out("The first three nights' /usage (for the handoff's Nights table): " + "; ".join(
            f"#{n['n']} {_quoted(n['usage'].get('before'))} → {_quoted(n['usage'].get('after'))}" for n in nights[:3]))
    met_by = [n for n in nights if not _missing(n)]
    if met_by:
        out(f"The finish line: met ({_numbers(n['n'] for n in met_by)}).")
    elif not nights:
        out("The finish line: not met (no night run from chat yet).")
    else:
        near = min(nights, key=lambda n: (len(_missing(n)), -(n["n"] or 0)))
        out(f"The finish line: not met. Nearest, #{near['n']}: {', '.join(_missing(near))}.")
    landed, runs = found["landed"], found["runs"]
    met = len(landed) >= GATE and bool(runs)
    out(f"Phase 3's gate: {len(landed)} of {GATE} jobs through phase 2" + (f" ({_numbers(landed)})" if landed else "")
        + f", a plan that ran and landed: {'yes (' + _numbers(runs) + ')' if runs else 'no'}. "
        + ("Met by code; confirm it in the handoff." if met else "Not met yet."))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
