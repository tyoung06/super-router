"""Lift brief 1, row 10 (rules 2.60, Playbooks): the owner's skills added one by name as a snapshot of SKILL.md's text
alone, never a money skill (every gmgn-*, the money words as whole words, `never_skill`), at most 30,000 characters,
each with a slash command that clashes with nothing; per task by `--playbook` (up to 3, with the project's defaults,
`none` dropping them, 60,000 together), copied with the task; planners and builders get it after the task, judges with
the note line, never Grok, Jev, a vote, memory or `--from`. Fixture skills are invented, in a temp folder."""
import json
import os
from pathlib import Path

import pytest

from router import __main__ as cli
from router import playbooks, settings


@pytest.fixture
def skills(tmp_path, monkeypatch):
    home = tmp_path / "skills"
    monkeypatch.setattr(playbooks, "SKILLS_DIR", home)
    monkeypatch.setattr(playbooks, "DIR", tmp_path / "playbooks")
    local = tmp_path / "settings.local.json"
    local.write_text("{}")
    monkeypatch.setattr(settings, "LOCAL_PATH", local)

    def make(name, text, extra=()):
        folder = home / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(text)
        for f in extra:
            (folder / f).write_text("x")
        return folder
    return make


BREAK_UI = "---\nname: break-ui\n---\nFeed the UI its worst-case data and report what broke.\n"


def test_add_snapshots_skill_md_alone_and_names_the_files_left_out(skills):
    skills("break-ui", BREAK_UI, extra=("worst.json", "notes.md"))
    record = playbooks.add("break-ui")
    snap = playbooks.DIR / "break-ui.md"
    assert snap.read_text() == BREAK_UI and oct(os.stat(snap).st_mode & 0o777) == "0o600"
    assert record["command"] == "/break-ui" and record["chars"] == len(BREAK_UI) and record["sha256"]
    assert record["left_out"] == ["notes.md", "worst.json"] and record["added_at"]
    assert [p["name"] for p in playbooks.listing()] == ["break-ui"]


def test_a_readd_updates_the_snapshot(skills):
    folder = skills("break-ui", BREAK_UI)
    playbooks.add("break-ui")
    (folder / "SKILL.md").write_text(BREAK_UI + "And list each fix.\n")
    playbooks.add("break-ui")
    assert (playbooks.DIR / "break-ui.md").read_text().endswith("And list each fix.\n")


@pytest.mark.parametrize("name, text, why", [
    ("gmgn-swap", "Trade tokens.", "a money skill"),
    ("gmgn-anything", "Charts only.", "a money skill"),
    ("token-buy", "x", "a money skill"),
    ("helper", "---\nname: helper\ndescription: Use it to SELL coins.\n---\nCharts.\n", "a money skill"),
    ("helper", "---\nname: helper\ndescription: >\n  Charts, and it can\n  swap tokens.\nlicense: x\n---\nOk.\n",
     "a money skill"),  # a description over several lines is read whole
    ("helper", "Use it to SELL coins.", "a money skill"),  # no front matter: the whole text is the description
    ("helper", "---\nname: helper\ndescription: Charts.\n---\nKeep the wallets apart.\n", "a money skill"),
    ("helper", "---\nname: helper\ndescription: Charts.\n---\nNever print a Private Key.\n", "a money skill"),
    ("Bad_Name", "x", "a name is lower-case letters, digits and dashes"),
])
def test_every_money_skill_and_bad_name_is_refused_with_nothing_written(skills, name, text, why):
    if name != "Bad_Name":
        skills(name, text)
    with pytest.raises(playbooks.Refused, match=why) as e:
        playbooks.add(name)
    assert e.value.code == "playbook_refused" and not (playbooks.DIR / f"{name}.md").exists()


def test_buy_sell_and_swap_in_the_body_alone_are_not_money(skills):
    # lift brief 1, L4 (the owner's option A, 6 Nov): break-ui says "swap the fixture"; the money words count in the name
    # and the description line, wallet and "private key" anywhere
    skills("break-ui", "---\nname: break-ui\ndescription: Try to break a piece of UI.\n---\n"
                       "Swap the fixture at the data boundary. A Buy button with a long label. Sell-by dates.\n")
    assert playbooks.add("break-ui")["command"] == "/break-ui"


def test_words_inside_other_words_are_not_money(skills):
    skills("upbuying", "A bus stop buyable? Swapped out walletless.")  # none is a whole money word
    assert playbooks.add("upbuying")["command"] == "/upbuying"


def test_never_skill_adds_words_and_a_bad_value_refuses_every_add(skills):
    skills("garden", "Water the seedlings daily.")
    settings.set_local_keys({"never_skill": ["seedlings"]})
    with pytest.raises(playbooks.Refused, match="never_skill"):
        playbooks.add("garden")
    settings.set_local_keys({"never_skill": "not a list"})
    with pytest.raises(playbooks.Refused, match="never_skill"):
        playbooks.add("garden")


def test_past_the_cap_a_link_a_key_or_an_env_value_is_refused(skills, monkeypatch):
    skills("big", "x" * 30_001)
    with pytest.raises(playbooks.Refused, match="30,001 characters; at most 30,000"):
        playbooks.add("big")
    folder = skills("linked", "x")
    (folder / "SKILL.md").unlink()
    os.symlink("/etc/hosts", folder / "SKILL.md")
    with pytest.raises(playbooks.Refused, match="a link"):
        playbooks.add("linked")
    skills("keyed", "to" + "ken: " + "0123456789abcdef\n")
    with pytest.raises(playbooks.Refused, match="line 1 looks like it holds a key"):
        playbooks.add("keyed")
    skills("envd", "uses SECRET-VALUE-55\n")
    with pytest.raises(playbooks.Refused, match=r"line 1 holds a value from \.env"):
        playbooks.add("envd", secrets=["SECRET-VALUE-55"])
    with pytest.raises(playbooks.Refused, match="no skill"):
        playbooks.add("missing")


def test_a_command_never_clashes(skills):
    skills("break-ui", BREAK_UI)
    skills("animate", "Animate it.")
    playbooks.add("break-ui")
    playbooks.add("animate")
    playbooks.set_command("break-ui", "/bu")
    assert playbooks.listing()[1]["command"] == "/bu"
    for word, why in (("/plan", "the page's own"), ("/model", "the page's own"), ("/versus", "a team's name"),
                      ("/animate", "animate's"), ("bu", "starts with /"), ("/Bad", "lower-case")):
        with pytest.raises(playbooks.Refused, match=why):
            playbooks.set_command("break-ui", word)


def test_remove(skills):
    skills("break-ui", BREAK_UI)
    playbooks.add("break-ui")
    playbooks.remove("break-ui")
    assert playbooks.listing() == [] and not (playbooks.DIR / "break-ui.md").exists()


# ---------- per task ----------

def test_a_tasks_playbooks_join_the_project_defaults_at_most_three(skills):
    for name in ("a1", "a2", "a3", "a4"):
        skills(name, f"Playbook {name}.")
        playbooks.add(name)
    playbooks.set_project("garden", ["a1", "a2"])
    assert [p.name for p in playbooks.for_task(["a3"], project="garden")] == ["a1", "a2", "a3"]
    assert [p.name for p in playbooks.for_task(["a1", "a3"], project="garden")] == ["a1", "a2", "a3"]  # once each
    assert [p.name for p in playbooks.for_task(["none", "a4"], project="garden")] == ["a4"]
    with pytest.raises(playbooks.Refused, match="at most 3") as e:
        playbooks.for_task(["a3", "a4"], project="garden")
    assert e.value.code == "usage"
    with pytest.raises(playbooks.Refused, match="no playbook named"):
        playbooks.for_task(["zz"], project=None)
    playbooks.set_project("garden", [])
    assert playbooks.for_task([], project="garden") == []


def test_all_of_a_tasks_playbooks_at_most_sixty_thousand(skills, monkeypatch):
    for name in ("b1", "b2", "b3"):
        skills(name, "y" * 25_000)
        playbooks.add(name)
    with pytest.raises(playbooks.Refused, match="75,000 characters together; at most 60,000"):
        playbooks.for_task(["b1", "b2", "b3"], project=None)


def test_the_task_keeps_its_own_copy(skills, tmp_path):
    skills("break-ui", BREAK_UI)
    playbooks.add("break-ui")
    found = playbooks.for_task(["break-ui"], project=None)
    record = playbooks.keep_copy(tmp_path / "log", "sr-1", found)
    assert record == [{"name": "break-ui", "command": "/break-ui", "chars": len(BREAK_UI),
                       "sha256": playbooks.digest(BREAK_UI)}]  # lift brief 2, row 1: the command too
    (playbooks.DIR / "break-ui.md").write_text("changed mid-task")
    again = playbooks.copy_of(tmp_path / "log", {"task_id": "sr-1", "parent": None})
    assert again[0].text == BREAK_UI


# ---------- who gets what ----------

FOUND = [playbooks.Playbook("break-ui", BREAK_UI)]


def test_a_builder_and_a_planner_get_the_block_a_judge_the_note_and_never_grok_or_a_vote():
    build = playbooks.block_for(FOUND, agent="claude", kind="do", role=None)
    assert build == "PLAYBOOK: break-ui\n" + BREAK_UI.rstrip("\n")
    assert playbooks.block_for(FOUND, agent="claude", kind="stage", role="split_plan") == build
    judge = playbooks.block_for(FOUND, agent="chatgpt", kind="check", role=None)
    assert judge == build + "\n" + playbooks.JUDGE_LINE
    assert playbooks.JUDGE_LINE == "The person asked the builder to follow this playbook; a breach is a [note], never a [must]."
    assert playbooks.block_for(FOUND, agent="grok", kind="do", role=None) == ""
    assert playbooks.block_for(FOUND, agent="claude", kind="stage", role="vote") == ""
    assert playbooks.block_for([], agent="claude", kind="do", role=None) == ""


def test_sr_playbooks_lists_and_adds(skills):
    skills("break-ui", BREAK_UI)
    lines = []
    assert cli.cmd_playbooks(["add", "break-ui"], out=lines.append) == 0
    assert cli.cmd_playbooks([], out=lines.append) == 0 and any("/break-ui" in line for line in lines)
    skills("gmgn-swap", "x")
    lines.clear()
    assert cli.cmd_playbooks(["add", "gmgn-swap"], out=lines.append) == 2 and "Refused" in lines[0]


# ---------- end to end: a routed task with --playbook ----------

from router import log  # noqa: E402
from tests.test_loop import Scripted  # noqa: E402
from tests.test_relay import Chat  # noqa: E402
from tests.test_takeover_run import _route  # noqa: E402


def test_the_do_prompt_holds_the_playbook_once_after_the_task_and_the_check_the_note(skills, monkeypatch):
    skills("break-ui", BREAK_UI)
    playbooks.add("break-ui")
    monkeypatch.setattr(cli, "PLAYBOOK_FLAGS", ("break-ui",))
    conn = log.init_db(cli.DB_PATH)
    worker, chat = Scripted("<button>Water the plants</button>"), Chat("PASS")
    task = 'Make a one-line HTML button that shows the label "Water the plants".'
    code, out, row, *_ = _route(conn, task, "code", worker=worker, chat=chat)
    assert code == 0, out
    do = worker.prompts[0]
    assert do.count("PLAYBOOK: break-ui") == 1 and do.index(task) < do.index("PLAYBOOK: break-ui")
    check = chat.prompts[0]
    assert "PLAYBOOK: break-ui" in check and playbooks.JUDGE_LINE in check
    assert log.playbooks_of(log.get_task(conn, row["task_id"]))[0]["name"] == "break-ui"
    conn.close()


def test_a_bad_playbook_is_refused_before_jev_with_nothing_written(skills, monkeypatch):
    monkeypatch.setattr(cli, "PLAYBOOK_FLAGS", ("missing",))
    conn = log.init_db(cli.DB_PATH)
    lines = []
    from tests.test_takeover_run import CONFIG, ROSTER  # noqa: F401
    from tests.helpers import fake_label
    from tests.test_routing_availability import jev
    code = cli.cmd_route("a task", conn=conn, config=__import__("tests.test_relay", fromlist=["CONFIG"]).CONFIG,
                         roster=ROSTER, environ={}, settings_paths=[], label=fake_label(jev("code")), post=None,
                         worker=None, out=lines.append)
    assert code == 2 and "no playbook named missing" in "\n".join(lines) and log.recent_tasks(conn) == []
    conn.close()


# ---------- lift brief 2, row 1: the whole text only on show (friction, L4) ----------

def test_the_log_json_carries_name_command_chars_and_hash_and_only_show_carries_the_text(skills, monkeypatch):
    from router import jsonview
    skills("break-ui", BREAK_UI)
    playbooks.add("break-ui")
    monkeypatch.setattr(cli, "PLAYBOOK_FLAGS", ("break-ui",))
    conn = log.init_db(cli.DB_PATH)
    code, out, row, *_ = _route(conn, "Make a button.", "code", worker=Scripted("<button>x</button>"), chat=Chat("PASS"))
    assert code == 0, out
    row = log.get_task(conn, row["task_id"])
    listed = jsonview.task_view(conn, row)["playbooks"]
    assert listed == [{"name": "break-ui", "command": "/break-ui", "chars": len(BREAK_UI),
                       "sha256": playbooks.digest(BREAK_UI)}]
    shown = jsonview.show_view(conn, row)["playbooks"]
    assert shown[0]["text"] == BREAK_UI and shown[0]["command"] == "/break-ui"
    conn.close()
