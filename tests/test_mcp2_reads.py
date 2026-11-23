"""MCP brief 2, row 1: the router's three reads for phase 2. `sr show --json` on a plan waiting to land gives
`plan.text`, the copy's docs/PLAN.md only when its hash is the record's; a stopped run's `auto.so_far` reads the steps that
would land and their size from the copy's history without changing the copy; `sr plan --answer … --by k=owner|main_agent`
keeps who each answer quotes, and docs/PLAN.md and the answers block say so beside a main agent's guess. Fakes only."""
import hashlib

import pytest

from router import __main__ as cli
from router import auto, copies, jsonview, log, plan
from tests.test_answers334 import _answer, _asked
from tests.test_auto_run import LOADED, STEP1, STEP2, _approved, _auto, _route_plan, _steps, git
from tests.test_filemode_flow import CopyWorker, conn, project, runner  # noqa: F401 (fixtures)
from tests.test_handoff_contract import HANDOFF
from tests.test_plan_approval import _land, _planned
from tests.test_relay import Chat
from router import receipt


def _view(conn, row):
    return jsonview.task_view(conn, log.get_task(conn, row["task_id"]), loaded=LOADED)


def _tree(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


# ---------- plan.text ----------

def test_a_waiting_plan_gives_its_text_when_the_copys_file_is_the_records(project, conn, runner):
    w, row = _planned(conn)
    found = _view(conn, row)["plan"]
    text = (copies.folder_of(row["task_id"]) / "docs" / "PLAN.md").read_text()
    assert found["text"] == text and found["text_why"] is None
    assert plan.digest(found["text"]) == plan.record_of(log.get_task(conn, row["task_id"]))["hash"]


def test_a_copy_edited_by_hand_gives_no_text_and_says_why(project, conn, runner):
    w, row = _planned(conn)
    target = copies.folder_of(row["task_id"]) / "docs" / "PLAN.md"
    target.write_text(target.read_text() + "one more line\n")
    found = _view(conn, row)["plan"]
    assert found["text"] is None and "hash" in found["text_why"]


def test_a_landed_plan_gives_no_text(project, conn, runner):
    w, row = _planned(conn)
    assert _land(conn, row)[0] == 0
    found = _view(conn, row)["plan"]
    assert found["text"] is None and found["text_why"] == plan.TEXT_NOT_WAITING


def test_a_link_at_docs_plan_md_gives_no_text(project, conn, runner, tmp_path):
    w, row = _planned(conn)
    target = copies.folder_of(row["task_id"]) / "docs" / "PLAN.md"
    real = tmp_path / "elsewhere.md"
    real.write_text(target.read_text())
    target.unlink()
    target.symlink_to(real)
    found = _view(conn, row)["plan"]
    assert found["text"] is None and "link" in found["text_why"]


# ---------- a run's so_far ----------

def _numstat_of_head(project):
    out = git(project, "show", "--numstat", "--format=", "HEAD").stdout
    rows = [ln.split("\t") for ln in out.splitlines() if ln.strip()]
    rows = [r for r in rows if r[2] != "HANDOFF.md"]
    return {"files": len(rows), "plus": sum(int(r[0]) for r in rows), "minus": sum(int(r[1]) for r in rows)}


def test_so_far_before_a_marked_step_names_the_passed_steps_and_the_size_that_lands(project, conn, runner):
    plan_row = _route_plan(conn, _approved(conn))
    cli.cmd_plan_stop_here(f"{plan_row['n']}:2", ["on"], conn=conn, out=receipt.Receipt())
    code, out, run = _auto(conn)
    assert code == 4
    folder = copies.folder_of(run["task_id"])
    before = _tree(folder)
    refs = git(copies.history_of(run["task_id"]), "for-each-ref").stdout
    found = auto.so_far(conn, log.get_task(conn, run["task_id"]))
    assert _tree(folder) == before  # the copy is unchanged after so_far is read, every file hashed
    assert git(copies.history_of(run["task_id"]), "for-each-ref").stdout == refs  # and no snapshot was taken
    assert found["steps"] == [1, 1] and found["of"] == 2 and found["lands"] == [1] and found["unchecked"] == []
    assert _view(conn, run)["auto"]["so_far"] == found
    code, text = _land(conn, log.get_task(conn, run["task_id"]))
    assert code == 0, text
    assert {k: found[k] for k in ("files", "plus", "minus")} == _numstat_of_head(project)


def test_so_far_on_a_run_stopped_inside_step_2_is_the_size_at_step_2s_start(project, conn, runner):
    _route_plan(conn, _approved(conn))
    worker = CopyWorker(STEP1, ("bad\n\n" + HANDOFF, {"convert.py": "broken\n"}),
                        ("bad again\n\n" + HANDOFF, {"convert.py": "broken2\n"}), ("bad\n\n" + HANDOFF, {"convert.py": "x\n"}),
                        ("bad again\n\n" + HANDOFF, {"convert.py": "y\n"}))
    chat = Chat("PASS", "FIX\n1. [must] It is broken.", "FIX\n1. not fixed: still broken", "FIX\n1. [must] It is broken.",
                "FIX\n1. not fixed: still broken")
    code, out, run = _auto(conn, worker=worker, chatgpt=chat)
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["stop"]["code"] == "failed" and record["stop"]["step"] == 2, out.message
    folder = copies.folder_of(run["task_id"])
    before = _tree(folder)
    found = auto.so_far(conn, log.get_task(conn, run["task_id"]))
    assert _tree(folder) == before
    assert found["steps"] == [1, 1] and found["snapshot"] == "step-2-2-start"
    changed = {c["path"] for c in copies.between(run["task_id"], "base", "step-2-2-start")}
    assert "convert.py" not in changed and "cli.py" in changed
    assert found["files"] == len(changed)


def test_so_far_is_null_with_no_passed_step(project, conn, runner):
    _route_plan(conn, _approved(conn))
    failing = CopyWorker(("bad\n\n" + HANDOFF, {"cli.py": "broken\n"}), ("bad again\n\n" + HANDOFF, {"cli.py": "broken2\n"}),
                         ("bad\n\n" + HANDOFF, {"cli.py": "broken3\n"}), ("bad again\n\n" + HANDOFF, {"cli.py": "broken4\n"}))
    code, out, run = _auto(conn, worker=failing, chatgpt=Chat("FIX\n1. [must] It is broken.", "FIX\n1. not fixed: still broken",
                                                                  "FIX\n1. [must] It is broken.", "FIX\n1. not fixed: still broken"))
    assert code == 4 and log.auto_of(log.get_task(conn, run["task_id"]))["stop"]["step"] == 1
    assert auto.so_far(conn, log.get_task(conn, run["task_id"])) is None
    assert _view(conn, run)["auto"]["so_far"] is None


def test_so_far_is_null_on_a_finished_run(project, conn, runner):
    _route_plan(conn, _approved(conn))
    code, out, run = _auto(conn)
    assert auto.view(conn, log.get_task(conn, run["task_id"]))["state"] == "finished"
    assert auto.so_far(conn, log.get_task(conn, run["task_id"])) is None


def test_so_far_names_an_unchecked_step_that_would_land(project, conn, runner):
    _route_plan(conn, _approved(conn))
    from tests.test_auto_run import NO_GROK
    code, out, run = _auto(conn, chatgpt_given=False, config=NO_GROK)
    record = log.auto_of(log.get_task(conn, run["task_id"]))
    assert record["stop"]["code"] == "unchecked", out.message
    found = auto.so_far(conn, log.get_task(conn, run["task_id"]))
    assert found["unchecked"] == [1] and found["lands"] == [1]


# ---------- who answered (--by) ----------

def test_by_is_kept_on_each_answer_and_rendered_beside_a_main_agent_guess(project, conn, runner):
    w, row = _asked(conn)
    code, said, row = _answer(w, conn, row, picks=["1=b", "2=A"], by=["1=owner", "2=main_agent"])
    assert code == 0, said
    answers = plan.record_of(row)["answers"]
    assert [(a["k"], a["by"]) for a in answers] == [(1, "owner"), (2, "main_agent")]
    block = plan.answers_block(plan.record_of(row))
    assert block.count(plan.MAIN_AGENT_WORDS) == 1
    assert f"Answer: {answers[1]['answer']}{plan.MAIN_AGENT_WORDS}" in block
    text = plan.render(plan.record_of(row), n=row["n"], date="2026-11-15")
    assert f"  - Answer: {answers[1]['answer']}{plan.MAIN_AGENT_WORDS}" in text
    assert f"  - Answer: {answers[0]['answer']}\n" in text


def test_a_main_agents_typed_words_never_read_as_the_persons_own(project, conn, runner):
    w, row = _asked(conn)
    code, said, row = _answer(w, conn, row, picks=["1=A"], others=["2=with flags"], by=["2=main_agent"])
    assert code == 0, said
    text = plan.render(plan.record_of(row), n=row["n"], date="2026-11-15")
    assert "(the person's own words)" not in text and plan.MAIN_AGENT_WORDS in text
    assert [a["by"] for a in plan.record_of(row)["answers"]] == ["owner", "main_agent"]


def test_no_by_keeps_every_answer_as_it_was(project, conn, runner):
    w, row = _asked(conn)
    code, said, row = _answer(w, conn, row, picks=["1=b"], others=["2=  with   flags "])
    assert code == 0, said
    assert plan.record_of(row)["answers"] == [
        {"k": 1, "question": "Which units come after temperature?", "answer": "Weight", "how": "picked", "letter": "B"},
        {"k": 2, "question": "How does it take its input?", "answer": "with flags", "how": "other", "letter": None}]


@pytest.mark.parametrize("by, word", [
    (["3=owner"], "no question 3"),
    (["1=owner", "1=main_agent"], "more than one"),
    (["1=claude"], "owner or main_agent"),
    (["1"], "--by takes"),
])
def test_a_bad_by_is_refused_with_nothing_changed(project, conn, runner, by, word):
    w, row = _asked(conn)
    code, said, after = _answer(w, conn, row, picks=["1=A", "2=A"], by=by)
    assert code == 2 and word in said, said
    assert plan.record_of(after)["answers"] is None


def test_by_with_best_guess_is_refused():
    record = {"questions": [{"k": 1, "text": "Q", "guess": "A", "options": [{"letter": "A", "text": "x"}]}]}
    found, why = plan.answers_from(record, best_guess=True, by=["1=owner"])
    assert found is None and "--best-guess takes no --by" in why


def test_the_builder_carries_by_after_the_answers():
    from router import page_commands
    task = "sr-20261115-100000-abcd"
    found = page_commands.build({"action": "plan_answer", "task_id": task, "picks": {"1": "A"}, "others": {"2": "words"},
                                 "by": {"1": "owner", "2": "main_agent"}}, {}, source="mcp")
    assert found.args[-8:] == ("--pick", "1=A", "--other", "2=words", "--by", "1=owner", "--by", "2=main_agent")
    assert found.args[:4] == ("plan", "--json", "--source", "mcp")
    plain = page_commands.build({"action": "plan_answer", "task_id": task, "picks": {"1": "A"}}, {})
    assert "--by" not in plain.args
    for bad in ({"1": "claude"}, {"9": "owner"}, {"1": "-x"}, "owner"):
        with pytest.raises(page_commands.Refused):
            page_commands.build({"action": "plan_answer", "task_id": task, "picks": {"1": "A"}, "by": bad}, {})
