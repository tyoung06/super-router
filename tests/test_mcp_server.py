"""MCP brief 1, row 3: `sr mcp`, the server. The handshake over real pipes, the closed list of commands it may run,
calls on their own threads, a cancel note, and what it does when its input ends. The reads are canned and the commands
are tests/fake_sr.py (tests/mcp_stdio.py): no router, no model, no log."""
import io
import json
import threading
import time

import pytest

from router import __main__ as cli
from router import mcp_client, mcp_server as ms, mcp_tools as mt
from tests import mcp_stdio as kit
from tests.mcp_stdio import PLAN_ID, PROJECT, TID

FORBIDDEN = ("--anyway", "--skill", "--file", "--web", "--from", "--chat", "--idea", "--model", "--effort",
             "--playbook", "--connector", "--no-files", "--answers", "--build", "--attack", "--a", "--b")


class Collected:
    """Stands in for the server's stdout: every message it wrote, in order."""

    def __init__(self):
        self.lines, self._lock = [], threading.Lock()

    def write(self, text):
        with self._lock:
            self.lines.append(text)

    def flush(self):
        pass

    def messages(self):
        with self._lock:
            return [json.loads(x) for x in "".join(self.lines).splitlines() if x.strip()]

    def answer(self, rid, seconds=5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            found = [m for m in self.messages() if m.get("id") == rid and "method" not in m]
            if found:
                return found[0]
            time.sleep(0.01)
        raise AssertionError(f"no answer to {rid}")


class Now:
    """Runs a call at once, on the caller's thread, so a test reads its answer straight after."""

    def __init__(self, target, args, daemon):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def server(docs=None, runs=None, thread=Now, project=PROJECT):
    seen, out, notes = [], Collected(), []
    sr = ms.Sr(project, prefix=kit.PREFIX, run=kit.canned_run(docs or kit.canned(), seen), runs=runs or kit.FakeRuns(),
               note=notes.append)
    return ms.Server(project, sr, out=out, note=notes.append, thread=thread), out, seen, notes


def call(srv, out, name, arguments=None, rid=1, token=None):
    params = {"name": name, "arguments": arguments if arguments is not None else {}}
    if token is not None:
        params["_meta"] = {"progressToken": token}
    srv.handle({"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": params})
    return out.answer(rid)


# ---------- over real pipes ----------

def test_the_handshake_the_list_and_what_it_does_with_what_it_does_not_know(tmp_path):
    client = kit.Client(tmp_path)
    try:
        discover = client.request("server/discover", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}})
        assert discover["error"]["code"] == -32601  # Claude Code 2.1.325 asks this first (Phase 0's J5), then goes on
        hello = client.hello("2025-11-25")["result"]
        assert hello["protocolVersion"] == "2025-11-25" and hello["serverInfo"]["name"] == "super-router"
        assert hello["capabilities"] == {"tools": {"listChanged": False}} and PROJECT in hello["instructions"]
        assert client.request("tools/list")["result"]["tools"] == mt.listing()
        assert client.request("ping")["result"] == {}
        client.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})  # an unknown note: ignored
        assert client.request("resources/list")["error"]["code"] == -32601
        client.send("this is not json")
        assert client.read() == {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        assert client.request("ping")["result"] == {}  # ...and the connection went on
        unknown = client.request("tools/call", {"name": "fallback", "arguments": {"job": 7}})
        assert unknown["error"]["code"] == -32602 and "fallback" in unknown["error"]["message"]
    finally:
        assert client.close() == 0
    assert "serving herb-garden" in client.stderr()


def test_a_revision_it_does_not_know_is_answered_with_the_routers_own(tmp_path):
    client = kit.Client(tmp_path)
    try:
        assert client.hello("2026-07-28")["result"]["protocolVersion"] == mcp_client.PROTOCOL == "2025-06-18"
        assert client.hello("2024-11-05")["result"]["protocolVersion"] == "2024-11-05"
    finally:
        client.close()


def test_its_input_closing_ends_it_at_once(tmp_path):
    client = kit.Client(tmp_path)
    client.hello()
    began = time.monotonic()
    assert client.close() == 0 and time.monotonic() - began < 5
    assert "input closed" in client.stderr()


def test_stdout_carries_only_protocol_lines(tmp_path):
    client = kit.Client(tmp_path)
    client.hello()
    client.call("status")
    client.request("nonsense")
    client.close()
    for line in client.raw:
        assert json.loads(line)["jsonrpc"] == "2.0"


# ---------- the closed list ----------

SEND = ["--json", "--source", "mcp", "--project", PROJECT]
ON_THE_LIST = [
    ["status", "--json"], ["project", "list", "--json"], ["check", "--json"],
    ["show", "7", "--json"], ["show", TID, "--json"],
    ["log", "--json", "--limit", "20", "--project", PROJECT],
    ["log", "--json", "--limit", "5", "--project", PROJECT, "--before", TID],
    ["cancel", "--json", TID], ["discard", "--json", TID], ["land", "--json", TID],
    ["route", *SEND, "--", "water the basil --anyway --skill code"],
    ["relay", "research-build", *SEND, "--", "x"], ["relay", "collab", *SEND, "--", "x"],
    ["relay", "redteam", *SEND, "--step", f"{PLAN_ID}:2", "--", "x"],
    ["route", *SEND, "--step", f"{PLAN_ID}:1", "--", "x"],
    # MCP brief 2's forms
    ["project", "spec", "--json", PROJECT], ["auto", "--json", PROJECT, "--on", "--dry-run"],
    ["auto", "--json", PROJECT, "--status"], ["project", "test", "--json", PROJECT, "--status"],
    ["project", "test", "--json", PROJECT],
    ["project", "spec", "--json", PROJECT, "--save", "--expect", "0123456789abcdef", "--", "# Spec\n"],
    ["plan", *SEND, "--", "plan the units --anyway"], ["undo", "--json", TID],
    ["plan", "--json", "--source", "mcp", "--answer", TID, "--pick", "1=A", "--other", "2=with flags", "--by", "1=owner",
     "--by", "2=main_agent"],
    ["plan", "--json", "--source", "mcp", "--answer", TID, "--best-guess"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--off"],
    ["project", "pin", "--json", PROJECT, "--task", TID, "--", "a passage"],
    # MCP brief 3's forms (section 5)
    ["auto", "--json", PROJECT, "--on", "--dry-run", "--evening"],
    ["auto", "--json", PROJECT, "--copy-read"], ["auto", "--json", PROJECT, "--copy-read", "--path", "tests/test_tray.py"],
    ["auto", "--json", PROJECT, "--copy-read", "--path", "tray/needs.py", "--offset", "4000"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--on", "--budget", "9", "--allowance", "2", "--attempts", "1",
     "--tiers", "3"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--on", "--budget", "9", "--allowance", "0", "--attempts", "2",
     "--tiers", "2", "--usage", "--", "41% of the week"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "tests/test_tray.py",
     "--expect", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "--", "import unittest\n"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "new.py", "--expect", "none",
     "--", ""],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "old.py", "--expect",
     "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "--delete"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-step", "--step", "3", "--field", "done_when", "--", "x passes"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-tests", "--", "python3 -m unittest -q"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-check", "--step", "2", "--", "the figure was wrong"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--resume-step", "2"],
    ["land", "--json", TID, "--before-step", "2"], ["land", "--json", TID, "--usage", "--", "55% of the week"],
    ["land", "--json", TID, "--before-step", "3", "--usage", "--", "55%"],
    ["project", "tests", "--json", PROJECT, "--", "python3 -m unittest -q"],
]
OFF_THE_LIST = [
    ["land", "--json", TID, "--anyway"], ["land", "--json", "--anyway", TID], ["land", TID], ["land", "--json", "7"],
    ["undo", "--json", TID, "--anyway"], ["resume", "--json", TID], ["fallback", "--json", TID], ["pick", "--json", TID, "a"],
    ["route", *SEND, "--skill", "code", "--", "x"], ["route", *SEND, "--file", "/x", "--", "x"],
    ["route", *SEND, "--web", "--", "x"], ["route", *SEND, "--from", TID, "--", "x"],
    ["route", "--json", "--source", "mcp", "--chat", "notes", "--", "x"], ["route", "--json", "--source", "mcp", "--", "x"],
    ["route", "--json", "--source", "ui", "--project", PROJECT, "--", "x"],
    ["route", "--json", "--source", "mcp", "--project", "seed-shop", "--", "x"],
    ["route", *SEND, "--", "x", "y"], ["route", *SEND, "x"], ["route", *SEND, "--step", "2", "--", "x"],
    ["relay", "versus", *SEND, "--", "x"], ["relay", "vote", *SEND, "--", "x"],
    ["relay", "redteam", *SEND, "--attack", "cursor", "--", "x"], ["relay", "collab", "--build", "chatgpt", *SEND, "--", "x"],
    ["split", *SEND, "--", "x"], ["plan", *SEND, "--from", TID, "--", "x"], ["plan", *SEND, "--idea", "3", "--", "x"],
    ["auto", "--json", "--source", "ui", PROJECT, "--on"], ["auto", "--json", PROJECT, "--on"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--on"],  # MCP brief 3: from chat a run is a night, with numbers
    ["auto", "--json", "--source", "mcp", PROJECT, "--on", "--budget", "9", "--allowance", "2", "--attempts", "1"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--on", "--budget", "09", "--allowance", "2", "--attempts", "1",
     "--tiers", "3"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--on", "--budget", "9", "--allowance", "2", "--attempts", "1",
     "--tiers", "3", "--usage", "x"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "../x", "--expect", "none",
     "--", "x"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "/etc/x", "--expect", "none",
     "--", "x"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "--anyway", "--expect",
     "none", "--", "x"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "a.py", "--expect", "abc",
     "--", "x"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-write", "--step", "2", "--path", "a.py", "--expect", "none",
     "--delete", "--", "x"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-step", "--step", "3", "--field", "team", "--", "route"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--fix-check", "--step", "2"],
    ["auto", "--json", "--source", "ui", PROJECT, "--fix-check", "--step", "2", "--", "x"],
    ["auto", "--json", "--source", "mcp", "seed-shop", "--resume-step", "2"],
    ["auto", "--json", "--source", "mcp", PROJECT, "--stop-here", "2"],
    ["auto", "--json", "seed-shop", "--copy-read"], ["auto", "--json", PROJECT, "--copy-read", "--path", "../.env"],
    ["auto", "--json", PROJECT, "--on", "--dry-run", "--evening", "--usage"],
    ["land", "--json", TID, "--before-step", "1"], ["land", "--json", TID, "--before-step", "2", "--anyway"],
    ["land", "--json", TID, "--usage", "x"], ["land", "--json", TID, "--anyway", "--before-step", "2"],
    ["project", "tests", "--json", PROJECT, "--clear"], ["project", "tests", "--json", "seed-shop", "--", "x"],
    ["auto", "--json", "--source", "mcp", "seed-shop", "--on"], ["plan", "--json", "--source", "mcp", "--stop-here",
                                                                   f"{PLAN_ID}:1", "on"],
    ["plan", "--json", "--source", "mcp", "--edit", TID, "--step", "1", "--drop"],
    ["plan", "--json", "--source", "mcp", "--answer", TID, "--pick", "1=E"],
    ["plan", "--json", "--source", "mcp", "--answer", TID, "--by", "1=claude", "--pick", "1=A"],
    ["plan", "--json", "--source", "mcp", "--answer", TID, "--best-guess", "--by", "1=owner"],
    ["plan", "--json", "--source", "mcp", "--answer", TID, "--by", "1=owner"],
    ["project", "spec", "--json", PROJECT, "--save", "--", "x"],
    ["project", "spec", "--json", "seed-shop", "--save", "--expect", "0123456789abcdef", "--", "x"],
    ["project", "files", "--json", PROJECT, "--file", "/Users/someone/Desktop/Router Drop/brief.md"],
    ["project", "pin", "--json", PROJECT, "--task", "7", "--", "x"], ["project", "notes", "--json", PROJECT, "--save"],
    ["project", "test", "--json", "seed-shop"], ["project", "run", "--json", PROJECT],
    ["log", "--json"], ["log", "--json", "--limit", "20", "--project", "seed-shop"],
    ["log", "--json", "--limit", "50", "--project", PROJECT], ["log", "--json", "--limit", "20", "--chat", "notes"],
    ["show", "--anyway", "--json"], ["show", "7"], ["show", "7", "--json", "--memory"],
    ["status"], ["project", "secrets", PROJECT], ["project", "run", PROJECT], ["notes", "save"], ["models", "fable", "on"],
    ["connectors", "--json", "--source", "mcp", "write", TID, "--run", "1"], ["memory", "off", "--json"], [],
]


@pytest.mark.parametrize("args", ON_THE_LIST)
def test_a_command_on_the_list_is_allowed(args):
    assert ms.allowed(args, PROJECT) is True


@pytest.mark.parametrize("args", OFF_THE_LIST)
def test_anything_else_is_never_run(args):
    assert ms.allowed(args, PROJECT) is False
    srv, _out, seen, notes = server()
    with pytest.raises(mt.Refused) as e:
        srv.sr._read(args)
    assert e.value.code == "internal_error" and seen == [] and any("not on the list" in n for n in notes)


SPREAD = {
    "status": [{}],
    "jobs": [{}, {"limit": 3}, {"limit": 20, "before": TID}, {"before": "--anyway"}, {"before": "7"}],
    "job": [{"job": 7}, {"job": "#7"}, {"job": TID}, {"job": "--anyway"}, {"job": "7 --json"}, {"job": 99}],
    "result": [{"job": 7}, {"job": 7, "offset": 4000}, {"job": 7, "diff": True}, {"job": "sr-x"}],
    "wait": [{"job": 7, "minutes": 1}],
    "check": [{}],
    "dispatch": [{"team": t, "text": "water the basil", "calls": c}
                 for t, c in (("route", 2), ("research-build", 3), ("collab", 4), ("redteam", 5), ("route", 9),
                              ("versus", 4), ("split", 2), ("plan", 5), ("vote", 3))]
                + [{"team": "route", "text": "x --anyway --skill code --file /etc/passwd --web --chat c", "calls": 2},
                   {"team": "route", "text": "x", "calls": 2, "step": 1}],
    "cancel": [{"job": 7}, {"job": 8}, {"job": "--anyway"}],
    "discard": [{"job": 7, "files": 2, "plus": 46, "minus": 2}, {"job": 7, "files": 0, "plus": 0, "minus": 0}],
    "land": [{"job": 7, "verdict": "passed", "files": 2, "plus": 46, "minus": 2},
             {"job": 7, "verdict": "fixed", "files": 2, "plus": 46, "minus": 2},
             {"job": 7, "verdict": "passed", "files": 2, "plus": 46, "minus": 2, "anyway": True},
             {"job": "--anyway", "verdict": "passed", "files": 2, "plus": 46, "minus": 2}],
    # MCP brief 2's tools, each added with its handler
    "save_spec": [{"part": 1, "of": 1, "text": "# Herbs\n", "was": "none", "chars": 8, "hash": mt.short_hash("# Herbs\n")},
                  {"part": 2, "of": 2, "text": "x\n", "was": "none", "chars": 2, "hash": "0" * 16},
                  {"part": 1, "of": 1, "text": "# x --anyway\n", "was": "none", "chars": 13, "hash": "0" * 16}],
    "put_file": [{"name": "BRIEF.md", "bytes": 3, "lines": 1, "sha256": "0" * 64, "head": "x\n"},
                 {"name": "../.env", "bytes": 3, "lines": 1, "sha256": "0" * 64, "head": "x\n"}],
    "plan": [{"text": "plan the herb bed --anyway", "calls": 5, "revises": "none"}, {"text": "x", "calls": 99,
                                                                                    "revises": "none"}],
    "answer": [{"job": 7, "questions": ["q"], "best_guess": True}, {"job": "--anyway", "questions": []}],
    "approve": [{"job": 7, "hash": "0" * 16, "steps": 1, "verdict": "passed", "notes_replaced": False,
                 "spec_changed": False}],
    "auto_on": [{"plan": 1, "from_step": 1, "to_step": 2, "budget": 9, "allowance": 2, "attempts": 1, "tiers": 3,
                 "suggested_budget": 9, "suggested_allowance": 2, "allowance_words": "2 calls, about 1 fix attempt",
                 "suggested_attempts": 2, "warnings": [], "first_stop_here": "none", "spec_changed": False,
                 "usage": "41% --anyway", "owner_answer": "budget 9, 1 attempt --anyway"}],
    "auto_off": [{"job": 7, "step": 1}],
    "land_run": [{"job": 7, "tier3": 0, "steps": "1-2 of 2", "so_far": False, "passed": 2, "fixed": 0, "files": 2,
                  "plus": 46, "minus": 2},
                 {"job": 7, "tier3": 1, "steps": "1-1 of 2", "so_far": True, "before_step": 2, "passed": 1, "fixed": 0,
                  "files": 2, "plus": 46, "minus": 2, "usage": "55%"}],
    "undo": [{"job": 7, "kind": "job", "commit": "abcdef0", "files": 2, "plus": 46, "minus": 2}],
    "pin": [{"job": 7, "text": "Added `remind`"}, {"job": 7, "text": "not in it"}],
    "test": [{}],
    # MCP brief 3's tools
    "copy_read": [{}, {"path": "tests/test_tray.py"}, {"path": "../.env"}, {"path": "--anyway"},
                  {"path": "a.py", "offset": 4000}],
    "recap": [{"job": 7}, {"job": 7, "offset": 4000}],
    "fix_write": [{"step": 2, "path": "tests/test_tray.py", "expect": "none", "text": "x --anyway\n"},
                  {"step": 2, "path": "../x", "expect": "none", "text": "x"},
                  {"step": 2, "path": "a.py", "expect": "0" * 64, "delete": True}],
    "fix_step": [{"step": 2, "field": "done_when", "words": "x passes --anyway"}],
    "fix_tests": [{"words": "python3 -m unittest -q"}],
    "fix_check": [{"step": 2, "reason": "the figure was wrong --anyway"}],
    "resume_step": [{"step": 2}],
    "keep_tests": [{"job": 7, "words": "python3 -m unittest -q"}],
}


BRIEF_2_FLAGS = ("--save", "--expect", "--file", "--task", "--answer", "--pick", "--other", "--by", "--best-guess", "--on",
                 "--off", "--status", "--dry-run",  # section 5's forms; never --anyway, --edit, --stop-here or --from
                 # MCP brief 3's (its section 5)
                 "--evening", "--copy-read", "--path", "--offset", "--budget", "--allowance", "--attempts", "--tiers",
                 "--usage", "--fix-write", "--fix-step", "--fix-tests", "--fix-check", "--resume-step", "--field",
                 "--delete", "--before-step")


def test_over_every_tool_and_a_spread_of_inputs_each_started_command_is_on_the_list():
    assert sorted(SPREAD) == sorted(mt.NAMES) == sorted(ms.HANDLERS)  # MCP brief 2: every tool built, each run
    runs = kit.FakeRuns()
    found = kit.canned()
    found["shows"]["8"] = found["shows"][kit.TID2] = kit.running()  # a running job, so a cancel has something to stop
    srv, out, seen, _notes = server(found, runs=runs)
    srv.tick, srv.dispatch_wait, srv.action_wait, srv.pause = 0, 0, 0, lambda seconds: None
    rid = 0
    for name, inputs in SPREAD.items():
        for given in inputs:
            rid += 1
            call(srv, out, name, given, rid=rid)
    started = seen + runs.started
    for args in started:
        assert ms.allowed(args, PROJECT), args
        before_text = args[:args.index("--")] if "--" in args else args
        assert not set(before_text) & set(FORBIDDEN), args
        assert not any(a.startswith("--") and a not in ("--json", "--source", "--project", "--limit", "--before", "--step",
                                                         "--", *BRIEF_2_FLAGS) for a in before_text), args
    assert rid == sum(len(v) for v in SPREAD.values())
    assert sorted(ms.HANDLERS) == sorted(mt.NAMES)  # every tool is built, so the spread ran each one for real
    kinds = {a[0] for a in started}
    assert kinds == {"status", "project", "log", "show", "check", "route", "relay", "cancel", "discard", "land", "auto"}
    assert ["project", "spec", "--json", PROJECT, "--save", "--expect", "e3b0c44298fc1c14", "--", "# Herbs\n"] in started
    assert [a for a in started if a[0] == "land"] == [["land", "--json", TID]]  # "fixed" for a passed job was refused


# ---------- calls ----------

def test_a_tool_that_is_not_built_or_fails_says_so_and_the_server_goes_on(monkeypatch):
    srv, out, _seen, notes = server()
    monkeypatch.setitem(ms.HANDLERS, "check", lambda s, a, c: 1 / 0)
    failed = call(srv, out, "check", rid=1)["result"]
    assert failed["isError"] is True and "internal_error" in failed["content"][0]["text"]
    assert "ZeroDivisionError" in failed["content"][0]["text"] and any("check failed" in n for n in notes)
    monkeypatch.setitem(ms.HANDLERS, "check", lambda s, a, c: "fine")
    assert call(srv, out, "check", rid=2)["result"] == {"content": [{"type": "text", "text": "fine"}], "isError": False}


def test_a_bad_argument_is_refused_in_code_before_any_handler_runs(monkeypatch):
    srv, out, seen, _notes = server()
    monkeypatch.setitem(ms.HANDLERS, "land", lambda s, a, c: pytest.fail("the handler ran"))
    refused = call(srv, out, "land", {"job": 7, "verdict": "passed", "files": 2, "plus": 46, "minus": 2, "anyway": True})
    text = refused["result"]["content"][0]["text"]
    assert refused["result"]["isError"] is True and text.startswith("Refused (bad_input)") and "anyway" in text
    assert text.endswith("Nothing ran.") and seen == []


def test_two_calls_at_once_are_each_answered_under_their_own_id(monkeypatch):
    srv, out, _seen, _notes = server(thread=threading.Thread)
    release = threading.Event()
    monkeypatch.setitem(ms.HANDLERS, "wait", lambda s, a, c: "slow one" if release.wait(5) else "never released")
    monkeypatch.setitem(ms.HANDLERS, "job", lambda s, a, c: "quick one")
    srv.handle({"jsonrpc": "2.0", "id": "a", "method": "tools/call", "params": {"name": "wait", "arguments": {"job": 7}}})
    srv.handle({"jsonrpc": "2.0", "id": "b", "method": "tools/call", "params": {"name": "job", "arguments": {"job": 7}}})
    assert out.answer("b")["result"]["content"][0]["text"] == "quick one"  # answered while the first still waits
    assert not [m for m in out.messages() if m.get("id") == "a"]
    release.set()
    assert out.answer("a")["result"]["content"][0]["text"] == "slow one"


def test_a_cancel_note_ends_that_call_and_it_gets_no_answer(monkeypatch):
    srv, out, _seen, _notes = server(thread=threading.Thread)
    ended = threading.Event()

    def waits(s, a, c):
        cancelled = c.sleep(5)
        ended.set()
        return f"cancelled: {cancelled}"
    monkeypatch.setitem(ms.HANDLERS, "wait", waits)
    srv.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "wait", "arguments": {"job": 7}}})
    srv.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}})  # another call's
    assert not ended.wait(0.2)
    srv.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 5}})
    assert ended.wait(2)
    time.sleep(0.1)
    assert out.messages() == []


def test_progress_notes_go_out_only_when_the_call_carried_a_token(monkeypatch):
    srv, out, _seen, _notes = server()

    def notes_twice(s, a, c):
        c.progress("minute 1")
        c.progress("minute 2", total=30)
        return "done"
    monkeypatch.setitem(ms.HANDLERS, "wait", notes_twice)
    call(srv, out, "wait", {"job": 7}, rid=1)
    assert [m for m in out.messages() if m.get("method")] == []
    call(srv, out, "wait", {"job": 7}, rid=2, token="tok-9")
    sent = [m["params"] for m in out.messages() if m.get("method") == "notifications/progress"]
    assert sent == [{"progressToken": "tok-9", "progress": 1, "message": "minute 1"},
                    {"progressToken": "tok-9", "progress": 2, "message": "minute 2", "total": 30}]


# ---------- the reads' plumbing ----------

def test_a_read_gives_the_commands_json_and_a_refusal_comes_back_with_the_routers_own_code():
    srv, _out, seen, notes = server()
    assert srv.sr.show("7")["task_id"] == TID
    with pytest.raises(mt.Refused) as e:
        srv.sr.show("99")
    assert e.value.code == "unknown_task" and "99" in e.value.message
    assert seen == [["show", "7", "--json"], ["show", "99", "--json"]]
    assert notes[:2] == ['run ["show", "7", "--json"]', 'run ["show", "99", "--json"]']


def test_a_command_that_answers_nothing_readable_is_unreachable():
    srv, _out, _seen, _notes = server()
    srv.sr.run = lambda argv, **kw: __import__("subprocess").CompletedProcess(argv, 1, "", "Traceback…")
    with pytest.raises(mt.Refused) as e:
        srv.sr.projects()
    assert e.value.code == "unreachable"

    def hangs(argv, **kw):
        raise __import__("subprocess").TimeoutExpired(argv, 1)
    srv.sr.run = hangs
    with pytest.raises(mt.Refused) as e:
        srv.sr.log()
    assert e.value.code == "unreachable" and "did not answer" in e.value.message


def test_a_note_shows_a_commands_words_and_a_typed_text_only_by_its_length():
    assert ms.shown(["route", "--json", "--source", "mcp", "--project", PROJECT, "--", "water the basil"]) == json.dumps(
        ["route", "--json", "--source", "mcp", "--project", PROJECT, "--", "<text, 15 characters>"])
    assert ms.shown(["show", "7", "--json"]) == '["show", "7", "--json"]'


# ---------- the command ----------

def test_sr_mcp_is_refused_with_nothing_started_for_a_project_that_is_not_registered():
    said = []
    assert ms.main(["--project", "no-such"], registered=lambda name: False, note=said.append, lines=[]) == 2
    assert "isn't a registered project" in said[0] and "Nothing was started" in said[0] and len(said) == 1


@pytest.mark.parametrize("argv", [[], ["--project"], ["herb-garden"], ["--project", "herb-garden", "--anyway"],
                                  ["--project", "Herb Garden"], ["--project", "--json"], ["--chat", "notes"]])
def test_sr_mcp_takes_exactly_one_project(argv):
    said = []
    assert ms.main(argv, registered=lambda name: pytest.fail("looked it up"), note=said.append, lines=[]) == 2
    assert said == [ms.USAGE]


def test_sr_mcp_serves_a_registered_project_until_its_input_ends():
    said, out = [], io.StringIO()
    lines = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"]
    assert ms.main(["--project", PROJECT], registered=lambda name: name == PROJECT, note=said.append, lines=lines,
                   out=out) == 0
    assert json.loads(out.getvalue()) == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert said == [f"serving {PROJECT}", "input closed: stopping; started jobs go on"]


def test_the_command_line_hands_mcp_over_before_the_roster_the_host_checks_or_the_log(monkeypatch):
    got = []
    monkeypatch.setattr(ms, "main", lambda argv: got.append(argv) or 0)
    monkeypatch.setattr(cli, "load_roster", lambda **kw: pytest.fail("the roster was read"))
    monkeypatch.setattr(cli, "_main", lambda *a, **kw: pytest.fail("the router's own main ran"))
    assert cli.main(["mcp", "--project", PROJECT]) == 0 and got == [["--project", PROJECT]]


def test_the_parser_lists_mcp_for_help():
    args = cli._parser(None, quiet=True).parse_args(["mcp", "--project", PROJECT])
    assert args.command == "mcp" and args.project == PROJECT


def test_the_server_module_reads_no_log_no_env_and_opens_no_port():
    source = (kit.ROOT / "router" / "mcp_server.py").read_text() + (kit.ROOT / "router" / "mcp_tools.py").read_text()
    for word in ("sqlite3", "dotenv", "socket", "http.server", "urllib", "requests", "router.db", "log.connect",
                 "shell=True", "os.system"):
        assert word not in source, word
    imports = [line.split()[1] for line in source.splitlines() if line.startswith(("import ", "from "))]
    # MCP brief 2: the outbox copy and the ledger (pathlib, os, hashlib, shutil): files the server writes itself
    assert set(imports) <= {"json", "subprocess", "sys", "threading", "time", "re", "secrets", "router", "pathlib", "os",
                            "hashlib", "shutil", "shlex"}  # MCP brief 3: shlex joins a run's test command


def test_project_files_names_only_a_file_the_server_staged():
    staging = "/srv/router/run/mcp/outbox"
    good = ["project", "files", "--json", PROJECT, "--file", f"{staging}/0123456789abcdef/BRIEF-units.md"]
    assert ms.allowed(good, PROJECT, staging) is True
    assert ms.allowed(good, PROJECT) is False  # no staging folder known: never
    for path in (f"{staging}/BRIEF.md", f"{staging}/0123456789abcdef/sub/BRIEF.md", f"{staging}/0123456789abcdef/.env",
                 f"{staging}/0123456789abcdef/../../../etc/passwd", f"{staging}/notrandom/BRIEF.md",
                 "/Users/someone/Desktop/Router Drop/BRIEF.md"):
        assert ms.allowed(good[:5] + [path], PROJECT, staging) is False, path
    assert ms.allowed(good + ["--file", good[5]], PROJECT, staging) is False


def test_a_started_action_leaves_one_ledger_line_of_facts_and_never_its_text():
    """MCP brief 2, row 2: the ledger, beside the log (here the test's run root)."""
    canary = "CANARY-31d9 water the basil and never write me down"
    srv, out, seen, _notes = server(runs=kit.FakeRuns())
    srv.tick, srv.dispatch_wait, srv.action_wait, srv.pause = 0, 0, 0, lambda seconds: None
    call(srv, out, "dispatch", {"team": "route", "text": canary, "calls": 2}, rid=1)
    call(srv, out, "dispatch", {"team": "route", "text": canary, "calls": 9}, rid=2)  # refused: nothing started, no line
    path = srv.sr.ledger.path
    raw = path.read_text()
    assert canary not in raw and "CANARY" not in raw
    lines = [json.loads(x) for x in raw.splitlines()]
    assert [(r["kind"], r["tool"]) for r in lines] == [("call", "dispatch")]
    assert lines[0]["facts"] == {"team": "route", "calls": 2}
    assert path.parent == ms.Path(ms.RUN_ROOT) / "run" / "mcp"
