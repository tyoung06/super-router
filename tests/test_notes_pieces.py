"""Lift brief 1, row 8 (rules 2.60, Router notes; the owner's Q1): the router notes are pieces, one file each in
config/router-notes/ (All agents, Claude, ChatGPT, Cursor, Grok, Planner, Judges), each at most `notes_piece_max`; the
first read that finds no folder imports a valid one-file notes once, section by section, byte for byte, Judges empty,
the old file untouched; an invalid one imports nothing and refuses as today. Judges goes to every check, re-check,
review and attack, after All agents and the agent's own piece, before the router's judge line. Fake values only."""
import hashlib
import json

import pytest

from router import __main__ as cli
from router import notes

OLD = ("## All agents\nAnswer in plain words.\n\n## Claude\nKeep functions short.\n\n## ChatGPT\n\n## Grok\nName the "
       "post.\n\n## Cursor\nBe brief.\n\n## Planner\nTwo pieces at most.\n")


@pytest.fixture
def paths(tmp_path, monkeypatch):
    old, folder = tmp_path / "router-notes.md", tmp_path / "router-notes"
    monkeypatch.setattr(notes, "PATH", old)
    monkeypatch.setattr(notes, "PIECES_DIR", folder)
    return old, folder


# ---------- the import (Q1) ----------

def test_the_import_copies_each_section_byte_for_byte_once_and_leaves_the_old_file(paths):
    old, folder = paths
    old.write_text(OLD)
    before = hashlib.sha256(old.read_bytes()).hexdigest()
    found = notes.read()
    assert found.pieces and found.imported_at and found.problem is None
    want = notes.parse(OLD).sections
    for key, _ in notes.OLD_SECTIONS:
        assert (folder / notes.PIECE_FILES[key]).read_text() == want[key]
    assert (folder / "judges.md").read_text() == "" and found.sections["judges"] == ""
    assert (folder / "chatgpt.md").read_text() == ""  # an empty section stays an empty piece
    record = json.loads((folder / notes.IMPORTED).read_text())
    assert record["sha256"] == before and hashlib.sha256(old.read_bytes()).hexdigest() == before
    old.write_text("## All agents\nchanged later\n")  # never read again
    again = notes.read()
    assert again.sections["all_agents"] == "Answer in plain words." and again.imported_at == found.imported_at


def test_a_missing_section_imports_as_an_empty_piece(paths):
    old, folder = paths
    old.write_text("## Claude\nOnly this.\n")
    found = notes.read()
    assert found.sections["claude"] == "Only this." and (folder / "all-agents.md").read_text() == ""


def test_an_invalid_old_file_imports_nothing_and_refuses_as_today(paths):
    old, folder = paths
    old.write_text("text before any heading\n## Claude\nx\n")
    found = notes.read()
    assert found.problem and "line 1" in found.problem and found.code == "notes_invalid"
    assert not folder.exists()


def test_with_no_old_file_and_no_folder_the_notes_are_blank(paths):
    found = notes.read()
    assert found.state == "blank" and found.problem is None


# ---------- each piece ----------

def test_each_piece_is_capped_and_scanned_by_line(paths, monkeypatch):
    monkeypatch.setattr(notes, "piece_max", lambda: 20)
    with pytest.raises(notes.Refused, match="claude.md is 21 characters; at most 20"):
        notes.save("x" * 21, piece="claude")
    with pytest.raises(notes.Refused, match=r"judges.md line 2 holds a value from \.env"):
        notes.save("fine\nSECRET-VALUE-99", piece="judges", secrets=["SECRET-VALUE-99"])
    with pytest.raises(notes.Refused, match="no router notes piece"):
        notes.save("x", piece="everyone")
    assert not (paths[1] / "claude.md").exists()


def test_a_save_writes_one_piece_and_checks_its_hash(paths):
    found = notes.save("Fail a missing test.", piece="judges")
    assert found.sections["judges"] == "Fail a missing test."
    stale = notes.digest("something else")
    with pytest.raises(notes.Refused, match="changed since you opened it") as e:
        notes.save("x", piece="judges", expect=stale)
    assert e.value.code == "notes_changed"
    notes.save("Better.", piece="judges", expect=notes.digest("Fail a missing test."))
    assert notes.read().sections["judges"] == "Better."


def test_sr_notes_save_needs_a_piece(paths):
    lines = []
    assert cli.cmd_notes(["save"], text="x", out=lines.append) == 2 and "--piece" in lines[0]
    assert cli.cmd_notes(["save"], text="x", piece="claude", out=lines.append) == 0
    assert (paths[1] / "claude.md").read_text() == "x"


def test_the_grok_piece_warns_past_about_a_thousand(paths):
    notes.save("g" * 1001, piece="grok")
    assert notes.view(notes.read())["grok"]["warning"] == notes.GROK_WARNING
    notes.save("g" * 10, piece="grok")
    assert notes.view(notes.read())["grok"]["warning"] is None


# ---------- who gets Judges ----------

SECTIONS = {"all_agents": "Plain words.", "claude": "Short functions.", "judges": "A missing test is a [must]."}


@pytest.mark.parametrize("kind, role", [("check", None), ("recheck", None), ("stage", "review"), ("stage", "attack")])
def test_judges_on_every_judging_call_after_the_notes_and_before_the_routers_line(kind, role):
    text, record = notes.part_for(SECTIONS, "claude", judge=notes.judging(kind, role))
    assert text.index("Short functions.") < text.index(notes.JUDGES_LEAD) < text.index("A missing test is a [must].") \
        < text.index(notes.JUDGE_LINE)
    assert record["sections"]["judges"] == len("A missing test is a [must].") and record["judge"]


@pytest.mark.parametrize("kind, role", [("do", None), ("fix", None), ("stage", "build"), ("stage", "split_plan")])
def test_never_judges_on_any_other_call(kind, role):
    text, _ = notes.part_for(SECTIONS, "claude", judge=notes.judging(kind, role), plan=notes.planning(kind, role))
    assert "A missing test" not in text and notes.JUDGES_LEAD not in text


def test_with_no_judges_the_part_is_byte_for_byte_as_before():
    """Brief 30's layout for every call shape: the notes block, then the judge line, then the planner part."""
    no_judges = {k: v for k, v in SECTIONS.items() if k != "judges"}
    for judge in (False, True):
        for plan in (False, True):
            text, record = notes.part_for({**no_judges, "planner": "Two pieces."}, "claude", judge=judge, plan=plan)
            want = [f"{notes.LEAD}\n{notes.OPEN}\nPlain words.\n\nShort functions.\n{notes.CLOSE}"]
            if judge:
                want.append(notes.JUDGE_LINE)
            if plan:
                want.append("\n".join([notes.PLANNER_LEAD, notes.PLANNER_OPEN, "Two pieces.", notes.PLANNER_CLOSE]))
            assert text == "\n\n".join(want) + "\n\n", (judge, plan)
            assert "judges" not in record["sections"]


# ---------- the task's copy ----------

def test_a_tasks_copy_is_a_folder_unchanged_by_a_mid_task_save(paths, tmp_path):
    notes.save("Short functions.", piece="claude")
    log_folder = tmp_path / "log"
    notes.keep_copy(log_folder, "sr-1", notes.read())
    notes.save("Changed mid-task.", piece="claude")
    text, owner = notes.copy_of(log_folder, {"task_id": "sr-1", "parent": None})
    assert owner == "sr-1" and "Short functions." in text and "Changed mid-task." not in text
    assert (log_folder / "tasks" / "sr-1" / "router-notes" / "claude.md").read_text() == "Short functions."


def test_an_older_tasks_one_file_copy_is_still_sent(tmp_path):
    log_folder = tmp_path / "log"
    (log_folder / "tasks" / "sr-old").mkdir(parents=True)
    (log_folder / "tasks" / "sr-old" / "router-notes.md").write_text("## All agents\nOld words.\n")
    text, _ = notes.copy_of(log_folder, {"task_id": "sr-old", "parent": None})
    assert "Old words." in text
