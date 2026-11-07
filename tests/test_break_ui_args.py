"""Cleanup 3, row 4 (L3-6): `scripts/break_ui.py` reads its arguments with argparse. `-h`/`--help` prints the usage and
exits 0 having written nothing; no argument, a `--base` with no number, or an OUT_DIR starting with `-` exits 2 having
written nothing. Run in-process from a temporary folder (the suite starts no real process); nothing is built."""
import pytest

from scripts import break_ui


@pytest.fixture
def empty(tmp_path, monkeypatch):
    here = tmp_path / "here"  # the suite's own settings live in tmp_path; this folder starts empty
    here.mkdir()
    monkeypatch.chdir(here)
    monkeypatch.setattr(break_ui, "build", lambda out: pytest.fail("build ran"))
    monkeypatch.setattr(break_ui, "serve", lambda *a, **k: pytest.fail("serve ran"))
    return here


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_prints_the_usage_exits_0_and_writes_nothing(empty, capsys, flag):
    with pytest.raises(SystemExit) as stop:
        break_ui.main([flag])
    assert stop.value.code == 0
    usage = capsys.readouterr().out
    assert "OUT_DIR" in usage and "--serve" in usage and "--base" in usage
    assert list(empty.iterdir()) == []


@pytest.mark.parametrize("argv", [[], ["out", "--base"], ["out", "--base", "x"], ["--", "-out"]])
def test_a_bad_command_line_exits_2_and_writes_nothing(empty, capsys, argv):
    with pytest.raises(SystemExit) as stop:
        break_ui.main(argv)
    assert stop.value.code == 2
    assert list(empty.iterdir()) == []


def test_the_parse_of_out_dir_serve_and_base():
    args = break_ui.parse_args(["OUT", "--serve", "--base", "8900"])
    assert (args.out_dir, args.serve, args.base) == ("OUT", True, 8900)
    args = break_ui.parse_args(["OUT"])
    assert (args.out_dir, args.serve, args.base) == ("OUT", False, 8800)
