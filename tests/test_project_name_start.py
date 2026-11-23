"""MCP cleanup, row 10 (f): a project's name starts with a letter or digit (`projects.NAME`), so no name can read as a
flag (`-x`, `--project`). The rule is the registry's, and the page's builder and `sr project new` follow it. Every
name and folder here is invented."""
import json

import pytest

from router import page_commands, projects
from tests.helpers import set_local
from tests.test_json_actions import World

TAKEN = ["x", "x-y", "9a", "seed-trays", "a-", "0"]
REFUSED = ["-x", "--project", "-", "--", "-9a", "--json"]


@pytest.mark.parametrize("name", TAKEN)
def test_a_name_starting_with_a_letter_or_digit_is_taken(name):
    projects.check_name(name)
    assert page_commands.project_name(name) == name


@pytest.mark.parametrize("name", REFUSED)
def test_a_name_starting_with_a_dash_is_refused_by_the_rule(name):
    with pytest.raises(projects.BadName, match="starting with a letter or digit"):
        projects.check_name(name)
    with pytest.raises(page_commands.Refused, match="starting with a letter or digit"):
        page_commands.project_name(name)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "config" / "projects.json"
    monkeypatch.setattr(projects, "REGISTRY_PATH", path)
    set_local(never_register=[str(tmp_path / "off-limits")])
    return path


@pytest.mark.parametrize("name", REFUSED)
def test_add_refuses_a_dashed_name_and_writes_nothing(registry, tmp_path, name):
    folder = tmp_path / "proj"
    folder.mkdir()
    with pytest.raises(projects.ProjectError, match="starting with a letter or digit"):
        projects.add(name, str(folder))
    assert not registry.exists() and not (folder / "HANDOFF.md").exists()


def test_add_still_takes_a_name_starting_with_a_digit(registry, tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    projects.add("9a", str(folder))
    assert json.loads(registry.read_text()) == {"9a": str(folder.resolve())}


@pytest.fixture
def world(monkeypatch, tmp_path, capsys):
    w = World(monkeypatch, tmp_path, capsys)
    w.root = tmp_path / "garden-projects"
    w.registry = tmp_path / "config" / "projects.json"
    set_local(projects_root=str(w.root), never_register=[str(tmp_path / "off-limits")])
    return w


def test_new_refuses_a_name_ending_in_a_dash_only_by_its_other_rules(world):
    """A trailing dash was taken before and still is: the cleanup only closed the first character."""
    found = json.loads(world.run("project", "new", "--json", "--dry-run", "a-")[1])
    assert found["would"] == "create"


@pytest.mark.parametrize("name", ["-x", "-9a"])
def test_new_never_makes_a_dashed_folder(world, name):
    """Through the real `main`: argparse may take a dashed word as a flag (a usage refusal) or the rule refuses it; either
    way nothing is made or registered."""
    for argv in (["project", "new", "--json", "--dry-run", name], ["project", "new", "--json", name],
                 ["project", "add", "--json", name, str(world.root)]):
        code, _out, _err = world.run(*argv)
        assert code != 0 or json.loads(_out)["would"] == "refused"
    assert not world.root.exists() and not world.registry.exists()


def test_the_name_rule_itself():
    assert projects.NAME.pattern == r"[a-z0-9][a-z0-9-]*"
