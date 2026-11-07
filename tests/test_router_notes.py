"""Brief 30, decisions 1, 2, 7 and 8 (rules 2.43, Router notes): the notes file, its checks and its cap, `sr notes` and
`sr notes save`. The local file is each test's own (conftest points `notes.PATH` at the temp folder); the default is the
repo's tracked one. A secret- or key-shaped value is built at run time from pieces. Every value here is fake."""
import json
import os
import secrets as random_secrets
import stat

import pytest

from router import __main__ as cli
from router import notes, receipt, safety, settings

SIX = ("All agents", "Claude", "ChatGPT", "Grok", "Cursor", "Planner")
SET = ("## All agents\nUse metric units.\n\n## Claude\nKeep it short.\n\n## ChatGPT\n\n## Grok\nName the accounts.\n\n"
       "## Cursor\n\n## Planner\nA yes-or-no question goes to vote.\n")


def _key():
    return "to" + "ken: " + random_secrets.token_hex(8)  # a key shape, built now


# ---------- the default and the file (decision 1) ----------

def test_the_tracked_default_is_the_six_headings_with_one_blank_line_after_each_and_nothing_else():
    assert notes.DEFAULT_PATH.read_text() == "".join(f"## {h}\n\n" for h in SIX)
    found = notes.parse(notes.DEFAULT_PATH.read_text())
    assert found.problem is None and found.state == "blank"
    assert set(found.sections) == {k for k, _ in notes.OLD_SECTIONS}  # lift brief 1: the old file's six; Judges is a piece


def test_while_the_local_file_is_missing_the_router_reads_the_default():
    # lift brief 1, row 8: with no pieces folder and no local file, the notes are blank (nothing is imported or sent)
    assert not notes.PATH.exists() and not notes.PIECES_DIR.exists()
    found = notes.read()
    assert found.default is True and found.state == "blank" and found.text == "" and not notes.PIECES_DIR.exists()


def test_the_local_file_wins_once_it_is_there():
    notes.PATH.write_text(SET)  # lift brief 1, row 8: imported into the pieces at this first read
    found = notes.read()
    assert found.default is False and found.state == "set" and found.pieces and found.imported_at
    assert found.sections["all_agents"] == "Use metric units." and found.sections["chatgpt"] == ""
    assert found.chars == {"all_agents": 17, "claude": 14, "chatgpt": 0, "grok": 18, "cursor": 0, "planner": 34,
                           "judges": 0}


def test_the_gitignore_keeps_the_local_file_out_and_the_default_in(real_git):
    root = safety.REPO_ROOT
    ignored = __import__("subprocess").run(["git", "-C", str(root), "check-ignore", "-q", "config/router-notes.md"])
    kept = __import__("subprocess").run(["git", "-C", str(root), "check-ignore", "-q", "config/router-notes.default.md"])
    assert ignored.returncode == 0 and kept.returncode == 1
    pieces = __import__("subprocess").run(["git", "-C", str(root), "check-ignore", "-q", "config/router-notes/judges.md"])
    assert pieces.returncode == 0  # lift brief 1, row 8: the pieces never go in git


# ---------- the format (decision 2) ----------

def test_sections_in_any_order_trailing_spaces_and_deeper_headings_as_text():
    text = "## Planner  \nsplit it\n\n\n## Claude\t\n\n### A heading of mine\nline\n\n## All agents\nall\n"
    found = notes.parse(text)
    assert found.problem is None
    assert found.sections == {"planner": "split it", "claude": "### A heading of mine\nline", "all_agents": "all"}


def test_blank_lines_at_both_ends_drop_and_a_blank_section_sends_nothing():
    found = notes.parse("## Claude\n\n\n  inside  \n\n\n## Grok\n\n\n")
    assert found.sections == {"claude": "  inside  ", "grok": ""}
    assert notes.part_for(found.sections, "grok") == ("", None)


@pytest.mark.parametrize("text,line,code", [
    ("hello\n## Claude\nx\n", 1, "notes_invalid"),                     # text before the first heading
    ("\n\n## Claude\nx\n## Somebody\ny\n", 5, "notes_invalid"),         # a `## ` line that isn't one of the six
    ("## Claude\nx\n## Grok\ny\n## Claude\nz\n", 5, "notes_invalid"),   # a heading twice
    ("## claude\nx\n", 1, "notes_invalid"),                             # exact headings only
    ("## \nx\n", 1, "notes_invalid"),
])
def test_each_invalid_shape_is_named_by_its_line_never_its_text(text, line, code):
    found = notes.parse(text)
    assert found.state == "invalid" and found.line == line and found.code == code
    assert f"line {line}" in found.problem
    for word in ("hello", "Somebody", "claude", "x\n"):
        assert word not in found.problem


def test_a_key_or_an_env_value_is_named_by_its_line_never_its_value():
    value = "fake-env-value-" + random_secrets.token_hex(6)
    found = notes.parse(f"## All agents\nfine\nmine is {value}\n", secrets=[value])
    assert (found.line, found.code) == (3, "notes_key") and value not in found.problem and "value from .env" in found.problem
    key = _key()
    found = notes.parse(f"## Claude\nok\n\n## Grok\n{key}\n")
    assert (found.line, found.code) == (5, "notes_key") and key not in found.problem and "looks like it holds a key" in found.problem


def test_past_the_cap_is_invalid_and_names_the_numbers(monkeypatch):
    monkeypatch.setattr(settings, "notes_setting", lambda name: (40, "test"))
    found = notes.parse("## Claude\n" + "x" * 40)
    assert found.state == "invalid" and found.line is None and "at most 40" in found.problem
    assert notes.parse("## Claude\n" + "x" * 20).state == "set"


def test_the_cap_and_the_project_cap_live_in_the_tracked_settings():
    doc = json.loads((safety.REPO_ROOT / "config" / "settings.json").read_text())
    assert doc["notes_max"] == 6000 and doc["project_notes_max"] == 20000
    assert settings.notes_setting("notes_max") == (6000, "config/settings.json")


def test_crlf_reads_as_lf():
    found = notes.parse("## Claude\r\nshort\r\n")
    assert found.sections == {"claude": "short"} and "\r" not in found.text


def test_a_file_that_is_not_utf8_is_invalid():
    notes.PATH.write_bytes(b"## Claude\n\xff\xfe\n")
    found = notes.read()
    assert found.state == "invalid" and "UTF-8" in found.problem


# ---------- sr notes and sr notes save (decision 8) ----------

def _run(argv):
    out = receipt.Receipt()
    code = cli._main(argv, "darwin", out)
    return code, out


def test_sr_notes_prints_the_default_with_counts_state_cap_and_hash():
    lines = []
    assert cli.cmd_notes([], out=lines.append) == 0
    shown = "\n".join(lines)
    assert "--- All agents (all-agents.md" in shown and "--- Judges (judges.md" in shown and "blank" in shown
    assert notes.digest("") in shown and "8,000" in shown  # lift brief 1: each piece's cap


def test_sr_notes_json_gives_the_text_counts_and_hash():
    notes.PATH.write_text(SET)
    code, out = _run(["notes", "--json"])
    assert code == 0
    doc = out.document["notes"]
    assert doc["texts"]["grok"] == "Name the accounts." and doc["texts"]["judges"] == "" and doc["state"] == "set"
    assert doc["hash"] == notes.digest(notes.render(notes.read().sections)) and doc["imported_at"]
    assert doc["sections"]["grok"] == 18 and doc["max"] == 8000
    assert doc["grok"] == {"share": 35, "limit": settings.grok_prompt_limit()[0], "line": notes.GROK_SHARE_LINE,
                           "warning": None}
    assert [p["key"] for p in doc["pieces"]] == ["all_agents", "claude", "chatgpt", "grok", "cursor", "planner", "judges"]


def test_save_writes_the_whole_file_mode_600_and_prints_the_counts():
    code, out = _run(["notes", "save", "--json", "--piece", "claude", "--", "Keep it short."])
    assert code == 0, out.message
    piece = notes.PIECES_DIR / "claude.md"
    assert piece.read_text() == "Keep it short." and stat.S_IMODE(os.stat(piece).st_mode) == 0o600
    assert out.extra_any == {} and out.extra["notes"]["state"] == "set"
    assert "Saved the router notes' Claude piece" in out.message


@pytest.mark.parametrize("text,code_word", [
    ("zebra\n## Claude\nx\n", "notes_invalid"),
    ("## Claude\n" + "to" + "ken: " + "0123456789abcdef\n", "notes_key"),
])
def test_save_refuses_with_nothing_written_naming_the_line(text, code_word):
    notes.PATH.write_text(SET)
    notes.read()  # the import
    if code_word == "notes_invalid":  # lift brief 1: a piece is free text; past its cap is its one shape refusal
        text = "zebra " * 2000
    code, out = _run(["notes", "save", "--json", "--piece", "claude", "--", text])
    assert code == 2 and out.code == code_word and ("line" in out.message or "at most" in out.message)
    assert (notes.PIECES_DIR / "claude.md").read_text() == "Keep it short."  # nothing written
    assert "0123456789abcdef" not in out.message and "zebra" not in out.message


def test_expect_refuses_a_file_changed_since():
    code, out = _run(["notes", "save", "--piece", "claude", "--expect", notes.digest(""), "--json", "--", "short"])
    assert code == 0, out.message  # an empty piece's hash while there is none
    code, out = _run(["notes", "save", "--piece", "claude", "--expect", notes.digest("something else"), "--json", "--",
                      "new"])
    assert code == 2 and out.code == "notes_changed" and (notes.PIECES_DIR / "claude.md").read_text() == "short"


def test_a_failure_part_way_leaves_the_old_file(monkeypatch):
    notes.save("old", piece="claude")

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        notes.save("new", piece="claude")
    assert (notes.PIECES_DIR / "claude.md").read_text() == "old" and list(notes.PIECES_DIR.glob(".piece-*")) == []


def test_save_holds_the_notes_lock(monkeypatch):
    held = []

    class Lock:
        def __init__(self, name, **kw):
            held.append(name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False
    monkeypatch.setattr(notes.locks, "held", Lock)
    notes.save("x", piece="judges")
    assert held == ["notes"]


def test_the_text_is_one_argument_after_the_double_dash():
    code, out = _run(["notes", "save", "--json", "--piece", "claude", "--"])
    assert code == 2 and out.code == "usage"
    code, out = _run(["notes", "save", "--json", "--piece", "claude", "--", "a", "extra"])
    assert code == 2 and out.code == "usage"
    code, out = _run(["notes", "save", "--json", "--", "no piece"])
    assert code == 2 and out.code == "usage"  # lift brief 1: a save names its piece
    code, out = _run(["notes", "save", "--json", "--piece", "claude", "--", "--json -h\n"])
    assert code == 0 and (notes.PIECES_DIR / "claude.md").read_text() == "--json -h\n"  # text, never flags
