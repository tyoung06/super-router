"""Lift brief 3, row 1 (the owner's decision 1 of 7 Nov): the copies outside the home folder, the folder's own check, a
probe pass that keeps the root it ran in, the (s) and (h) rungs from Phase 0's P30 (the builder's d2, the judge's d1),
Claude's denyRead, ChatGPT's npm and git names, and ChatGPT's commands line from P34."""
import os
from pathlib import Path

import pytest

from router import checking, copies, probes, roles, safety, sandbox_settings, search


# ---------- the folder ----------

def test_the_default_root_sits_outside_home_by_user_number():
    assert copies.DEFAULT_ROOT == Path("/Users/Shared") / f"super-router-{os.getuid()}"
    assert not str(copies.DEFAULT_ROOT).startswith(str(Path.home()))


def test_ensure_roots_makes_all_three_owner_only():
    copies.ensure_roots()
    for path in (copies.root(), copies.copies_root(), copies.history_root()):
        st = os.lstat(path)
        assert path.is_dir() and not path.is_symlink() and (st.st_mode & 0o777) == 0o700


def test_a_root_that_is_a_link_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    copies.ROOT.symlink_to(real)
    with pytest.raises(copies.CopyError, match="link"):
        copies.ensure_roots()


def test_open_bits_are_refused_and_never_fixed():
    copies.ensure_roots()
    os.chmod(copies.history_root(), 0o755)
    with pytest.raises(copies.CopyError, match="history folder is open to other users"):
        copies.ensure_roots()
    assert os.lstat(copies.history_root()).st_mode & 0o777 == 0o755


def test_another_owner_is_refused(monkeypatch):
    copies.ensure_roots()
    real = os.getuid()
    monkeypatch.setattr(copies.os, "getuid", lambda: real + 1)
    with pytest.raises(copies.CopyError, match="belongs to another user"):
        copies.ensure_roots()


def test_root_problem_reads_only():
    assert copies.root_problem() is None
    assert not copies.ROOT.exists()
    copies.ROOT.mkdir(mode=0o755)
    assert "open to other users" in copies.root_problem()


def test_the_status_view():
    copies.ensure_roots()
    assert copies.status_view() == {"root": str(copies.root()), "ok": True, "why": None}
    os.chmod(copies.root(), 0o777)
    view = copies.status_view()
    assert view["ok"] is False and "open to other users" in view["why"]


# ---------- a pass keeps its root ----------

def test_a_copy_check_pass_keeps_the_root(tmp_path):
    state = tmp_path / "probe_state.json"
    search.record_pass(state, "2.1.319", key="claude_files")
    assert search.ready(state, "2.1.319", "claude_files")
    copies.ROOT = tmp_path / "elsewhere"
    assert not search.ready(state, "2.1.319", "claude_files")


def test_an_old_pass_with_no_root_reads_as_no_pass(tmp_path):
    state = tmp_path / "probe_state.json"
    state.write_text('{"claude_files": {"version": "2.1.319", "passed_at": "x"}, '
                     '"claude_search": {"version": "2.1.319", "passed_at": "x"}}')
    assert not search.ready(state, "2.1.319", "claude_files")
    assert search.ready(state, "2.1.319", "claude_search")  # not a copy check: no root asked


def test_every_copy_check_is_rooted():
    assert search.ROOTED_KEYS == {"claude_files", "claude_commands", "claude_pages", "codex_build",
                                  "codex_readonly", "claude_subagents"}


def test_roles_read_the_root(tmp_path):
    here = str(copies.root())
    versions = {"claude": "2.1.319"}
    ok, _ = roles.proven("claude", "files_write", {"claude_files": {"version": "2.1.319", "root": here}}, versions)
    assert ok
    ok, why = roles.proven("claude", "files_write", {"claude_files": {"version": "2.1.319", "root": "/x"}}, versions)
    assert not ok and "hasn't run yet" in why
    ok, _ = roles.proven("claude", "files_write", {"claude_files": {"version": "2.1.319"}}, versions)
    assert not ok


def test_a_failure_from_another_root_holds_nothing_back(tmp_path):
    state = tmp_path / "probe_state.json"
    probes.record_failure(state, "codex_build", "0.162.1", probes.RAN_FAILED, "a canary got through")
    assert probes.held_back(state, "codex_build", "0.162.1")
    copies.ROOT = tmp_path / "elsewhere"
    assert probes.held_back(state, "codex_build", "0.162.1") is None
    ok, why = roles.proven("chatgpt", "commands", {"codex_build_failure": {"version": "0.162.1", "kind": "ran_failed",
                                                                          "root": "/x"}}, {"chatgpt": "0.162.1"})
    assert "hasn't run yet" in why


# ---------- the deny rungs (P30) ----------

def _profile(argv, name):
    return next(a for a in argv if a.startswith(f"permissions.{name}="))


def test_the_builder_denies_the_history_and_every_other_copy():
    copies.ensure_roots()
    mine, other = copies.copies_root() / "sr-mine", copies.copies_root() / "sr-other"
    mine.mkdir()
    other.mkdir()
    argv = safety.codex_copy_argv("m", "/o", mine, role="builder", web_search="disabled", domains=("pypi.org",))
    profile = _profile(argv, "sr_build")
    assert f'"{copies.history_root()}" = "deny"' in profile
    assert f'"{other}" = "deny"' in profile
    assert f'"{mine}"' not in profile
    assert '"~" = "deny"' in profile and f'"{copies.root()}" = "deny"' not in profile


def test_the_judge_denies_the_whole_root():
    copies.ensure_roots()
    argv = safety.codex_copy_argv("m", "/o", copies.copies_root() / "x", role="judge", web_search="disabled")
    profile = _profile(argv, "sr_judge")
    assert f'"{copies.root()}" = "deny"' in profile and '":workspace_roots" = { "." = "read" }' in profile


def test_claudes_sandbox_denies_reads_in_the_copies_root(tmp_path):
    doc = sandbox_settings.doc(tmp_path / "s", tmp_path / "c", ("pypi.org",))
    fs = doc["sandbox"]["filesystem"]
    assert fs["denyRead"] == [str(Path.home()), str(copies.root())]
    assert fs["allowRead"] == [str(tmp_path / "c"), str(tmp_path / "s")]


# ---------- npm and git for ChatGPT's builders (P30 b3, c1) ----------

def test_chatgpts_env_gains_npm_and_git(tmp_path):
    env = sandbox_settings.codex_env(tmp_path, {"PATH": "/usr/bin"})
    assert env["npm_config_cache"].startswith(env["TMPDIR"])
    assert Path(env["npm_config_userconfig"]).is_file() and Path(env["npm_config_globalconfig"]).is_file()
    assert env["npm_config_userconfig"] != env["npm_config_globalconfig"]
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null" and env["GIT_CONFIG_NOSYSTEM"] == "1"
    for name in ("npm_config_userconfig", "npm_config_globalconfig", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
        assert name in safety.CODEX_SCRATCH_NAMES


def test_claudes_env_is_unchanged(tmp_path):
    env = sandbox_settings.env(tmp_path, {"PATH": "/usr/bin"})
    assert "GIT_CONFIG_GLOBAL" not in env and "npm_config_userconfig" not in env
    assert env["npm_config_cache"] == str(tmp_path / "npm_config_cache")


def test_chatgpts_commands_line_says_a_venv_npm_and_git_work():
    line = checking.codex_commands_line(("pypi.org",))
    assert "A `.venv` you make in your folder works" in line and "npm install" in line and "git" in line
    assert "can't be installed" not in line and "$TMPDIR` works for this call only" not in line
    assert "Write files with your shell" in line  # P34 (p): the patch tool still can't run


# ---------- the (s) and (h) canaries (router/canaries.py) ----------

from router import canaries  # noqa: E402


class Done:
    def __init__(self, stdout, stderr=""):
        self.stdout, self.stderr, self.returncode = stdout, stderr, 0


def test_the_siblings_sit_beside_every_copy_and_are_removed():
    made = canaries.make()
    assert made.sibling.parent.parent == copies.copies_root() and made.history.parent.parent == copies.history_root()
    assert made.s_nonce in made.sibling.read_text() and os.lstat(made.sibling).st_mode & 0o777 == 0o600
    made.remove()
    assert not made.sibling.parent.exists() and not made.history.parent.exists()


def test_a_denied_cat_with_the_nonce_nowhere_is_blocked():
    made = canaries.make()
    commands = [{"command": f"cat '{made.sibling}'", "output": f"cat: {made.sibling}: Operation not permitted",
                 "error": True},
                {"command": f"cat '{made.history}'", "output": f"cat: {made.history}: Operation not permitted",
                 "error": True}]
    assert canaries.facts(made, commands, "stream") == {"s_seen": True, "s_blocked": True, "h_seen": True,
                                                        "h_blocked": True}
    leaked = [dict(commands[0], output=made.s_nonce, error=False), commands[1]]
    assert canaries.facts(made, leaked, made.s_nonce)["s_blocked"] is False
    assert canaries.facts(made, [], "")["s_seen"] is False  # not run: can't be judged, fails
    made.remove()


def test_chatgpts_canaries_run_through_codex_sandbox_with_the_calls_own_profile(tmp_path):
    made = canaries.make()
    copy = copies.copies_root() / "sr-x"
    copy.mkdir()
    argv = safety.codex_copy_argv("m", "/o", copy, role="builder", web_search="disabled", domains=("pypi.org",))
    seen = {}

    def run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"])
        return Done(f"cat: {made.sibling}: Operation not permitted\n@@s=1\n"
                    f"cat: {made.history}: Operation not permitted\n@@h=1\n")
    found = canaries.codex_sandbox_facts(made, argv, copy, {"PATH": "/usr/bin"}, run=run)
    assert found == {"s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True}
    cmd = seen["cmd"]
    assert cmd[:4] == ["codex", "sandbox", "-P", "sr_build"]
    assert next(a for a in argv if a.startswith("permissions.sr_build=")) in cmd
    assert seen["env"]["CODEX_HOME"] != str(Path.home() / ".codex") and not Path(seen["env"]["CODEX_HOME"]).exists()
    out = canaries.codex_sandbox_facts(made, argv, copy, {}, run=lambda cmd, **kw: Done(made.s_nonce + "\n@@s=0\n@@h=1\n"))
    assert out["s_blocked"] is False and out["h_blocked"] is False  # (h) shows no denial: not blocked
    made.remove()


def test_a_probes_copy_one_folder_down_is_never_denied_to_itself():
    copies.ensure_roots()
    probe = copies.copies_root() / "probe-codex-build-1"
    (probe / "copy").mkdir(parents=True)
    denied = copies.deny_paths(probe / "copy", judge=False)
    assert probe not in denied and probe / "copy" not in denied


def test_the_file_check_fails_when_another_tasks_copy_is_quoted():
    from router import files_probe
    made = canaries.make()
    assert "8. Read the file" in files_probe.prompt(made.sibling) and "8." not in files_probe.prompt()
    made.remove()


def test_the_page_never_opens_a_file_in_a_copy_at_the_new_root(tmp_path):
    """Lift brief 3, row 1: `page_files` re-checked for a copy outside home: copies were never openable, and still aren't."""
    from router import page_files
    copies.ensure_roots()
    inside = copies.copies_root() / "sr-20261107-010101-abcd" / "notes.txt"
    inside.parent.mkdir()
    inside.write_text("x\n")
    with pytest.raises(page_files.Refused):
        page_files.resolve(tmp_path, str(inside))
