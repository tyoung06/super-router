"""MCP cleanup, row 4 (C9): the evening check and the folder's `--check` warn, never refuse, when Remote Control
isn't set to connect at start in the user's settings (`remoteControlAtStartup`, read only from `$CLAUDE_CONFIG_DIR` or
`~/.claude`): the morning push would reach only the Mac. The suite's own settings say true (conftest). Fakes only."""
import json

import pytest

from router import evening
from tests.test_auto_run import _approved, _route_plan
from tests.test_evening import NIGHT, _on, tests_pass  # noqa: F401 (fixture)
from tests.test_filemode_flow import conn, project, runner  # noqa: F401 (fixtures)
from tests.test_main_agent_folder import places, run  # noqa: F401 (fixture)

WARNING = ("Remote Control isn't set to connect at start: the morning push will reach only the Mac (`/config` → Enable "
           "Remote Control for all sessions).")


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    folder = tmp_path / "claude-config"
    folder.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    monkeypatch.setattr(evening, "SETTINGS", None)  # read through the environment, as at run time
    return folder


@pytest.mark.parametrize("text,warned", [('{"remoteControlAtStartup": true}', False),
                                         ('{"remoteControlAtStartup": false}', True),
                                         ('{"theme": "dark"}', True),
                                         ('{"remoteControlAtStartup": "true"}', True),
                                         ("not json", True),
                                         (None, True)])
def test_the_warning_by_what_the_users_settings_say(config_dir, text, warned):
    if text is not None:
        (config_dir / "settings.json").write_text(text)
    assert evening.remote_control() == (WARNING if warned else None)


def test_without_claude_config_dir_it_reads_the_home_folders(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(evening, "SETTINGS", None)
    monkeypatch.setattr(evening.Path, "home", lambda: tmp_path)
    assert evening.settings_path() == tmp_path / ".claude" / "settings.json"
    assert evening.remote_control() == WARNING
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"remoteControlAtStartup": True}))
    assert evening.remote_control() is None


def test_the_check_adds_it_as_a_warning_never_a_refusal():
    tests = {"outcome": "passed", "words": "the tests pass at the head"}
    found = evening.check(tests=tests, steps=[], needs=[], unmet=None, keychain_rows=[], remote=WARNING)
    assert found["warnings"] == [WARNING] and found["refusals"] == []
    assert evening.check(tests=tests, steps=[], needs=[], unmet=None, keychain_rows=[])["warnings"] == []


def test_the_dry_runs_evening_check_warns(project, conn, runner, tests_pass, config_dir):  # noqa: F811
    _route_plan(conn, _approved(conn))
    code, out, _run = _on(conn, flags=NIGHT, dry_run=True, evening_=True)
    ev = out.extra_any["auto"]["evening"]
    assert code == 0 and WARNING in ev["warnings"] and ev["refusals"] == []


def test_the_dry_run_says_nothing_when_it_connects(project, conn, runner, tests_pass):  # noqa: F811
    _route_plan(conn, _approved(conn))
    code, out, _run = _on(conn, flags=NIGHT, dry_run=True, evening_=True)
    assert code == 0 and WARNING not in out.extra_any["auto"]["evening"]["warnings"]


def test_check_prints_the_line_and_keeps_its_exit(tmp_path, places, config_dir):  # noqa: F811
    folder = places["home"] / "main-agent"
    assert run(tmp_path, places, str(folder), "--project", "herb-garden", "--python", "/usr/bin/python3")[0] == 0
    code, said = run(tmp_path, places, str(folder), "--project", "herb-garden", "--python", "/usr/bin/python3",
                     "--check")
    assert code == 0 and "as the templates make it" in said and WARNING in said
    (config_dir / "settings.json").write_text('{"remoteControlAtStartup": true}')
    code, said = run(tmp_path, places, str(folder), "--project", "herb-garden", "--python", "/usr/bin/python3",
                     "--check")
    assert code == 0 and WARNING not in said
