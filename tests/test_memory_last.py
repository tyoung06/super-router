"""Connector brief, row 2 (rules 2.57, Memory, "The last task"): the tag's single last top-level task, whatever its ending,
rides first in the memory block when it isn't one of the newest 3 delivered, its heading marked by how it ended ("failed
its check", "blocked", "not landed yet", "stopped"); a failed check adds up to 3 "Open:" lines. Never a cancelled,
discarded or forgotten task, one that ended while memory was off, the task being run or its `--from` source. Read fresh
from the log; never searched, stored, rebuilt or backfilled. On Grok it gives way after the matches and before the
newest 3. The block's conflict line and the checker's memory line gain 2.57's sentences. Every value here is fake."""
from datetime import timedelta

import pytest

from router import checking, context, log, memory
from tests.fake_hindsight import FakeHindsight
from tests.test_memory_block import L, SECRET, T0, TAG, _attach, _block, _done, _entry, _queued

CHECK_FIX = ("FIX\n1. [must] The second line names the wrong tray size.\n2. [must] The first line has no verb.\n"
             "3. [note] Could be shorter.")


def _failed(conn, task_id, *, at, recheck=None, check=CHECK_FIX, task="failed task", result="failed result"):
    """A double fail: the do call, the first check's FIX, the fix, the re-check (when given), then done/failed."""
    log.add_task(conn, task_id, task, "cli", {"status": "ok", "label": "writing", "confidence": 0.9, "tokens": 0},
                 chat="tray", now=at)
    log.set_route(conn, task_id, agents=["claude", "chatgpt", "grok", "cursor"], agent="claude", route_reason="best",
                  skill="writing", checker="chatgpt", check_state="pending")
    log.add_call(conn, task_id, task_id, "do", "claude", status="done", text=result, now=at)
    log.add_call(conn, f"{task_id}-c1", task_id, "check", "chatgpt", status="done", text=check, verdict="FIX", now=at)
    if recheck is not None:
        log.add_call(conn, f"{task_id}-f1", task_id, "fix", "claude", status="done", text=result, now=at)
        log.add_call(conn, f"{task_id}-c2", task_id, "recheck", "chatgpt", status="done", text=recheck, verdict="FIX", now=at)
    log.set_done(conn, task_id, result, check_state="failed", check_note="not passed after one fix round")
    return log.get_task(conn, task_id)


def _later(hours):
    return T0 + timedelta(hours=hours)


def _marked(row, mark, opens=()):
    head = "\n".join(f"Open: {line}" for line in opens)
    text = f"{row['task']}\n\n{row['result']}"
    return memory.Entry(row["n"], memory.local_date(row["updated_at"]), row["preset"] or row["skill"] or "-", row["agent"],
                        mark, f"{head}\n\n{text}" if head else text)


@pytest.fixture
def conn():
    c = log.init_db(":memory:")
    yield c
    c.close()


# ---------- the entry and its place ----------

def test_a_failed_last_task_rides_first_marked_with_the_rechecks_open_musts(conn):
    one = _done(conn, "sr-1", "first task", "first result", at=_later(0))
    failed = _failed(conn, "sr-f", at=_later(1), recheck="FIX\n1. fixed\n2. not fixed: still no verb")
    running = _queued(conn)
    prompt, _, mem = _attach(conn, running, FakeHindsight(results=[]))
    want = [_marked(failed, "failed its check", ["The first line has no verb. (not fixed: still no verb)"]), _entry(one)]
    assert prompt == "p\n\n" + L + _block(want)
    assert "### #2 · " in prompt and " · writing · claude · failed its check\nOpen: The first line has no verb." in prompt
    assert mem["found"] == 2 and mem["sent"] == 2


def test_with_no_recheck_the_first_checks_musts_are_the_open_lines(conn):
    failed = _failed(conn, "sr-f", at=_later(1))
    prompt, _, _ = _attach(conn, _queued(conn), FakeHindsight(results=[]))
    want = _marked(failed, "failed its check", ["The second line names the wrong tray size.", "The first line has no verb."])
    assert prompt == "p\n\n" + L + _block([want])


def test_at_most_three_open_lines_each_cut_at_a_word_at_300(conn):
    long = "word " * 100
    check = "FIX\n" + "\n".join(f"{k}. [must] {k} {long}".rstrip() for k in range(1, 6))
    failed = _failed(conn, "sr-f", at=_later(1), check=check)
    entries, _ = memory.for_call(conn, _queued(conn), FakeHindsight(results=[]).client, [SECRET])
    opens = [line for line in entries[0].text.split("\n") if line.startswith("Open: ")]
    assert len(opens) == 3 and entries[0].n == failed["n"]
    assert all(len(line) <= len("Open: ") + 300 and line.endswith("word") for line in opens)


def test_each_ending_gets_its_mark(conn):
    blocked = _done(conn, "sr-b", "blocked task", "half", at=_later(1))
    conn.execute("UPDATE tasks SET status='failed', check_state='blocked', reason_code='blocked' WHERE task_id='sr-b'")
    assert memory.last_mark(log.get_task(conn, "sr-b"), log.calls_for(conn, "sr-b")) == "blocked"
    stopped = _queued(conn, "sr-s", "stopped task")
    log.set_failed(conn, "sr-s", "claude stopped")
    assert memory.last_mark(log.get_task(conn, "sr-s"), []) == "stopped"
    limit = _queued(conn, "sr-l", "limited task")
    log.add_call(conn, "sr-l", "sr-l", "do", "claude", status="failed", text="limit", reason_code="plan_limit")
    log.set_failed(conn, "sr-l", "plan limit")
    assert memory.last_mark(log.get_task(conn, "sr-l"), log.calls_for(conn, "sr-l")) == "stopped"
    waiting = _done(conn, "sr-w", "change task", "a change", check_state="unchecked", at=_later(2))
    log.set_project_files(conn, "sr-w", {"mode": "on", "state": "waiting"})
    assert memory.last_mark(log.get_task(conn, "sr-w"), log.calls_for(conn, "sr-w")) == "not landed yet"
    assert blocked and stopped and limit and waiting


@pytest.mark.parametrize("ending", ["returned", "unchecked", "timed_out"])
def test_an_undelivered_ending_without_one_of_the_four_marks_gets_no_entry(conn, ending):
    one = _done(conn, "sr-1", "first task", "first result", at=_later(0))
    if ending == "unchecked":
        _done(conn, "sr-x", "unchecked task", "x", check_state="unchecked", check_note="check round didn't run", at=_later(1))
    else:
        _queued(conn, "sr-x", "other task")
        if ending == "returned":
            log.set_returned(conn, "sr-x", "returned: came back", reason_code="too_long")
        else:
            conn.execute("UPDATE tasks SET status='timed_out' WHERE task_id='sr-x'")
    prompt, _, _ = _attach(conn, _queued(conn), FakeHindsight(results=[]))
    assert prompt == "p\n\n" + L + _block([_entry(one)])


def test_a_cancelled_discarded_or_forgotten_last_task_gives_no_entry_and_no_older_one_stands_in(conn):
    _failed(conn, "sr-f", at=_later(1))
    for how in ("cancelled", "discarded", "forgotten"):
        task_id = f"sr-{how}"
        if how == "cancelled":
            _queued(conn, task_id, "cancelled task")
            log.set_cancelled(conn, task_id)
        else:
            _done(conn, task_id, f"{how} task", "r", check_state="unchecked", at=_later(2))
            if how == "discarded":
                log.set_project_files(conn, task_id, {"mode": "on", "state": "discarded"})
            else:
                log.add_memory_write(conn, task_id, {"forgotten": "2026-10-16"})
        running = _queued(conn, f"sr-run-{how}")
        assert memory.last_task(conn, TAG, running) is None, how
        conn.execute("DELETE FROM tasks WHERE task_id IN (?, ?)", (task_id, f"sr-run-{how}"))


def test_a_last_task_that_ran_or_ended_while_memory_was_off_gives_no_entry(conn):
    _failed(conn, "sr-f", at=_later(1))
    conn.execute("UPDATE calls SET memory = ? WHERE call_id = 'sr-f-c1'", ('{"tag": "chat:tray", "off": true}',))
    assert memory.last_task(conn, TAG, _queued(conn)) is None


def test_the_task_being_run_is_never_its_own_last_task_and_its_from_source_is_left_out(conn):
    failed = _failed(conn, "sr-f", at=_later(1))
    running = _queued(conn)
    found = memory.last_task(conn, TAG, running)
    assert found is not None and found[0]["task_id"] == "sr-f" and found[1] == "failed its check"
    log.add_task(conn, "sr-from", "build on it", "cli", {"status": "ok", "label": "writing", "confidence": 0.9, "tokens": 0},
                 chat="tray", from_task="sr-f")
    assert memory.last_task(conn, TAG, log.get_task(conn, "sr-from")) is None
    assert failed


def test_a_last_task_already_among_the_newest_three_delivered_isnt_repeated(conn):
    _failed(conn, "sr-f", at=_later(0))
    newest = _done(conn, "sr-1", "newest task", "newest result", at=_later(1))
    prompt, _, _ = _attach(conn, _queued(conn), FakeHindsight(results=[]))
    assert memory.last_task(conn, TAG, _queued(conn, "sr-r2")) is None
    assert prompt == "p\n\n" + L + _block([_entry(newest)])


def test_store_down_still_sends_the_last_task_from_the_log(conn):
    one = _done(conn, "sr-1", "first task", "first result", at=_later(0))
    failed = _failed(conn, "sr-f", at=_later(1))
    prompt, _, mem = _attach(conn, _queued(conn), FakeHindsight(online=False))
    want = [_marked(failed, "failed its check", ["The second line names the wrong tray size.", "The first line has no verb."]),
            _entry(one)]
    assert prompt == "p\n\n" + L + _block(want) and mem["unavailable"] is True and mem["sent"] == 2


def test_the_last_task_is_never_stored_rebuilt_or_backfilled(conn):
    _done(conn, "sr-1", "first task", "first result", at=_later(0))
    failed = _failed(conn, "sr-f", at=_later(1))
    fake = FakeHindsight()
    assert memory.store(conn, failed, log.calls_for(conn, "sr-f"), fake.client, [SECRET]) is None
    memory.backfill(conn, fake.client, [SECRET], lambda line: None)
    memory.rebuild(conn, fake.client, [SECRET], lambda line: None)
    assert "task-sr-f" not in fake.documents and "task-sr-1" in fake.documents
    _attach(conn, _queued(conn), fake)
    assert "task-sr-f" not in fake.documents  # a fresh recall reads it from the log and writes nothing


def test_a_reused_block_keeps_the_last_tasks_entry_and_its_mark(conn):
    _done(conn, "sr-1", "first task", "first result", at=_later(0))
    _failed(conn, "sr-f", at=_later(1))
    running = _queued(conn)
    _, _, mem = _attach(conn, running, FakeHindsight(results=[]))
    log.add_call(conn, "sr-run", "sr-run", "do", "claude", status="done", text="x", memory=mem)
    entries, base = memory.for_call(conn, running, FakeHindsight().client, [SECRET], reuse=log.calls_for(conn, "sr-run")[0])
    assert entries[0].status == "failed its check" and entries[0].last and not entries[1].last and base["from"] == "sr-run"


# ---------- Grok's order (2.57 Memory, Grok) ----------

def test_on_grok_the_matches_go_first_then_the_last_task_then_the_newest_three_oldest_first(conn):
    rows = [_done(conn, f"sr-{k}", f"task {k}", f"result {k} " + "x" * 300, at=_later(k)) for k in range(5)]
    failed = _failed(conn, "sr-f", at=_later(9), result="failed result " + "y" * 300)
    running = _queued(conn)
    fake = FakeHindsight(results=[FakeHindsight.result(f"task-sr-{k}", "a chunk the log never held", tags=[TAG]) for k in (0, 1)])
    entries, _ = memory.for_call(conn, running, fake.client, [SECRET])
    assert [e.n for e in entries] == [failed["n"], rows[4]["n"], rows[3]["n"], rows[2]["n"], rows[1]["n"], rows[0]["n"]]
    order = [[e.n for e in kept] for kept in memory.trim_order(entries)]
    assert order[0] == [e.n for e in entries]
    assert order[1] == [failed["n"], rows[4]["n"], rows[3]["n"], rows[2]["n"], rows[1]["n"]]   # the oldest match
    assert order[2] == [failed["n"], rows[4]["n"], rows[3]["n"], rows[2]["n"]]                 # the other match
    assert order[3] == [rows[4]["n"], rows[3]["n"], rows[2]["n"]]                              # the last task
    assert order[4] == [rows[4]["n"], rows[3]["n"]] and order[5] == [rows[4]["n"]] and order[6] == []
    full = len(_attach(conn, running, fake, agent="grok", limit=10**6)[0])
    prompt, _, mem = _attach(conn, running, fake, agent="grok", limit=full - 200)
    assert f"### #{failed['n']} · " in prompt and f"### #{rows[0]['n']} · " not in prompt and mem["sent"] == 5


# ---------- the caps ----------

def test_nine_entries_at_the_cap_make_a_block_of_about_72500_characters():
    """The brief and 2.57 say "about 47,000"; 9 × 8,000 is 72,000 before the headings and the line (reported, not
    changed: the cap is code's, 8,000 each)."""
    big = "z" * 9000
    entries = [memory.Entry(k, "2026-10-16", "writing", "claude", "failed its check" if k == 9 else None, big)
               for k in range(9, 0, -1)]
    text = memory.render(TAG, entries, 8000)
    assert text.count(memory.CUT) == 9 and 72_000 < len(text) < 73_500


# ---------- the two lines ----------

FIRST = "Where two entries disagree, trust the newer one unless this task says otherwise"


def test_the_block_line_says_a_marked_entry_never_outranks_a_checked_one_and_keeps_its_first_clause():
    assert memory.BLOCK_LINE.endswith(
        "Where two entries disagree, trust the newer one unless this task says otherwise; an entry marked failed or not "
        "landed is not a checked result and never outranks one.")
    assert FIRST in memory.BLOCK_LINE


def test_the_checkers_memory_line_adds_the_open_musts_sentence():
    assert checking.CHECK_MEMORY_LINE.endswith(
        "Do not fail the result for ignoring a memory it did not need. An entry marked failed or not landed is not a "
        "checked result. Fail a result that repeats its open musts.")


def test_every_prompt_with_a_marked_entry_carries_the_new_sentence(conn):
    _failed(conn, "sr-f", at=_later(1))
    prompt, _, _ = _attach(conn, _queued(conn), FakeHindsight(results=[]))
    assert "failed its check" in prompt and prompt.endswith(memory.BLOCK_LINE)
    assert "never outranks one." in prompt and context.MEMORY_USE_LINE in prompt


# ---------- the owner's option A (5 Nov, row 2's stop): a row that came back before any agent call is passed over ----------

def test_a_task_that_came_back_before_any_agent_call_is_passed_over(conn):
    failed = _failed(conn, "sr-f", at=_later(1))
    _queued(conn, "sr-back", "the same task again")
    log.set_returned(conn, "sr-back", "returned: below the floor", reason_code="too_long")
    found = memory.last_task(conn, TAG, _queued(conn))
    assert found is not None and found[0]["task_id"] == "sr-f" and found[1] == "failed its check" and failed


def test_a_returned_task_that_had_an_agent_call_still_stands_as_the_last_task(conn):
    _failed(conn, "sr-f", at=_later(1))
    _queued(conn, "sr-back", "the same task again")
    log.add_call(conn, "sr-back", "sr-back", "do", "claude", status="failed", text="too long")
    log.set_returned(conn, "sr-back", "returned: too long", reason_code="too_long")
    assert memory.last_task(conn, TAG, _queued(conn)) is None  # it ran, ended without a mark: no entry, no walking back
