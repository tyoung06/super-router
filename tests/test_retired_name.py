"""The MCP rename (23 Nov, the owner's go): the bridge's old codename never goes public. The scan looks for it on every
publish whatever this Mac's settings say (`publish.RETIRED_NAMES`), as a whole word in any case, in a file's text, its
name and the commit message, named by its category, never by its value; and no file the publish allows holds it now.
The name is built from pieces here, so this file never holds it either."""
import subprocess
from pathlib import Path

import pytest

from scripts import publish
from tests.publish_fixtures import WORDS, real_git

ROOT = Path(__file__).resolve().parent.parent
OLD = "JAR" + "VIS"
CLEAN = {"router/core.py": (b"def hello():\n    return 'hi'\n", False)}
CATEGORY = "a retired name"


@pytest.mark.parametrize("planted", [f"# {OLD} brief 2, row 7", f"see ~/{OLD.lower()}", f"{OLD.title()} said",
                                     f"from scripts import {OLD.lower()}_counts", f"test_{OLD.lower()}2_reads"])
def test_the_retired_name_is_caught_in_any_case_and_named_by_category_never_by_value(planted):
    found = publish.scan({**CLEAN, "router/x.py": (planted.encode(), False)}, WORDS)
    assert found == {CATEGORY: ["router/x.py"]}
    text = "\n".join(publish.report(found, WORDS))
    assert CATEGORY in text and OLD.lower() not in text.lower()


def test_the_retired_name_is_caught_in_a_file_name_and_the_commit_message():
    found = publish.scan({**CLEAN, f"scripts/{OLD.lower()}_counts.py": (b"x = 1\n", False)}, WORDS,
                         message=f"Publish abc1234: {OLD} cleanup")
    assert set(found[CATEGORY]) == {"the commit message", f"scripts/{OLD.lower()}_counts.py"}


def test_a_longer_word_holding_it_is_not_it():
    assert publish.scan({**CLEAN, "router/x.py": (f"{OLD.lower()}ish".encode(), False)}, WORDS) == {}


def test_it_is_looked_for_without_any_local_setting():
    assert CATEGORY in [category for category, *_ in publish._patterns(publish.Words())]


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git checkout")
def test_no_file_the_publish_allows_holds_the_retired_name(monkeypatch):
    real_git(monkeypatch)
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout
    files = {}
    for path in filter(None, tracked.split("\n")):
        if publish.classify(path) == "allow" and (ROOT / path).is_file():
            files[path] = ((ROOT / path).read_bytes(), False)
    assert files, "no published files found"
    assert publish.scan(files, publish.Words()).get(CATEGORY, []) == []
