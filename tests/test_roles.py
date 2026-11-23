"""Lift brief 1, row 3 (rules 2.60, Roles and abilities): one place says which abilities a call's role turns on
(router/roles.py), one per-agent proof says which an agent has on its installed version, and each call's abilities are
the role's, less what the agent hasn't proved, less what the task allows; each one left off carries its why. A judge never
writes and never gets commands or page reads, whatever the proofs say. Pure: no call, no file. Every value is fake."""
import pytest

from router import roles

V = "2.1.319"


@pytest.fixture(autouse=True)
def _every_record_at_todays_root(monkeypatch):
    """Lift brief 3, row 1: a copy check's record must name today's copies root; these tests are about versions, so every
    record reads as made here (tests/test_lift3_copies.py holds the root's own tests)."""
    monkeypatch.setattr(roles.search, "same_root", lambda key, entry: True)


VERSIONS = {"claude": V, "chatgpt": "0.162.1", "cursor": "2026.10.22-27dcf5f"}
K = {"keychain": True}  # MCP brief 0, row 3: a shell's pass counts only with its keychain check in it
ALL_CLAUDE = {"claude_files": {"version": V}, "claude_search": {"version": V}, "claude_commands": {"version": V, **K},
              "claude_pages": {"version": V}}


# ---------- the role of each call ----------

@pytest.mark.parametrize("kind, role, mode, want", [
    ("do", None, "route", "builder"), ("fix", None, "route", "builder"),
    ("stage", "build", "relay", "builder"), ("stage", "revise", "relay", "builder"), ("stage", "execute", "relay", "builder"),
    ("stage", "integrate", "split", "builder"), ("reask", "build", "relay", "builder"),
    ("stage", "split_plan", "split", "planner"), ("stage", "plan", "relay", "planner"), ("stage", "amend", "relay", "planner"),
    ("stage", "plan", "plan", "planner"), ("stage", "revise", "plan", "planner"), ("fix", None, "plan", "planner"),
    ("tools", None, "route", "planner"), ("questions", None, "plan", "planner"),
    ("check", None, "route", "judge"), ("recheck", None, "route", "judge"), ("stage", "review", "relay", "judge"),
    ("stage", "attack", "relay", "judge"), ("stage", "attack", "plan", "judge"), ("stage", "edit", "relay", "judge"),
    ("stage", "vote", "relay", "answer"), ("stage", "research", "relay", "answer"),
])
def test_every_call_kind_has_its_role_on_a_project(kind, role, mode, want):
    assert roles.role_of(kind, role, mode=mode, project=True) == want


def test_off_a_project_a_doer_is_an_answer_and_a_judge_stays_a_judge():
    assert roles.role_of("do", None, mode="route", project=False) == "answer"
    assert roles.role_of("stage", "build", mode="relay", project=False) == "answer"
    assert roles.role_of("check", None, mode="route", project=False) == "judge"


def test_each_role_turns_on_its_abilities():
    assert roles.ABILITIES["builder"] == ("files_write", "commands", "search", "pages", "subagents")  # lift brief 3
    assert roles.ABILITIES["planner"] == roles.ABILITIES["judge"] == ("files_read", "search")
    assert roles.ABILITIES["answer"] == ("search",)
    for role in ("planner", "judge", "answer"):
        assert not {"commands", "pages", "files_write", "subagents"} & set(roles.ABILITIES[role])


# ---------- the per-agent proof ----------

def test_claudes_proof_reads_each_probe_on_the_installed_version():
    assert roles.proven("claude", "commands", ALL_CLAUDE, VERSIONS) == (True, None)
    assert roles.proven("claude", "commands", {}, VERSIONS) == (False, "Claude Code 2.1.319's commands check hasn't run yet")
    other = {"claude_commands": {"version": "2.1.318"}}
    assert roles.proven("claude", "commands", other, VERSIONS)[0] is False
    failed = {"claude_commands_failure": {"version": V, "kind": "ran_failed", "reason": "a write outside landed"}}
    assert roles.proven("claude", "commands", failed, VERSIONS) == (False, "Claude Code 2.1.319's commands check failed")
    assert roles.proven("claude", "pages", ALL_CLAUDE, VERSIONS) == (True, None)
    assert roles.proven("claude", "files_write", ALL_CLAUDE, VERSIONS) == (True, None)


def test_chatgpts_writes_and_commands_read_its_build_check_on_the_installed_codex():
    """Lift brief 2, row 2: ChatGPT's builder abilities are on only when `codex_build` passed on the installed Codex."""
    for ability in ("files_write", "commands"):
        assert roles.proven("chatgpt", ability, {}, VERSIONS) == (False, "Codex 0.162.1's build check hasn't run yet")
        assert roles.proven("chatgpt", ability, {"codex_build": {"version": "0.162.1", **K}}, VERSIONS) == (True, None)
        assert roles.proven("chatgpt", ability, {"codex_build": {"version": "0.161.0"}}, VERSIONS)[0] is False
        failed = {"codex_build_failure": {"version": "0.162.1", "kind": "ran_failed"}}
        assert roles.proven("chatgpt", ability, failed, VERSIONS) == (False, "Codex 0.162.1's build check failed")
    assert roles.proven("chatgpt", "pages", {"codex_build": {"version": "0.162.1"}}, VERSIONS) == (
        False, "ChatGPT's builders keep the live search Codex gives")
    assert roles.proven("chatgpt", "search", {}, VERSIONS) == (True, None)


def test_a_chatgpt_judges_file_reads_go_through_its_read_only_check_and_a_planners_stay_as_today():
    assert roles.proven("chatgpt", "files_read", {}, VERSIONS, role="judge") == (
        False, "Codex 0.162.1's read-only check hasn't run yet")
    assert roles.proven("chatgpt", "files_read", {"codex_readonly": {"version": "0.162.1", **K}}, VERSIONS,
                        role="judge") == (True, None)
    assert roles.proven("chatgpt", "files_read", {}, VERSIONS, role="planner") == (True, None)


def test_cursors_builder_abilities_and_search_wait_for_a_later_brief():
    for ability in ("files_write", "commands", "pages", "search"):
        assert roles.proven("cursor", ability, {}, VERSIONS) == (False, roles.CURSOR_WHY)
    assert "a later brief" in roles.CURSOR_WHY and "2026.10.22" in roles.CURSOR_WHY
    assert roles.RESERVED == ("codex_image", "cursor_build", "cursor_x", "cursor_imagine")


# ---------- each call's abilities ----------

def _task(project=True, file_mode=True, no_files=False, web=False):
    return {"project": "garden" if project else None, "file_mode": file_mode, "no_files": no_files, "web": web}


def test_a_builder_on_a_file_mode_project_with_every_proof_gets_all_four():
    got = roles.abilities_for("claude", "do", None, mode="route", task=_task(), state=ALL_CLAUDE, versions=VERSIONS)
    assert got["role"] == "builder" and got["on"] == ["files_write", "commands", "pages"] and got["off"] == {
        "search": "a file call without --web has no search"}


def test_each_ability_left_off_says_why():
    got = roles.abilities_for("claude", "do", None, mode="route", task=_task(), state={"claude_files": {"version": V}},
                              versions=VERSIONS)
    assert got["off"]["commands"] == "Claude Code 2.1.319's commands check hasn't run yet"
    assert got["off"]["pages"] == "Claude Code 2.1.319's page-read check hasn't run yet"
    off_mode = roles.abilities_for("claude", "do", None, mode="route", task=_task(file_mode=False), state=ALL_CLAUDE,
                                   versions=VERSIONS)
    assert off_mode["off"]["commands"] == "file mode off"


def test_no_files_makes_every_call_read_only():
    got = roles.abilities_for("claude", "do", None, mode="route", task=_task(no_files=True), state=ALL_CLAUDE,
                              versions=VERSIONS)
    assert "files_write" not in got["on"] and "commands" not in got["on"] and "pages" not in got["on"]
    assert got["off"]["commands"] == "--no-files: read only"


@pytest.mark.parametrize("kind, role, mode", [("check", None, "route"), ("recheck", None, "route"),
                                              ("stage", "review", "relay"), ("stage", "attack", "relay"),
                                              ("stage", "attack", "plan"), ("stage", "edit", "relay")])
def test_a_judge_never_gets_commands_or_pages_or_writes(kind, role, mode):
    got = roles.abilities_for("claude", kind, role, mode=mode, task=_task(), state=ALL_CLAUDE, versions=VERSIONS)
    assert not {"commands", "pages", "files_write"} & set(got["on"])
    assert "commands" not in got["asked"] and "pages" not in got["asked"]


def test_the_line_for_a_call_that_ran_with_less_than_its_role_allows():
    got = roles.abilities_for("claude", "do", None, mode="route", task=_task(), state={"claude_files": {"version": V}},
                              versions=VERSIONS)
    assert roles.less_line(got) == ("Ran without commands: Claude Code 2.1.319's commands check hasn't run yet; "
                                    "without page reads: Claude Code 2.1.319's page-read check hasn't run yet")
    full = roles.abilities_for("claude", "do", None, mode="route", task=_task(), state=ALL_CLAUDE, versions=VERSIONS)
    assert roles.less_line(full) is None  # search off a file call is the task's own rule, never "less"
