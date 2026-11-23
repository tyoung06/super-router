"""MCP brief 2, row 10: scripts/mcp_counts.py reads the MCP server's ledger and `sr show --json`, writes nothing, and
prints section 8's five lines: plans approved from chat, the edits and Stop here marks they held, the plans that need the
owner's row, the wait before each approval, and phase 3's gate. A made-up ledger and made-up jobs."""
import json

from scripts import mcp_counts as jc

PLAN_A, PLAN_B, RUN, JOB1, JOB2, JOB3, JOB4 = (f"sr-20261116-1{i}0000-ab1{i}" for i in range(7))


def line(kind, tool, job, n, exit=0, t=1794900000.0, **facts):
    return json.dumps({"t": t, "kind": kind, "tool": tool, "job": job, "n": n, "facts": facts, "exit": exit,
                       "reason_code": None})


LEDGER = "\n".join([
    line("part", "approve", PLAN_A, 40, exit=None), line("call", "approve", PLAN_A, 40, t=1794903600.0, steps=3),
    line("call", "approve", PLAN_B, 44, exit=2),  # refused: not an approval
    line("call", "dispatch", JOB1, 41), line("call", "land", JOB1, 41),
    line("call", "dispatch", JOB2, 42), line("call", "land", JOB2, 42),
    line("call", "auto_on", RUN, 43), line("call", "land_run", RUN, 43),
    line("call", "dispatch", JOB3, 45), line("call", "land", JOB3, 45),
    line("call", "dispatch", JOB4, 46), line("call", "land", JOB4, 46, exit=2),
]) + "\n"

def _at(t):
    import datetime
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat()


SHOWS = {
    PLAN_A: {"n": 40, "task_id": PLAN_A, "project": "herb-garden", "mode": "plan", "source": "mcp",
             "plan": {"edits": [{"k": 2, "change": "text"}], "stop_here": [3]},
             # MCP brief 3, row 1 (A14): `sr show --json` has no top-level finished_at, only each call's; the plan
             # began waiting when its last call ended
             "calls": [{"finished_at": _at(1794903600.0 - 4000)}, {"finished_at": _at(1794903600.0 - 1800)},
                       {"finished_at": None}]},
    JOB1: {"n": 41, "task_id": JOB1, "project": "herb-garden", "mode": "route", "source": "mcp"},
    JOB2: {"n": 42, "task_id": JOB2, "project": "herb-garden", "mode": "route", "source": "mcp"},
    RUN: {"n": 43, "task_id": RUN, "project": "herb-garden", "mode": "auto", "source": "mcp", "auto": {"plan": {"task_id": PLAN_A}}},
    JOB3: {"n": 45, "task_id": JOB3, "project": "seed-shop", "mode": "route", "source": "mcp"},
    JOB4: {"n": 46, "task_id": JOB4, "project": "herb-garden", "mode": "route", "source": "mcp"},
}


def run(tmp_path, *argv):
    path = tmp_path / "ledger.jsonl"
    if not path.exists():
        path.write_text(LEDGER)
    printed = []
    code = jc.main(["--project", "herb-garden", *argv], ledger=path, show=SHOWS.get, out=printed.append)
    return code, "\n".join(printed)


def test_it_counts_plans_approved_from_chat_and_their_edits_and_marks(tmp_path):
    code, said = run(tmp_path)
    assert code == 0
    assert "Plans approved from chat: 1 (#40)" in said
    assert "#40: 1 edit, Stop here on 3" in said


def test_it_names_the_plans_that_need_the_owners_row_and_the_wait(tmp_path):
    code, said = run(tmp_path)
    assert "Your row in the handoff's Phase 2 counts: #40" in said
    assert "#40 waited 30 minutes for its approval" in said


def test_the_gate_counts_real_jobs_of_the_project_landed_from_chat(tmp_path):
    code, said = run(tmp_path)
    # the plan #40 (sent and approved from chat), #41, #42 and the run #43 on herb-garden; #45 is another project's, and
    # #46's land was refused
    assert "Phase 3's gate: 4 of 5 jobs through phase 2 (#40, #41, #42, #43), a plan that ran and landed: yes (#43)" in said
    assert "Not met yet" in said


def test_since_leaves_out_what_came_before(tmp_path):
    code, said = run(tmp_path, "--since", "2026-12-01")
    assert "Plans approved from chat: 0" in said and "0 of 5" in said


def test_it_writes_nothing_and_reads_only_the_ledger_and_show(tmp_path):
    (tmp_path / "ledger.jsonl").write_text(LEDGER)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    run(tmp_path)
    assert {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")} == before
    source = (jc.ROOT / "scripts" / "mcp_counts.py").read_text()
    for word in ("sqlite3", "router.db", "dotenv", "write_text", "write_bytes", '"w"', "'w'", "rag-memorysys"):
        assert word not in source, word


def test_a_missing_ledger_reads_as_no_lines(tmp_path):
    printed = []
    assert jc.main(["--project", "herb-garden"], ledger=tmp_path / "none.jsonl", show=SHOWS.get, out=printed.append) == 0
    assert "Plans approved from chat: 0" in "\n".join(printed)


def test_a_plan_whose_calls_hold_no_end_time_has_an_unknown_wait(tmp_path):
    shows = dict(SHOWS)
    shows[PLAN_A] = {**SHOWS[PLAN_A], "calls": [{"finished_at": None}]}
    path = tmp_path / "ledger.jsonl"
    path.write_text(LEDGER)
    printed = []
    jc.main(["--project", "herb-garden"], ledger=path, show=shows.get, out=printed.append)
    assert "#40's wait isn't known" in "\n".join(printed)


# ---------- MCP cleanup, row 6 (D2): the night counts, brief 3's section 8 ----------

NIGHT_A, NIGHT_B = "sr-20261117-200000-aaa1", "sr-20261118-200000-aaa2"
NUMBERS = {"budget": 30, "allowance": 4, "attempts": 2, "tiers": 3}


def _state(outcome):
    return "open" if outcome is None else "done" if outcome in ("passed", "fixed") else "failed"


def night_show(task_id, n, steps, *, outcomes=None, fixes=(), stop=None, before="41% of the week", after=None,
               used=20, fix_checks=1, from_step=1):
    outcomes = outcomes or {}
    return {"n": n, "task_id": task_id, "project": "herb-garden", "mode": "auto", "source": "mcp",
            "auto": {"plan": {"task_id": PLAN_A}, "from_step": from_step, "stop": stop,
                     "steps": [{"k": k, "state": _state(outcomes.get(k, "passed")), "outcome": outcomes.get(k, "passed")}
                               for k in range(1, steps + 1)],
                     "recap": {"fixes": [dict(f) for f in fixes], "calls": {"used": used, "budget": 30,
                                                                             "fix_checks": fix_checks, "allowance": 4},
                               "usage": {"before": before, "after": after}}}}


def night_ledger(*extra):
    return "\n".join([
        line("call", "auto_on", NIGHT_A, 50, t=1795000000.0, numbers_from="owner_answer", answer="0123456789abcdef",
             **NUMBERS),
        line("call", "fix_check", NIGHT_A, 50, t=1795003600.0, step=2),
        line("call", "resume_step", NIGHT_A, 50, t=1795007200.0, step=4),
        line("call", "land_run", NIGHT_A, 50, t=1795030000.0, so_far=False),
        line("call", "auto_on", NIGHT_B, 51, t=1795090000.0, **NUMBERS),  # brief 3's line: where from isn't recorded
        line("call", "fix_check", NIGHT_B, 51, exit=2, t=1795093600.0, step=1),  # refused: no door opened
        *extra]) + "\n"


def night_shows(**over):
    shows = dict(SHOWS)
    shows[NIGHT_A] = night_show(NIGHT_A, 50, 12, outcomes={2: "fixed"}, after="58% of the week",
                                fixes=[{"step": 2, "tier": 3, "state": "passed"}, {"step": 5, "tier": 1, "state": "passed"},
                                       {"step": 6, "tier": 1, "state": "failed"}])
    shows[NIGHT_B] = night_show(NIGHT_B, 51, 4, outcomes={3: "failed_check", 4: None}, before=None,
                                stop={"code": "failed", "step": 3, "why": "step 3 failed its check twice"}, used=9,
                                fix_checks=0)
    shows.update(over)
    return shows


def nights(tmp_path, ledger=None, shows=None):
    path = tmp_path / "ledger.jsonl"
    path.write_text(ledger or night_ledger())
    printed = []
    code = jc.main(["--project", "herb-garden"], ledger=path, show=(shows or night_shows()).get, out=printed.append)
    return code, "\n".join(printed)


def test_each_night_run_gets_its_line_of_counts(tmp_path):
    code, said = nights(tmp_path)
    assert code == 0
    assert ("Night #50: 12 steps run, 12 passed (1 after a fix); the main agent's fixes that passed: tier 1: 1, tier 3: 1 "
            "(1 more didn't); 20 of 30 calls for the steps, 1 of 4 fix checks; finished; doors opened: 1 fix_check, "
            "1 resume_step; /usage before \"41% of the week\", after \"58% of the week\"; numbers from owner_answer.") in said
    assert ("Night #51: 3 steps run, 2 passed; the main agent's fixes that passed: none; 9 of 30 calls for the steps, 0 "
            "of 4 fix checks; stopped: failed (step 3); doors opened: none; /usage before not given, after not given; "
            "numbers from: not recorded.") in said


def test_a_run_turned_on_without_the_nights_numbers_isnt_a_night(tmp_path):
    code, said = run(tmp_path)  # #43's auto_on line carries no numbers
    assert "Night #43" not in said and "Night runs from chat: none yet" in said


def test_the_first_three_nights_usage_pairs(tmp_path):
    code, said = nights(tmp_path)
    assert ("The first three nights' /usage (for the handoff's Nights table): #50 \"41% of the week\" → "
            "\"58% of the week\"; #51 not given → not given") in said


def test_the_finish_line_is_met_by_a_twelve_step_night_turned_on_and_landed_from_chat(tmp_path):
    code, said = nights(tmp_path)
    assert "The finish line: met (#50)." in said


def test_the_finish_line_says_what_is_missing(tmp_path):
    shows = night_shows()
    shows[NIGHT_A] = night_show(NIGHT_A, 50, 11, after=None)
    ledger = night_ledger().replace(line("call", "land_run", NIGHT_A, 50, t=1795030000.0, so_far=False) + "\n", "")
    code, said = nights(tmp_path, ledger=ledger, shows=shows)
    assert ("The finish line: not met. Nearest, #50: 11 steps (12 or more needed), not landed from chat, no /usage "
            "after.") in said


def test_the_finish_line_with_no_night_yet(tmp_path):
    code, said = run(tmp_path)
    assert "The finish line: not met (no night run from chat yet)." in said


def test_a_night_of_another_project_is_left_out(tmp_path):
    shows = night_shows()
    shows[NIGHT_B] = dict(shows[NIGHT_B], project="seed-shop")
    code, said = nights(tmp_path, shows=shows)
    assert "Night #51" not in said and "Night #50" in said
