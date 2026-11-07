"""Lift brief 1, row 11 (the server's half): Settings → Commands and Playbooks run `sr commands domains` and
`sr playbooks` as argument lists, each refused before anything runs; status carries the domain list with its change log;
a call's JSON carries its commands record and page reads, a task's its playbooks and instructions. Fake values only."""
import pytest

from router import page_commands as pc


def test_commands_add_and_remove_build_exact_argv():
    assert list(pc.build({"action": "commands_add", "host": "registry.npmjs.org"}, {}).args) == [
        "commands", "domains", "--json", "--add", "registry.npmjs.org"]
    assert list(pc.build({"action": "commands_remove", "host": "pypi.org"}, {}).args) == [
        "commands", "domains", "--json", "--remove", "pypi.org"]


@pytest.mark.parametrize("host", ["", "-h", "a b", "x" * 254, None, 5, "https://pypi.org"])
def test_a_bad_host_is_refused_before_anything_runs(host):
    with pytest.raises(pc.Refused):
        pc.build({"action": "commands_add", "host": host}, {})


def test_playbook_actions_build_exact_argv():
    assert list(pc.build({"action": "playbooks_add", "name": "break-ui"}, {}).args) == [
        "playbooks", "--json", "add", "break-ui"]
    assert list(pc.build({"action": "playbooks_remove", "name": "break-ui"}, {}).args) == [
        "playbooks", "--json", "remove", "break-ui"]
    assert list(pc.build({"action": "playbooks_command", "name": "break-ui", "command": "/bu"}, {}).args) == [
        "playbooks", "--json", "command", "break-ui", "--set", "/bu"]
    assert list(pc.build({"action": "playbooks_project", "project": "seed-trays", "names": ["break-ui", "animate"]},
                         {}).args) == ["playbooks", "--json", "project", "seed-trays", "--set", "break-ui,animate"]
    assert list(pc.build({"action": "playbooks_project", "project": "seed-trays", "names": []}, {}).args) == [
        "playbooks", "--json", "project", "seed-trays", "--clear"]


@pytest.mark.parametrize("request_", [
    {"action": "playbooks_add", "name": "Break_UI"},
    {"action": "playbooks_add", "name": "-h"},
    {"action": "playbooks_command", "name": "break-ui", "command": "bu"},
    {"action": "playbooks_project", "project": "seed-trays", "names": ["a", "b", "c", "d"]},
    {"action": "playbooks_project", "project": "Seed", "names": []},
    {"action": "playbooks_project", "project": "seed-trays", "names": "break-ui"},
])
def test_each_bad_playbook_request_is_refused(request_):
    with pytest.raises(pc.Refused):
        pc.build(request_, {})


def test_a_send_carries_its_playbook_pills():
    status = {"playbooks": {"list": [{"name": "break-ui"}]}, "skills": [], "presets": []}
    command = pc.build({"action": "send", "team": "route", "text": "x", "playbooks": ["break-ui"]}, status)
    assert "--playbook" in command.args and command.args[command.args.index("--playbook") + 1] == "break-ui"
    with pytest.raises(pc.Refused, match="no playbook"):
        pc.build({"action": "send", "team": "route", "text": "x", "playbooks": ["animate"]}, status)


def test_sr_playbooks_json_receipt(tmp_path, monkeypatch, capsys):
    from router import __main__ as cli
    from router import playbooks
    (tmp_path / "skills" / "break-ui").mkdir(parents=True)
    (tmp_path / "skills" / "break-ui" / "SKILL.md").write_text("Find the worst case.\n")
    monkeypatch.setattr(playbooks, "SKILLS_DIR", tmp_path / "skills")
    assert cli.main(["playbooks", "--json", "add", "break-ui"]) == 0
    import json
    doc = json.loads(capsys.readouterr().out)
    assert doc["exit"] == 0 and doc["playbook"]["name"] == "break-ui"


def test_status_lists_the_domains_with_their_change_log():
    from router import status
    found = status.command_domains_view()
    assert found["list"] == ["registry.npmjs.org", "pypi.org", "files.pythonhosted.org"] and found["changes"] == []


def test_sr_commands_domains_json_receipt(capsys):
    from router import __main__ as cli
    import json
    assert cli.main(["commands", "domains", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["exit"] == 0 and "pypi.org" in doc["domains"]
