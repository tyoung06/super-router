"""MCP brief 2, row 4: `put_file`. The main agent writes a file in its folder's `outbox/`; the server takes the name
only, copies the file into its own staging folder, hashes the copy, compares its size, lines, SHA-256 and head with the
call's, and sends `project files --file <the copy>`, never the drop folder. The staging folder is gone after. Fakes only."""
import hashlib
import json
import os

import pytest

from router import mcp_server as ms
from router import mcp_tools as mt
from router import page_commands
from tests import mcp_stdio as kit
from tests.test_mcp_server import call, server

P = kit.PROJECT
TEXT = "# Brief: the herb bed\n\n" + "".join(f"Section {i}: water the basil, then the thyme.\n" for i in range(200))


def facts(text=TEXT, **over):
    data = text.encode("utf-8")
    found = {"name": "BRIEF-herbs.md", "bytes": len(data), "lines": text.count("\n"),
             "sha256": hashlib.sha256(data).hexdigest(), "head": text[:mt.HEAD_MAX]}
    found.update(over)
    return found


@pytest.fixture
def session(tmp_path, monkeypatch):
    folder = tmp_path / "session"
    (folder / "outbox").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(folder))
    return folder


def _srv(answer=None, seen_copy=None):
    def ran(args):
        if seen_copy is not None and "--file" in args:
            path = args[args.index("--file") + 1]
            seen_copy.append((path, open(path, "rb").read(), oct(os.stat(path).st_mode & 0o777)))
        return answer(args) if answer else (0, kit.envelope(0, message="Added", project={
            "name": P, "commit": "c0ffee1234567890", "files": ["BRIEF-herbs.md"]}))
    runs = kit.FakeRuns(answer=ran)
    srv, out, seen, notes = server(runs=runs)
    srv.tick, srv.action_wait, srv.pause = 0, 0, lambda seconds: None
    return srv, out, runs


def _put(srv, out, given, rid=1):
    found = call(srv, out, "put_file", given, rid=rid)["result"]
    return found["isError"], found["content"][0]["text"]


def test_a_match_puts_the_staged_copy_in_and_the_staging_folder_is_gone_after(session):
    (session / "outbox" / "BRIEF-herbs.md").write_text(TEXT)
    copies = []
    srv, out, runs = _srv(seen_copy=copies)
    failed, said = _put(srv, out, facts())
    assert not failed, said
    assert len(runs.started) == 1
    args = runs.started[0]
    assert args[:5] == ["project", "files", "--json", P, "--file"] and len(args) == 6
    staged = args[5]
    assert ms.staged(staged, srv.sr.staging) and staged.endswith("/BRIEF-herbs.md")
    assert copies == [(staged, TEXT.encode("utf-8"), "0o600")]
    assert not os.path.exists(os.path.dirname(staged))  # removed after the run ended
    assert "c0ffee1" in said and "BRIEF-herbs.md" in said


@pytest.mark.parametrize("over", [{"bytes": len(TEXT.encode()) + 1}, {"lines": TEXT.count("\n") - 1},
                                  {"sha256": "0" * 64}, {"head": "# Brief: the herb bad"},
                                  {"head": TEXT[:200]}])
def test_each_fact_one_off_is_refused_and_nothing_runs(session, over):
    (session / "outbox" / "BRIEF-herbs.md").write_text(TEXT)
    srv, out, runs = _srv()
    failed, said = _put(srv, out, facts(**over))
    assert failed and "wrong_facts" in said and runs.started == []
    assert list(srv.sr.staging.glob("*")) == [] if srv.sr.staging.exists() else True


def test_a_link_a_subfolder_a_dot_name_and_a_binary_file_are_refused(session, tmp_path):
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text(TEXT)
    (session / "outbox" / "linked.md").symlink_to(elsewhere)
    (session / "outbox" / "sub").mkdir()
    (session / "outbox" / "sub" / "x.md").write_text(TEXT)
    (session / "outbox" / ".env").write_text("KEY=x\n")
    (session / "outbox" / "seed.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00")
    srv, out, runs = _srv()
    for rid, (name, word) in enumerate((("linked.md", "link"), ("sub/x.md", "folder"), ("sub", "plain file"),
                                        (".env", "."), ("seed.png", "text"), ("missing.md", "not in"), ("..", ".")), 1):
        failed, said = _put(srv, out, facts(name=name), rid=rid)
        assert failed and "bad_file" in said and word in said, (name, said)
    assert runs.started == []


def test_a_file_past_1_mb_is_refused(session):
    big = "x" * (1_000_001)
    (session / "outbox" / "big.md").write_text(big)
    srv, out, runs = _srv()
    failed, said = _put(srv, out, facts(big, name="big.md", head=big[:mt.HEAD_MAX]))
    assert failed and "bad_file" in said and "1 MB" in said and runs.started == []


def test_a_name_already_in_the_project_comes_back_as_the_routers_refusal(session):
    (session / "outbox" / "BRIEF-herbs.md").write_text(TEXT)
    refused = kit.envelope(2, reason_code="project_refused",
                           message="BRIEF-herbs.md is already in the folder; a file is never overwritten")
    srv, out, runs = _srv(answer=lambda args: (2, refused))
    failed, said = _put(srv, out, facts())
    assert failed and "project_refused" in said and "never overwritten" in said
    assert not any(srv.sr.staging.iterdir())  # the copy is gone after a refusal too


def test_the_main_agents_file_changed_after_its_hash_is_refused_since_the_copy_is_hashed(session):
    (session / "outbox" / "BRIEF-herbs.md").write_text(TEXT)
    given = facts()
    (session / "outbox" / "BRIEF-herbs.md").write_text(TEXT.replace("thyme", "mint", 1))
    srv, out, runs = _srv()
    failed, said = _put(srv, out, given)
    assert failed and "wrong_facts" in said and runs.started == []


def test_without_claude_project_dir_there_is_no_outbox(monkeypatch):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    srv, out, runs = _srv()
    failed, said = _put(srv, out, facts())
    assert failed and "no_outbox" in said and runs.started == []


def test_the_builder_takes_only_the_staging_root_from_mcp_and_never_from_the_page(tmp_path):
    staging = tmp_path / "run" / "mcp" / "outbox"
    folder = staging / "0123456789abcdef"
    folder.mkdir(parents=True)
    (folder / "BRIEF.md").write_text("x\n")
    request = {"action": "project_files", "name": P, "files": [str(folder / "BRIEF.md")], "staging": str(staging)}
    found = page_commands.build(dict(request), {"drop_folder": "/nowhere"}, source="mcp")
    assert found.args == ("project", "files", "--json", P, "--file", str(folder / "BRIEF.md"))
    with pytest.raises(page_commands.Refused):
        page_commands.build(dict(request), {"drop_folder": "/nowhere"})  # the page never names a staging root
    with pytest.raises(page_commands.Refused):  # mcp never takes the drop folder
        page_commands.build({"action": "project_files", "name": P, "files": ["/nowhere/BRIEF.md"]},
                            {"drop_folder": "/nowhere"}, source="mcp")


def test_the_ledger_keeps_the_files_facts_never_its_text(session):
    (session / "outbox" / "BRIEF-herbs.md").write_text(TEXT)
    srv, out, runs = _srv()
    _put(srv, out, facts())
    raw = srv.sr.ledger.path.read_text()
    assert "water the basil" not in raw and "BRIEF-herbs" not in raw
    line = json.loads(raw.splitlines()[-1])
    assert line["tool"] == "put_file" and line["facts"]["sha256"] == facts()["sha256"]
