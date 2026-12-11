"""The short README (10 Dec, the owner's ask): docs/FEATURES.md is the full list of what the router does, moved out of
the README so the README can be the hook. It is published as the other docs are, its links and its contents list land,
and what it says about the MCP server is read from the tool table, so the words and the router can't drift apart. The
facts that moved with it from the README stay pinned where they were (tests/test_readme.py, test_guide_doc.py and
test_setup_doc.py read this file now)."""
import re
from pathlib import Path

from router import mcp_tools as mt
from scripts import publish

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
FEATURES = (DOCS / "FEATURES.md").read_text(encoding="utf-8")
MADE_AT_PUBLISH = {"RULES.md"}
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
TITLES = ["One task", "Teams", "Work on a project", "Supervise it from Claude Code", "When an agent is missing or stops",
          "What each piece adds", "What it costs", "Safety"]


def _titles(text):
    return re.findall(r"^## (.+?)\s*$", text, re.M)


def _section(title):
    return FEATURES.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def _anchor(title):
    return re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")


def test_it_holds_these_sections_in_this_order():
    assert _titles(FEATURES) == TITLES


def test_the_contents_list_names_every_section_and_each_link_lands():
    links = re.findall(r"^- \[(.+?)\]\(#([a-z0-9-]+)\)$", FEATURES, re.M)
    assert [title for title, _ in links] == TITLES
    assert all(anchor == _anchor(title) for title, anchor in links)


def test_every_link_resolves_from_the_docs_folder():
    targets = [t for t in LINK.findall(FEATURES) if not re.match(r"[a-z]+:", t)]
    for doc in ("SETUP.md", "GUIDE.md", "MAIN-AGENT.md", "RULES.md", "../README.md"):
        assert doc in targets, doc
    assert [t for t in targets if t not in MADE_AT_PUBLISH and not (DOCS / t).resolve().exists()] == []


def test_it_is_published_and_names_no_person_or_path():
    assert publish.classify("docs/FEATURES.md") == publish.classify("docs/SETUP.md")
    assert "/Users/" not in FEATURES and "![" not in FEATURES


def test_the_mcp_servers_counts_are_the_tool_tables():
    text = _section("Supervise it from Claude Code")
    quiet = [name for name in mt.NAMES if name not in mt.MARKED and name not in mt.NIGHT_TOOLS]
    assert f"**{len(mt.NAMES)} tools, a closed list.**" in text
    assert f"{len(quiet)} never ask" in text
    assert f"{len(mt.MARKED)} change something" in text
    assert f"{len(mt.NIGHT_TOOLS)} work only inside a night run" in text
    assert len(quiet) + len(mt.MARKED) + len(mt.NIGHT_TOOLS) == len(mt.NAMES)


def test_the_teams_chat_may_send_are_the_tool_tables():
    line = next(l for l in _section("Supervise it from Claude Code").splitlines() if l.startswith("- **What stays on the page.**"))
    for team in ("versus", "vote"):
        assert f"`{team}`" in line and team not in mt.TEAMS
    assert "Split" in line and "split" not in mt.TEAMS


def test_it_never_says_chat_lands_an_unchecked_change():
    text = _section("Supervise it from Claude Code")
    assert "only when its check ended passed or fixed" in text and mt.VERDICTS == ("passed", "fixed")
    assert "MAIN-AGENT.md" in text
