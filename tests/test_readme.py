"""Build brief 25, B4 (decision 8): README.md, the design chat's draft corrected to what the code does. Its links resolve
(docs/RULES.md is made at publish), it says it is tested on macOS and shared as is, and the facts it states are read from
the code, so the README and the router cannot drift apart.

The short README (10 Dec, the owner's ask): the README is the hook, at most 60 lines and with no picture; the full list
moved to docs/FEATURES.md, and the facts that moved with it (the billing switches, Jev's monthly cap, the override
sentence) are pinned there, by the same assertions. The Python version stays here (the same in README, SETUP and CI)."""
import json
import re
from pathlib import Path

from router import jev, safety
from router import mcp_tools as mt

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
FEATURES = (ROOT / "docs" / "FEATURES.md").read_text()
COUNT_WORDS = {5: "Five", 6: "Six", 7: "Seven", 8: "Eight", 9: "Nine"}  # a new team: add its word and the README's
SETUP = (ROOT / "docs" / "SETUP.md").read_text()
MADE_AT_PUBLISH = {"docs/RULES.md"}
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def test_every_link_resolves():
    targets = [t for t in LINK.findall(README) if not re.match(r"[a-z]+:", t)]
    for doc in ("docs/FEATURES.md", "docs/SETUP.md", "docs/GUIDE.md", "docs/MAIN-AGENT.md", "docs/RULES.md"):
        assert doc in targets, doc
    assert [t for t in targets if t not in MADE_AT_PUBLISH and not (ROOT / t).exists()] == []


def test_it_is_short_and_has_no_picture():
    assert len(README.splitlines()) <= 60
    assert "![" not in README and "demo.png" not in README
    assert not (ROOT / "docs" / "demo.png").exists()


def test_the_counts_it_states_are_the_codes():
    presets = json.loads((ROOT / "config" / "presets.json").read_text(encoding="utf-8"))["presets"]
    teams = len(presets) + 2  # split and plan are teams with no preset
    assert f"**{COUNT_WORDS[teams]} teams.**" in README
    assert f"an MCP server with {len(mt.NAMES)} tools" in README


def test_it_says_what_the_mcp_server_never_does_alone():
    line = next(l for l in README.splitlines() if l.startswith("- **Supervise it from Claude Code.**"))
    assert "nothing is sent, approved or landed until you answer its prompt" in line
    for tool in ("dispatch", "approve", "land", "land_run"):
        assert tool in mt.MARKED, tool


def test_it_says_macos_and_shared_as_is():
    assert "Tested on macOS only" in README and "A personal project, shared as is." in README


def test_the_billing_switches_are_the_routers():
    costs = FEATURES.split("## What it costs")[1].split("##")[0]
    named = set(re.findall(r"`([A-Z][A-Z_]+)`", costs))
    assert named == set(safety.BILLED_AGENT) and "apiKeyHelper" in costs
    assert "refuses to start while a per-token key" in README


def test_jevs_cap_is_the_routers():
    assert f"{jev.MONTHLY_TOKEN_CAP:,} input tokens a month" in FEATURES


def test_readme_and_setup_name_the_same_python():
    for text in (README, SETUP):
        assert "Python 3.14" in text and "python3.14 -m venv .venv" in text
        assert "python3 -m venv .venv" not in text


def test_an_override_is_still_checked_and_the_page_asks_for_the_skill():
    assert "Jev still labels the task to pick who checks it" in FEATURES
    assert "the page asks for it before Send" in FEATURES
    for text in (README, FEATURES):
        assert "never goes to anyone else" not in text and "waits for your label" not in text
