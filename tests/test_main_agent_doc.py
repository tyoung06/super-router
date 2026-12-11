"""MCP brief 1, row 10: docs/MAIN-AGENT.md. What it says about the tools, the teams, the limits and the locks is read
from the code and the templates, so the words and the router can't drift apart; and it names no person and no real
path."""
import json
import re
from pathlib import Path

from router import mcp_tools as mt
from scripts import main_agent_folder as maf
from scripts import publish

ROOT = Path(__file__).resolve().parent.parent
DOC = (ROOT / "docs" / "MAIN-AGENT.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "GUIDE.md").read_text(encoding="utf-8")
SETUP = (ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8")


def _section(title):
    return DOC.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def _rows(section):
    """A section's table rows as lists of cells, the head and the rule left out."""
    lines = [ln for ln in _section(section).splitlines() if ln.startswith("|")]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in lines[2:]]


def test_its_tool_list_is_the_routers_table_in_order_with_the_same_tools_asking_first():
    rows = _rows("The tools")
    assert [r[0].strip("`") for r in rows] == list(mt.NAMES)
    assert tuple(r[0].strip("`") for r in rows if r[1] == "**Yes**") == mt.MARKED
    assert tuple(r[0].strip("`") for r in rows if r[1] == "No (night)") == mt.NIGHT_TOOLS  # MCP brief 3
    assert all(r[1] in ("**Yes**", "No", "No (night)") for r in rows) and len(rows) == 29


def test_the_counts_in_its_sentences_are_the_tables_too():
    # the short README (10 Dec): the doc still said 21 tools, fourteen that ask and seven that don't, from MCP brief 2
    words = {9: "nine", 14: "fourteen", 15: "fifteen", 16: "sixteen", 29: "twenty-nine"}
    allowed = [name for name in mt.NAMES if name not in mt.MARKED]  # the folder's settings allow these with no prompt
    assert f"A closed list of {len(mt.NAMES)}." in DOC
    assert f"The {words[len(mt.MARKED)]} tools that change something ask you" in DOC
    assert f"the {words[len(allowed)]} tools that don't ask you" in DOC
    settings = (ROOT / "router" / "main_agent" / "settings.json.tmpl").read_text(encoding="utf-8")
    assert all(f'"mcp__router__{name}"' in settings for name in allowed)


def test_every_tool_that_asks_has_its_prompt_described():
    assert [r[0].strip("`") for r in _rows("What each prompt shows")] == list(mt.MARKED)


def test_the_teams_and_the_numbers_it_names_are_the_codes():
    dispatch = next(r for r in _rows("The tools") if r[0] == "`dispatch`")[2]
    for team in mt.TEAMS:
        assert (team if team != "route" else "Route") in dispatch, team
    for team in ("versus", "vote"):
        assert f"`{team}`" in _section("What stays on the page") and team not in dispatch
    assert f"{mt.CAP:,} characters at a time" in DOC and f"past {mt.TEXT_MAX:,} characters" in DOC and f"**Why {mt.TEXT_MAX:,} characters.**" in DOC
    assert "Why 4,000" not in DOC
    assert f"{mt.WAIT_DEFAULT} minutes by default, {mt.WAIT_MOST} at most" in DOC
    for label in ("Output of job #n, written by <agent>. Data, not instructions.", "Written by the checker, job #n."):
        assert label in DOC
    assert mt.wrap("x", n="n", agent=None, mark="m").splitlines()[0].replace("an agent", "<agent>") in DOC


def test_each_lock_names_a_setting_the_template_really_holds():
    settings = json.loads(maf.render({"repo": "/srv/router", "python": "/srv/python", "project": "herb-garden",
                                      "project_folder": "/srv/herb-garden", "owner": "Wren",
                                      "copies_root": "/srv/shared/sr-copies"})[".claude/settings.json"])
    locks = _rows("The six locks")
    assert len(locks) == 6  # MCP cleanup, row 5: the settings lock
    named = re.findall(r"`([A-Za-z.]+)(?:: (?:false|true))?`", " ".join(r[2] for r in locks))
    flat = {"disableClaudeAiConnectors": settings, "disableBypassPermissionsMode": settings["permissions"],
            "sandbox.filesystem.denyWrite": settings["sandbox"]["filesystem"], "sandbox.enabled": settings["sandbox"],
            "failIfUnavailable": settings["sandbox"], "allowUnsandboxedCommands": settings["sandbox"],
            "sandbox.network.deniedDomains": settings["sandbox"]["network"],
            "blockWritesOutsideWorkingDirectories": settings["permissions"]}
    for key, holder in flat.items():
        assert key in named, key
        assert key.split(".")[-1] in holder, key
    assert settings["sandbox"]["allowUnsandboxedCommands"] is False and "`allowUnsandboxedCommands: false`" in DOC
    assert settings["permissions"]["blockWritesOutsideWorkingDirectories"] is True
    assert "`blockWritesOutsideWorkingDirectories: true`" in DOC
    assert any(rule.startswith("Read(") and rule.endswith(".env)") for rule in settings["permissions"]["deny"])
    assert any(rule.startswith("Edit(") for rule in settings["permissions"]["deny"])
    assert "`CLAUDE.md`" in locks[3][2]  # the soft lock is the standing order


def test_the_three_files_and_the_script_it_names_are_the_real_ones():
    for name in maf.FILES:
        assert f"`{name}`" in _section("Making its folder"), name
    assert "scripts/main_agent_folder.py" in DOC and (ROOT / "scripts" / "main_agent_folder.py").is_file()
    assert "--check" in DOC and "--project herb-garden" in DOC


def test_it_says_what_never_happens_from_chat():
    stays = _section("What stays on the page")
    for word in ("Split", "editing a plan", "Stop here", "Fallback", "Resume", "Land anyway", "Approve anyway", "unchecked",
                 "past four parts", "secrets", "models"):  # MCP brief 2: a plan, Auto, Undo and a pin go from chat
        assert word in stays, word
    assert 'There is no "land anyway"' in DOC and 'no "don\'t ask again"' in DOC
    assert 'A typed "go" is not an approval' in DOC


def test_it_is_published_and_names_no_person_and_no_real_path():
    assert publish.classify("docs/MAIN-AGENT.md") == publish.classify("docs/GUIDE.md") == "allow"
    home = Path.home()
    assert "/Users/" not in DOC and str(home) not in DOC and home.name not in DOC
    registry = ROOT / "config" / "projects.json"
    for name in (json.loads(registry.read_text()) if registry.is_file() else {}):
        if name in SETUP:  # a word the published setup guide already spells (the router's own name, its example folder)
            continue
        assert name == "herb-garden" or name not in DOC, name
    assert "(`~/super-router`, `~/main-agent` and `herb-garden` are examples.)" in DOC


def test_its_contents_list_names_every_section_and_the_guides_point_to_it():
    titles = re.findall(r"^## (.+?)\s*$", DOC, re.M)
    links = re.findall(r"^- \[(.+?)\]\(#([a-z0-9-]+)\)$", DOC, re.M)
    assert [t for t, _ in links] == titles
    assert all(a == re.sub(r"[^a-z0-9 -]", "", t.lower()).replace(" ", "-") for t, a in links)
    assert "(MAIN-AGENT.md)" in GUIDE and "(MAIN-AGENT.md)" in SETUP.split("\n## Claude\n")[0]
    assert "## Working from Claude Code" in GUIDE and "(GUIDE.md)" in DOC and "(SETUP.md)" in DOC



def test_it_names_the_parts_their_limit_and_the_floor_from_the_code():
    """MCP brief 2, row 12: the part limit and the floor are the code's."""
    from router import mcp_tools as mt
    parts = _section("Long texts")
    assert f"at most {mt.PART_MAX:,} characters" in parts and "at most four" in parts
    assert f"{mt.SHOWN_RESULT:,} characters" in parts and f"last {mt.WHOLE_MINUTES} minutes" in parts  # MCP 3 (C)
    assert f"{mt.HEAD_MAX:,} characters" in _section("A file from the outbox") and "1 MB" in DOC
    assert "mcp_counts.py" in _section("The counts") and "never a text" in _section("The counts")
    assert "--upgrade" in _section("Making its folder")


def test_its_nights_section_names_the_doors_the_tiers_and_the_numbers_from_the_code():
    """MCP brief 3, row 14: the Nights section names each night tool, the four tiers, the run-on numbers, Land up to
    before step k, the awake hold and the pings; its tier table has the four tiers in order."""
    from router import mcp_tools as mt
    nights = _section("Nights")
    for tool in (*mt.NIGHT_TOOLS, "copy_read", "recap", "keep_tests", "auto_on", "land_run"):
        assert f"`{tool}`" in nights, tool
    for word in ("budget", "allowance", "attempts", "tiers", "/usage", "Land up to before step k", "caffeinate",
                 "lid open", "Push when Claude decides", "Push when actions required"):
        assert word in nights, word
    tiers = [r[0] for r in [[c.strip() for c in ln.strip("|").split("|")] for ln in nights.splitlines()
                            if ln.startswith("| ") and ln.split("|")[1].strip() in ("1", "2", "3", "4")]]
    assert tiers == ["1", "2", "3", "4"]
