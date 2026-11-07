"""Lift brief 1, row 7 (rules 2.60, Limits): tests after a build and a Test have 600 s; a copy holds up to 20,000 files and
1 GiB, counted on what git tracks (10 MB a file and 500 changed, as before); and the change, its diff, the snapshots and
Land skip what the project's `.gitignore` ignores, read from the task's base commit, never from the copy, so a builder's
edit to `.gitignore` never hides a file. With no `.gitignore` at the base, Turn on undo's standard lines apply, in the
copy's own history only, never written into the copy. Real git in temp folders; every value is fake."""
import os

from router import copies, projgit, projtest, testrun
from tests.test_copies import make_repo


def test_the_new_limits():
    assert testrun.TIMEOUT == 600 and projtest.TIMEOUT == 600
    assert copies.MAX_FILES == 20_000 and copies.MAX_BYTES == 1024 ** 3
    assert copies.MAX_FILE_BYTES == 10 * 1024 * 1024 and copies.MAX_CHANGED == 500


def test_an_ignored_venv_is_never_in_the_change_or_a_snapshot(real_git, tmp_path):
    folder = tmp_path / "project"
    head = make_repo(folder, {".gitignore": ".venv/\n__pycache__/\n", "soil.py": "x = 1\n"})
    copies.make("sr-v", folder, head)
    copy = copies.folder_of("sr-v")
    (copy / ".venv" / "bin").mkdir(parents=True)
    (copy / ".venv" / "bin" / "pip").write_text("#!/bin/sh\n")
    os.symlink("/usr/bin/python3", copy / ".venv" / "bin" / "python")  # a venv is full of links
    (copy / "soil.py").write_text("x = 2\n")
    assert copies.problem_before_call("sr-v") is None
    found = copies.change("sr-v", "after-c1")
    assert found.problem is None and [c["path"] for c in found.changed] == ["soil.py"]
    assert ".venv" not in found.diff
    assert all(not p.startswith(".venv/") for p, _ in copies.files_at("sr-v", "after-c1"))


def test_a_builders_gitignore_edit_never_hides_a_file(real_git, tmp_path):
    folder = tmp_path / "project"
    head = make_repo(folder, {".gitignore": ".venv/\n", "src/x.py": "a\n"})
    copies.make("sr-g", folder, head)
    copy = copies.folder_of("sr-g")
    (copy / ".gitignore").write_text(".venv/\nsrc/\nnew.txt\n")
    (copy / "src" / "x.py").write_text("b\n")
    (copy / "new.txt").write_text("hello\n")
    found = copies.change("sr-g", "after-c1")
    assert [c["path"] for c in found.changed] == [".gitignore", "new.txt", "src/x.py"]


def test_with_no_gitignore_the_standard_lines_apply_and_no_file_is_written(real_git, tmp_path):
    folder = tmp_path / "project"
    head = make_repo(folder, {"app.py": "print(1)\n"})
    copies.make("sr-n", folder, head)
    copy = copies.folder_of("sr-n")
    assert not (copy / ".gitignore").exists()
    (copy / "node_modules" / "left").mkdir(parents=True)
    (copy / "node_modules" / "left" / "index.js").write_text("x\n")
    (copy / "app.py").write_text("print(2)\n")
    found = copies.change("sr-n", "after-c1")
    assert [c["path"] for c in found.changed] == ["app.py"]
    assert set(projgit.GITIGNORE_LINES) <= set(copies.ignore_rules("sr-n").splitlines())
    assert not (copy / ".gitignore").exists()


def test_a_tracked_file_the_rules_would_ignore_stays_in_every_snapshot(real_git, tmp_path):
    folder = tmp_path / "project"
    head = make_repo(folder, {".gitignore": "*.log\n", "keep.log": "tracked anyway\n", "a.txt": "a\n"})
    copies.make("sr-t", folder, head)
    copy = copies.folder_of("sr-t")
    (copy / "keep.log").write_text("changed\n")
    (copy / "new.log").write_text("ignored\n")
    found = copies.change("sr-t", "after-c1")
    assert [c["path"] for c in found.changed] == ["keep.log"]


def test_sizes_count_only_what_git_tracks(real_git, tmp_path, monkeypatch):
    folder = tmp_path / "project"
    head = make_repo(folder, {".gitignore": "big/\n", "a.txt": "a\n"})
    (folder / "big").mkdir()
    (folder / "big" / "huge.bin").write_bytes(b"x" * 5000)  # ignored: never counted
    monkeypatch.setattr(copies, "MAX_BYTES", 4000)
    copies.make("sr-s", folder, head)  # fits
    assert copies.exists("sr-s")


def test_one_file_past_the_file_limit_is_refused(real_git, tmp_path, monkeypatch):
    folder = tmp_path / "project"
    head = make_repo(folder, {f"f{i}.txt": "x\n" for i in range(4)})
    monkeypatch.setattr(copies, "MAX_FILES", 3)
    try:
        copies.make("sr-big", folder, head)
        raise AssertionError("not refused")
    except copies.TooBig as e:
        assert "4 files" in str(e)
