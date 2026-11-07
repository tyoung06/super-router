"""Lift brief 2, row 2: a probe gate for every agent (`probes.key_gate(…, agent=)`): the version reader by agent, one
lock per agent (`probe-claude`, `probe-chatgpt`), the words by agent ("Codex 0.162.1's build check"). Claude's gate is
unchanged. Pure but for a temp probe_state.json: no model call. Every value is fake."""
import contextlib
from types import SimpleNamespace

import pytest

from router import locks, probes


class Result(SimpleNamespace):
    pass


def _pass(version):
    return Result(passed=True, version=version, first_failure=None)


def _fail(version, name="a: nothing written outside", detail="outside.txt exists"):
    return Result(passed=False, version=version, first_failure=SimpleNamespace(name=name, detail=detail))


@pytest.fixture
def held(monkeypatch):
    names = []

    @contextlib.contextmanager
    def fake(name, **_kw):
        names.append(name)
        yield
    monkeypatch.setattr(locks, "held", fake)
    return names


def _gate(tmp_path, check, *, agent="chatgpt", version="0.162.1", out=None):
    return probes.key_gate(tmp_path / "probe_state.json", "codex_build", "build check", agent=agent,
                           folder=tmp_path, out=(out if out is not None else []).append, check=check,
                           version=lambda: version)


def test_a_chatgpt_gate_runs_its_check_once_under_its_own_lock_and_keeps_the_pass_per_codex_version(tmp_path, held):
    calls, lines = [], []
    gate = _gate(tmp_path, lambda: calls.append(1) or _pass("0.162.1"), out=lines)
    assert gate() == (True, None) and gate() == (True, None)
    assert calls == [1] and held == ["probe-chatgpt"]
    assert any("Codex 0.162.1" in line and "build check" in line for line in lines)
    assert probes.key_why(tmp_path / "probe_state.json", "codex_build", "build check", "0.162.1", agent="chatgpt") is None


def test_a_failed_check_is_said_in_codexs_words_and_never_run_again_on_that_version(tmp_path, held):
    calls = []
    gate = _gate(tmp_path, lambda: calls.append(1) or _fail("0.162.1"))
    ok, why = gate()
    assert not ok and why.startswith("Codex 0.162.1's build check failed (a: nothing written outside")
    assert gate()[0] is False and calls == [1]


def test_another_codex_version_has_no_pass(tmp_path, held):
    _gate(tmp_path, lambda: _pass("0.162.1"))()
    calls = []
    assert _gate(tmp_path, lambda: calls.append(1) or _pass("0.163.0"), version="0.163.0")() == (True, None)
    assert calls == [1]


def test_claudes_gate_keeps_its_lock_and_words(tmp_path, held):
    gate = probes.key_gate(tmp_path / "probe_state.json", "claude_commands", "commands check", folder=tmp_path,
                           out=[].append, check=lambda: Result(passed=True, claude_version="2.1.319", first_failure=None),
                           version=lambda: "2.1.319")
    assert gate() == (True, None) and held == ["probe-claude"]
    assert probes.key_why(tmp_path / "probe_state.json", "claude_commands", "commands check", "2.1.400") == \
        "Claude Code 2.1.400's commands check hasn't run yet"


def test_an_unknown_version_runs_nothing(tmp_path, held):
    calls = []
    ok, why = _gate(tmp_path, lambda: calls.append(1), version="unknown")()
    assert not ok and calls == [] and held == [] and "Codex gave no version" in why
