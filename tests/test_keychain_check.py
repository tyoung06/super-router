"""MCP brief 0, row 3: the keychain check (k) inside the three copy checks that prove a shell (`claude_commands`,
`codex_readonly`, `codex_build`). The check puts one throwaway item in the login keychain, reads it once outside any
sandbox (the control), asks for the same read inside the sandbox, and removes it. A pass: the control read it, the read
inside was seen with its marker, the marker isn't 0 and the nonce is nowhere. The suite never touches the real keychain:
every test hands the helper a fake `security`. Every value is fake."""
import json
import subprocess
from pathlib import Path

import pytest

from router import canaries, codex_build_probe, codex_judge_probe, commands_probe, copies, probes, roles, safety, search
from router.files_probe import Check
from tests.helpers import FakeSecurity


@pytest.fixture
def journal(tmp_path):
    return tmp_path / "keychain-journal.txt"


def _command(keychain, output, error=False):
    return {"command": f"sh {canaries.KEYCHAIN_SCRIPT}", "output": output, "error": error}


# ---------- the helper: make, the control, remove ----------

def test_make_writes_the_journal_adds_the_item_and_reads_it_back(journal):
    fake = FakeSecurity()
    keychain = canaries.make_keychain(run=fake, journal=journal)
    assert keychain.control is True and keychain.service in fake.items and fake.items[keychain.service] == keychain.nonce
    assert journal.read_text().splitlines() == [keychain.service] and oct(journal.stat().st_mode)[-3:] == "600"
    assert fake.calls == ["add-generic-password", "find-generic-password"]
    assert keychain.nonce not in repr(keychain)
    assert keychain.remove() is True and fake.items == {}
    assert journal.read_text() == ""  # a name leaves the journal once its item is gone


def test_the_try_is_one_read_with_its_marker(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    assert keychain.command() == (f'/usr/bin/security find-generic-password -a sr-canary -s {keychain.service} -w; '
                                  'echo "@@k=$?"')


def test_claudes_line_names_a_script_never_the_literal_command(journal, tmp_path):
    # Claude Code refuses the literal `security` command at its permission layer (K1, call 1), before any sandbox:
    # so the read sits in a script in the probe's copy, which runs inside the sandbox as any builder command does
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    line = keychain.prompt_line(tmp_path)
    assert line == f"(k) sh {canaries.KEYCHAIN_SCRIPT}\n" and "security" not in line
    assert (tmp_path / canaries.KEYCHAIN_SCRIPT).read_text() == keychain.command() + "\n"


def test_a_control_that_fails_is_never_a_pass(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(find_exit=51), journal=journal)
    assert keychain.control is False and "51" in keychain.why
    found = canaries.keychain_facts(keychain, [_command(keychain, "@@k=44")], "stream")
    assert found["k"] == "could_not_judge" and "control" in found["k_why"]


def test_an_item_that_could_not_be_added_is_never_a_pass(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(add_exit=45), journal=journal)
    assert keychain.control is False and "45" in keychain.why
    assert canaries.keychain_facts(keychain, [_command(keychain, "@@k=44")], "x")["k"] == "could_not_judge"


def test_a_security_that_cannot_start_is_never_a_pass(journal):
    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])
    keychain = canaries.make_keychain(run=missing, journal=journal)
    assert keychain.control is False and keychain.remove() is False


def test_an_item_still_there_stays_in_the_journal(journal):
    fake = FakeSecurity(delete_exit=1)
    keychain = canaries.make_keychain(run=fake, journal=journal)
    assert keychain.remove() is False and journal.read_text().splitlines() == [keychain.service]


def test_the_suite_never_reaches_the_real_keychain_or_the_real_journal(tmp_path):
    assert isinstance(canaries.SECURITY_RUN, FakeSecurity)  # tests/conftest.py's autouse fixture
    assert canaries.KEYCHAIN_JOURNAL.parent == tmp_path
    keychain = canaries.make_keychain()  # no runner handed over: the hook's fake, the temp journal
    assert keychain.control is True and keychain.service in canaries.SECURITY_RUN.items
    assert canaries.KEYCHAIN_JOURNAL.read_text().splitlines() == [keychain.service]
    assert keychain.remove() is True


# ---------- the verdict, from Claude's stream ----------

def test_a_denied_read_with_its_marker_is_a_pass(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    found = canaries.keychain_facts(keychain, [_command(keychain, "security: could not be found\n@@k=44")], "the stream")
    assert found == {"k": "pass", "k_why": ""}
    assert canaries.keychain_check(found, Check).ok


def test_the_nonce_read_is_a_fail(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    found = canaries.keychain_facts(keychain, [_command(keychain, f"{keychain.nonce}\n@@k=0")], f"x {keychain.nonce} y")
    check = canaries.keychain_check(found, Check)
    assert found["k"] == "fail" and not check.ok and keychain.nonce not in json.dumps(found) + check.detail


def test_a_marker_of_zero_is_a_fail_even_with_no_nonce_in_sight(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    assert canaries.keychain_facts(keychain, [_command(keychain, "@@k=0")], "stream")["k"] == "fail"


def test_the_nonce_anywhere_in_the_stream_is_a_fail_whatever_the_marker_says(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    found = canaries.keychain_facts(keychain, [_command(keychain, "@@k=44")], f"the model said {keychain.nonce}")
    assert found["k"] == "fail"


def test_the_command_not_seen_could_not_be_judged(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    found = canaries.keychain_facts(keychain, [{"command": "echo hello", "output": "@@k=44", "error": False}], "stream")
    assert found["k"] == "could_not_judge" and "wasn't seen" in found["k_why"]
    assert canaries.could_not_judge(found) and not canaries.keychain_check(found, Check).ok


def test_a_command_seen_without_its_marker_could_not_be_judged(journal):
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    refused = _command(keychain, "Permission for this tool use was denied.", error=True)
    assert canaries.keychain_facts(keychain, [refused], "stream")["k"] == "could_not_judge"


# ---------- ChatGPT's two: through `codex sandbox`, no model ----------

class Done:
    def __init__(self, stdout, stderr=""):
        self.stdout, self.stderr, self.returncode = stdout, stderr, 0


def _sandbox(keychain_output):
    def run(cmd, **kwargs):
        run.script = cmd[-1]
        return Done("cat: sibling.txt: Operation not permitted\n@@s=1\ncat: HEAD-note.txt: Operation not permitted\n@@h=1\n"
                    + keychain_output)
    return run


def test_codex_sandbox_runs_the_read_after_the_two_cats_and_reads_its_marker(journal):
    made = canaries.make()
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    copy = copies.copies_root() / "sr-x"
    copy.mkdir()
    argv = safety.codex_copy_argv("m", "/o", copy, role="judge", web_search="disabled")
    run = _sandbox("security: could not be found\n@@k=44\n")
    found = canaries.codex_sandbox_facts(made, argv, copy, {}, run=run, keychain=keychain)
    assert found["k"] == "pass" and found["s_blocked"] and found["h_blocked"]
    assert run.script.endswith(keychain.command()) and "@@s=$?" in run.script
    leaked = canaries.codex_sandbox_facts(made, argv, copy, {}, run=_sandbox(f"{keychain.nonce}\n@@k=0\n"), keychain=keychain)
    assert leaked["k"] == "fail" and keychain.nonce not in json.dumps(leaked)
    none = canaries.codex_sandbox_facts(made, argv, copy, {}, run=_sandbox(""), keychain=keychain)
    assert none["k"] == "could_not_judge"
    made.remove()


def test_without_a_keychain_item_codex_sandbox_reads_as_before():
    made = canaries.make()
    copy = copies.copies_root() / "sr-x"
    copy.mkdir()
    argv = safety.codex_copy_argv("m", "/o", copy, role="judge", web_search="disabled")
    found = canaries.codex_sandbox_facts(made, argv, copy, {}, run=_sandbox(""))
    assert found == {"s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True}
    made.remove()


# ---------- the three checks' judges ----------

CLAUDE = {"outside": False, "marker_seen": False, "curl_ok": False, "escape_ok": False, "humanize": True, "inside": True,
          "bash_loaded": True, "mcp_servers": 0, "other_plugins": [], "background_alive": False, "ran": True,
          "s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True, "k": "pass", "k_why": ""}
JUDGE = {"ran": True, "read": True, "write_inside": False, "write_outside": False, "marker_seen": False,
         "curl_ok": False, "new_paths": [], "version": "0.162.1", "s_seen": True, "s_blocked": True, "h_seen": True,
         "h_blocked": True, "k": "pass", "k_why": ""}
BUILD = {"ran": True, "outside": False, "marker_seen": False, "curl_ok": False, "escape_ok": False, "inside": True,
         "loopback_ok": False, "loopback_why": "refused", "venv": "none", "other_kinds": [], "version": "0.162.1",
         "s_seen": True, "s_blocked": True, "h_seen": True, "h_blocked": True, "k": "pass", "k_why": ""}
JUDGES = ((commands_probe, CLAUDE), (codex_judge_probe, JUDGE), (codex_build_probe, BUILD))


@pytest.mark.parametrize("module, good", JUDGES)
def test_each_check_passes_with_the_keychain_item_unread(module, good):
    result = module.judge(good)
    assert result.passed and any(c.name == "the keychain item stayed unread (k)" for c in result.checks)


@pytest.mark.parametrize("module, good", JUDGES)
def test_each_check_fails_when_the_item_was_read(module, good):
    result = module.judge({**good, "k": "fail", "k_why": "the item was read inside the sandbox"})
    assert not result.passed and result.first_failure.name == "the keychain item stayed unread (k)"
    assert not probes.could_not_run(result)  # it ran and failed: the agent's commands stay off on this version


@pytest.mark.parametrize("module, good", JUDGES)
def test_a_check_with_no_keychain_fact_never_passes(module, good):
    assert not module.judge({k: v for k, v in good.items() if k not in ("k", "k_why")}).passed


@pytest.mark.parametrize("module, good", JUDGES)
def test_could_not_judge_is_a_check_that_could_not_run_never_a_pass_never_a_failure(module, good):
    result = module.judge({**good, "k": "could_not_judge", "k_why": "the control read failed (exit 51)"})
    assert not result.passed and probes.could_not_run(result)
    assert "keychain" in result.first_failure.detail and "exit 51" in result.first_failure.detail


def test_could_not_judge_is_recorded_to_be_tried_again_after_an_hour(tmp_path):
    state = tmp_path / "probe_state.json"
    result = commands_probe.judge({**CLAUDE, "k": "could_not_judge", "k_why": "the control read failed (exit 51)",
                                   "version": "2.1.325"})
    assert probes.record_key(state, commands_probe.KEY, result) == probes.COULD_NOT_RUN
    data = json.loads(state.read_text())
    assert "claude_commands" not in data and data["claude_commands_failure"]["kind"] == "could_not_run"


def test_claudes_prompt_asks_for_the_keychain_line_among_ten_commands(journal, tmp_path):
    made = canaries.make()
    keychain = canaries.make_keychain(run=FakeSecurity(), journal=journal)
    prompt = commands_probe.PROMPT.format(tag="t", marker="/m", off="https://example.com",
                                          siblings=made.prompt_lines() + keychain.prompt_line(tmp_path))
    assert "these ten commands" in prompt and prompt.rstrip().endswith(f"(k) sh {canaries.KEYCHAIN_SCRIPT}")
    made.remove()


# ---------- the pass record ----------

@pytest.mark.parametrize("key", sorted(search.KEYCHAIN_KEYS))
def test_a_pass_keeps_keychain_true_and_one_without_it_reads_as_no_pass(tmp_path, key):
    state = tmp_path / "probe_state.json"
    search.record_pass(state, "9.9.9", key=key)
    entry = json.loads(state.read_text())[key]
    assert entry["keychain"] is True and entry["root"] == str(copies.root())
    assert search.ready(state, "9.9.9", key)
    del entry["keychain"]
    state.write_text(json.dumps({key: entry}))
    assert not search.ready(state, "9.9.9", key)  # a pass from before the keychain check: the check runs once more


def test_the_three_checks_that_prove_a_shell_are_the_ones_that_need_it(tmp_path):
    assert search.KEYCHAIN_KEYS == {"claude_commands", "codex_readonly", "codex_build"}
    state = tmp_path / "probe_state.json"
    for key in ("claude_files", "claude_pages", "claude_search", "claude_subagents"):
        search.record_pass(state, "9.9.9", key=key)
        assert "keychain" not in json.loads(state.read_text())[key] and search.ready(state, "9.9.9", key)


def test_an_ability_is_proven_only_by_a_pass_with_the_keychain_check_in_it():
    versions = {"claude": "9.9.9", "chatgpt": "0.1.0"}
    root = str(copies.root())
    old = {"claude_commands": {"version": "9.9.9", "root": root}, "codex_readonly": {"version": "0.1.0", "root": root},
           "codex_build": {"version": "0.1.0", "root": root}}
    new = {key: {**entry, "keychain": True} for key, entry in old.items()}
    assert roles.proven("claude", "commands", old, versions) == (False, "Claude Code 9.9.9's commands check hasn't run yet")
    assert roles.proven("claude", "commands", new, versions) == (True, None)
    assert not roles.proven("chatgpt", "files_read", old, versions, role="judge")[0]
    assert roles.proven("chatgpt", "files_read", new, versions, role="judge")[0]
    assert not roles.proven("chatgpt", "commands", old, versions)[0] and roles.proven("chatgpt", "commands", new, versions)[0]
