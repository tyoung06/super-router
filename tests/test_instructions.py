"""Lift brief 1, row 9 (rules 2.60, Project instructions): a project's top-level CLAUDE.md and AGENTS.md are read once at
intake (from the base commit in file mode, else the folder), refused for a key shape or a `.env` value (`instructions_refused`,
the file and line named, never quoted), kept with the task; a call that can read the copy gets one pointer line per
file, a call with no copy gets each inline up to `instructions_max` (20,000) or a line that it was left out; judges get
the note line; a build's change to either is put back, and Land refuses one still there. Real git; fake values."""
import pytest

from router import instructions
from tests.test_copies import git, make_repo


@pytest.fixture
def repo(real_git, tmp_path):
    folder = tmp_path / "garden"
    make_repo(folder, {"CLAUDE.md": "Use pytest.\n", "AGENTS.md": "Small commits.\n", "sub/CLAUDE.md": "never read\n",
                       "app.py": "x = 1\n"})
    return folder


def test_both_top_level_files_are_read_from_the_head_never_a_subfolders(repo):
    (repo / "CLAUDE.md").write_text("edited, not committed\n")  # file mode reads the commit, not the folder
    found = instructions.read_for_task(repo, git_mode=True)
    assert [(f.name, f.text) for f in found] == [("CLAUDE.md", "Use pytest.\n"), ("AGENTS.md", "Small commits.\n")]
    loose = instructions.read_for_task(repo, git_mode=False)
    assert loose[0].text == "edited, not committed\n"


def test_neither_file_reads_nothing(real_git, tmp_path):
    folder = tmp_path / "plain"
    make_repo(folder, {"app.py": "x\n"})
    assert instructions.read_for_task(folder, git_mode=True) == []


def test_a_key_or_an_env_value_refuses_naming_the_file_and_line(repo):
    (repo / "AGENTS.md").write_text("fine\nmine is SECRET-VALUE-77\n")
    git(repo, "commit", "-qam", "secret")
    with pytest.raises(instructions.Refused) as e:
        instructions.read_for_task(repo, git_mode=True, secrets=["SECRET-VALUE-77"])
    assert e.value.code == "instructions_refused" and "AGENTS.md line 2" in str(e.value)
    assert "SECRET-VALUE-77" not in str(e.value)
    (repo / "AGENTS.md").write_text("to" + "ken: " + "0123456789abcdef\n")
    git(repo, "commit", "-qam", "key")
    with pytest.raises(instructions.Refused, match="AGENTS.md line 1 looks like it holds a key"):
        instructions.read_for_task(repo, git_mode=True)


def test_kept_with_the_task_and_recorded(repo, tmp_path):
    found = instructions.read_for_task(repo, git_mode=True)
    record = instructions.keep_copy(tmp_path / "log", "sr-1", found)
    assert record == [{"file": "CLAUDE.md", "chars": 12, "sha256": instructions.digest("Use pytest.\n")},
                      {"file": "AGENTS.md", "chars": 15, "sha256": instructions.digest("Small commits.\n")}]
    again = instructions.copy_of(tmp_path / "log", {"task_id": "sr-1", "parent": None})
    assert [(f.name, f.text) for f in again] == [("CLAUDE.md", "Use pytest.\n"), ("AGENTS.md", "Small commits.\n")]


FOUND = [instructions.File("CLAUDE.md", "Use pytest.\n"), instructions.File("AGENTS.md", "Small commits.\n")]


def test_a_call_in_the_copy_gets_one_pointer_line_per_file():
    block, sent = instructions.block_for(FOUND, in_copy=True, judge=False)
    assert block == ("This project has CLAUDE.md (12 characters) in your folder. Read it before you start.\n"
                     "This project has AGENTS.md (15 characters) in your folder. Read it before you start.\n"
                     + instructions.WIN_LINE)
    assert sent == {"CLAUDE.md": "pointer", "AGENTS.md": "pointer"}


def test_a_call_with_no_copy_gets_each_inline_up_to_the_cap(monkeypatch):
    block, sent = instructions.block_for(FOUND, in_copy=False, judge=False)
    assert "===== CLAUDE.md (the project's) =====\nUse pytest.\n===== end CLAUDE.md =====" in block
    assert sent == {"CLAUDE.md": "inline", "AGENTS.md": "inline"}
    monkeypatch.setattr(instructions, "max_chars", lambda: 13)
    block, sent = instructions.block_for(FOUND, in_copy=False, judge=False)
    assert sent == {"CLAUDE.md": "inline", "AGENTS.md": "left_out"}
    assert instructions.left_out_line("AGENTS.md", 31204) == "AGENTS.md left out: 31,204 characters, past 13"


def test_judges_get_the_note_line_and_none_without_files():
    block, _ = instructions.block_for(FOUND, in_copy=True, judge=True)
    assert block.endswith(instructions.JUDGE_LINE)
    assert instructions.JUDGE_LINE == "Not following the project's CLAUDE.md or AGENTS.md is a [note], never a [must]."
    assert instructions.block_for([], in_copy=True, judge=True) == ("", None)


def test_the_files_the_router_puts_back():
    assert instructions.NAMES == ("CLAUDE.md", "AGENTS.md")
    assert instructions.PUT_BACK_LINE == "CLAUDE.md or AGENTS.md was changed by the build; the router put it back (it is yours)."


# ---------- end to end: a file-mode route on a project with both files ----------

from router import log, projects  # noqa: E402
from tests.test_filemode_flow import BUILD, CopyWorker, conn, route, runner  # noqa: E402,F401 (fixtures)
from tests.test_relay import Chat  # noqa: E402


@pytest.fixture
def project(real_git, tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "REGISTRY_PATH", tmp_path / "config" / "projects.json")
    monkeypatch.setattr(projects, "TESTS_PATH", tmp_path / "config" / "project_tests.json")
    folder = tmp_path / "garden"
    make_repo(folder, {"calc.py": "def add(a, b):\n    return a - b\n", "CLAUDE.md": "Use pytest.\n",
                       "AGENTS.md": "Small commits.\n"})
    projects.add("garden", str(folder))
    git(folder, "add", "HANDOFF.md")
    git(folder, "commit", "-q", "-m", "handoff")
    return folder


def test_the_builder_gets_pointers_the_checker_inline_and_the_row_keeps_them(project, conn, runner):
    edits = dict(BUILD[1], **{"CLAUDE.md": "Changed by the build.\n"})
    worker, chat = CopyWorker((BUILD[0], edits)), Chat("PASS")
    code, out, row = route(conn, worker=worker, chatgpt=chat)
    assert code == 0, out
    build = worker.calls[0]["prompt"]
    assert "This project has CLAUDE.md (12 characters) in your folder. Read it before you start." in build
    assert "Use pytest." not in build  # a pointer, never the text, on a call that can read its copy
    check = chat.prompts[0]
    assert "===== CLAUDE.md (the project's) =====\nUse pytest.\n===== end CLAUDE.md =====" in check
    assert instructions.JUDGE_LINE in check
    assert [r["file"] for r in log.instructions_of(log.get_task(conn, row["task_id"]))] == ["CLAUDE.md", "AGENTS.md"]
    assert instructions.PUT_BACK_LINE in out  # the build's change to CLAUDE.md went back
    changed = [c["path"] for c in log.project_files_of(log.get_task(conn, row["task_id"]))["changed"]]
    assert "CLAUDE.md" not in changed


def test_a_project_with_neither_file_sends_nothing_new(real_git, tmp_path, monkeypatch, conn, runner):
    monkeypatch.setattr(projects, "REGISTRY_PATH", tmp_path / "config" / "projects.json")
    monkeypatch.setattr(projects, "TESTS_PATH", tmp_path / "config" / "project_tests.json")
    folder = tmp_path / "garden"
    make_repo(folder, {"calc.py": "def add(a, b):\n    return a - b\n"})
    projects.add("garden", str(folder))
    git(folder, "add", "HANDOFF.md")
    git(folder, "commit", "-q", "-m", "handoff")
    worker = CopyWorker(BUILD)
    code, out, row = route(conn, worker=worker)
    assert "This project has" not in worker.calls[0]["prompt"] and log.instructions_of(log.get_task(conn, row["task_id"])) is None


def test_land_refuses_a_change_that_still_touches_claude_md(project, conn, runner):
    from router import __main__ as cli
    from router import copies
    from tests.test_relay import CONFIG
    code, out, row = route(conn, worker=CopyWorker(BUILD), chatgpt=Chat("PASS"))
    found = log.project_files_of(log.get_task(conn, row["task_id"]))
    (copies.folder_of(row["task_id"]) / "CLAUDE.md").write_text("forged after the put-back\n")
    log.update_project_files(conn, row["task_id"], changed=found["changed"] + [{"path": "CLAUDE.md", "status": "changed",
                                                                                "plus": 1, "minus": 1}])
    lines = []
    code = cli.cmd_land([row["task_id"]], conn=conn, config=CONFIG, verb="land", out=lines.append)
    assert code == 2 and "CLAUDE.md is yours" in "\n".join(lines)
    assert (project / "CLAUDE.md").read_text() == "Use pytest.\n" and git(project, "status", "--porcelain").decode().strip() == ""
