"""Connector brief, row 1 (cleanup-2 friction note 16): status's `projects[].path` shows the home folder as `~`, as the
page's project head says it does (`projects.tilde`). A folder outside home is unchanged. `sr project list --json`, which
the page server reads for its files rule and Open in Finder, keeps the registry's real path."""
from router import __main__ as cli
from router import log, projects, status
from tests.test_context import HANDOFF_TEXT


def _register(name, folder):
    folder.mkdir(parents=True)
    (folder / "HANDOFF.md").write_text(HANDOFF_TEXT)
    projects.add(name, str(folder))
    return folder


def test_status_gives_a_project_under_home_its_tilde_path_and_one_outside_home_as_is(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(projects, "REGISTRY_PATH", tmp_path / "config" / "projects.json")
    inside = _register("garden", home / "Projects" / "garden")
    outside = _register("shed", tmp_path / "elsewhere" / "shed")
    conn = log.init_db(":memory:")
    found = {p["name"]: p["path"] for p in status.projects_view(conn)}
    assert found["garden"] == "~/Projects/garden"
    assert found["shed"] == str(outside)
    listed = {p["name"]: p["path"] for p in cli._projects_json({"garden": str(inside), "shed": str(outside)}, {})}
    assert listed["garden"] == str(inside)  # the server's files rule reads this one: never a `~` path
