"""A small stdio client for the MCP server's tests (MCP brief 1, row 3), the test-only entry it starts, and the canned
reads both use. No router, no model, no log: the server's reads answer from a dict the test gives, and the commands it
starts are tests/fake_sr.py (real processes). Nothing in the router's own code swaps a command: the entry here builds
the server with the fake `sr` as its prefix, the way any caller may.

    python tests/mcp_stdio.py <project> <canned.json> <root>      the test-only entry: serves on stdin and stdout
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAKE_SR = Path(__file__).resolve().parent / "fake_sr.py"
PREFIX = [sys.executable, str(FAKE_SR)]
POPEN = subprocess.Popen  # the real one, taken at import, before the suite's guard swaps it in each test
TID, TID2, PLAN_ID, OTHER_ID = ("sr-20261115-120000-ab12", "sr-20261115-120500-cd34", "sr-20261115-110000-9f9f",
                                "sr-20261114-090000-0e0e")
PROJECT = "herb-garden"


def envelope(code=0, **fields):
    doc = {"task_id": None, "n": None, "status": None, "waiting_on": None, "outcome": None, "reason_code": None,
           "exit": code, "message": ""}
    doc.update(fields)
    return doc


def status(**over):
    """`sr status --json`, cut to what the server reads: the agents, the teams with their calls, the project."""
    every = ["claude", "chatgpt", "cursor"]
    doc = {
        "api_version": 1,
        "agents": [{"name": "claude", "available": True, "why": None}, {"name": "chatgpt", "available": True, "why": None},
                   {"name": "grok", "available": False, "why": "Grok Bot isn't set up"},
                   {"name": "cursor", "available": True, "why": None}],
        "jev": {"configured": True, "available": True, "why": None},
        "presets": [{"name": n, "slots": [{"name": "build", "default": "claude", "allowed": every}], "ready": True,
                     "project": True} for n in ("research-build", "collab", "versus", "redteam", "vote")],
        "skills": [{"key": k} for k in ("code", "writing", "quick_answer")],
        "split": {"teams": [{"name": "route", "calls": 2, "max_calls": 4, "ready": True, "why": None, "project": True},
                            {"name": "research-build", "calls": 3, "max_calls": 5, "ready": True, "why": None,
                             "project": True},
                            {"name": "collab", "calls": 4, "max_calls": 4, "ready": True, "why": None, "project": True},
                            {"name": "versus", "calls": 4, "max_calls": 4, "ready": True, "why": None, "project": False},
                            {"name": "redteam", "calls": 5, "max_calls": 7, "ready": True, "why": None, "project": True},
                            {"name": "vote", "calls": 3, "max_calls": 3, "ready": False, "why": "Grok Bot isn't set up",
                             "project": True}]},
        "projects": [{"name": PROJECT, "path": "~/Projects/herb-garden", "open_task": None, "files_mode": "on",
                      "why": None, "plan": None},
                     {"name": "seed-shop", "path": "~/Projects/seed-shop", "open_task": None, "files_mode": "off",
                      "why": "no git yet: Turn on undo", "plan": None}],
        "drop_folder": "/nowhere", "running": [],
    }
    doc.update(over)
    return doc


def show(**over):
    """A job as `sr show --json` gives it, cut to what the tools read: a routed job waiting to land, check passed."""
    doc = {"api_version": 1, "task_id": TID, "n": 7, "project": PROJECT, "mode": "route", "preset": None,
           "status": "done", "waiting_on": "land", "outcome": None, "check_state": "passed", "check_note": None,
           "agent": "claude", "checker": "chatgpt", "skill": "code", "source": "mcp",
           "text": "Add a watering reminder to the herb bed.", "result": "Added `remind` to garden/water.py.",
           "open_musts": [], "piece_of": None, "plan_step": None, "parent": None, "pid": None,
           "jev": {"status": "ok", "label": "code", "confidence": 0.97},
           "project_files": {"mode": "on", "state": "waiting", "copy": True, "diff": f"tasks/{TID}/changes.diff",
                             "changed": [{"path": "garden/water.py", "plus": 14, "minus": 2, "status": "changed"},
                                         {"path": "tests/test_water.py", "plus": 32, "minus": 0, "status": "new"}]},
           "calls": [{"kind": "do", "agent": "claude", "status": "done", "reason_code": None, "verdict": None,
                      "tests": {"command": ["python3", "-m", "unittest", "-q"], "exit": 0, "outcome": "passed",
                                "summary": "Ran 9 tests in 0.004s OK", "output": f"tasks/{TID}/tests-1.txt"}},
                     {"kind": "check", "agent": "chatgpt", "status": "done", "reason_code": None, "verdict": "PASS",
                      "tests": None}]}
    doc.update(over)
    return doc


MUSTS = [{"n": 1, "text": "No test covers a dry day."},
         {"n": 2, "text": "`remind` reads the clock; SPEC.md says it takes today's date."}]


def failed(**over):
    """A job whose check failed twice: its change kept, nothing waiting to land."""
    doc = show(task_id=TID2, n=8, waiting_on=None, outcome="failed_check", check_state="failed",
               check_note="not passed after one fix round", open_musts=MUSTS,
               project_files={"mode": "on", "state": "none", "copy": True, "diff": f"tasks/{TID2}/changes.diff",
                              "changed": [{"path": "garden/water.py", "plus": 9, "minus": 1, "status": "changed"}]})
    doc["calls"] = doc["calls"] + [{"kind": "fix", "agent": "claude", "status": "done", "reason_code": None,
                                    "verdict": None, "tests": dict(doc["calls"][0]["tests"], outcome="failed", exit=1,
                                                                   summary="FAILED (failures=1)")},
                                   {"kind": "recheck", "agent": "chatgpt", "status": "done", "reason_code": None,
                                    "verdict": "FIX", "tests": None}]
    doc.update(over)
    return doc


def running(**over):
    doc = show(task_id=TID2, n=8, status="sent", waiting_on=None, outcome=None, check_state=None, result=None,
               checker=None, pid=4242, project_files={"mode": "on", "state": "none", "copy": True, "changed": []},
               calls=[])
    doc.update(over)
    return doc


def floor(**over):
    """A job Jev left under the floor: it came back asking the owner for a skill."""
    doc = show(task_id=TID2, n=8, status="returned", waiting_on="needs_label", outcome=None, check_state=None,
               result=None, agent=None, checker=None, skill=None, project_files=None, calls=[],
               jev={"status": "error", "label": None, "confidence": None})
    doc.update(over)
    return doc


def elsewhere(**over):
    """A job of another project."""
    doc = show(task_id=OTHER_ID, n=3, project="seed-shop", text="Price the tulip bulbs.", result="Bulbs: 40 a dozen.")
    doc.update(over)
    return doc


def row(**over):
    """A job as a `sr log --json` row gives it."""
    doc = {k: v for k, v in show().items() if k not in ("calls", "result", "api_version")}
    doc.update(over)
    return doc


def canned(**over):
    """Every read's answer: the status, the project list, the log's page, each job by number and by id, the check."""
    doc = {"status": status(), "projects": {"api_version": 1, "projects": [
               {"name": PROJECT, "plan": None, "open_task": None, "files_mode": "on",
                "what_now": {"rung": "idle", "words": "Send a task to start.", "control": None}}]},
           "log": {"api_version": 1, "tasks": [row()], "what_now": {"rung": "land", "words": "#7 waits to land"},
                   "next_before": None},
           "shows": {"7": show(), TID: show()},
           "check": envelope(0, message="nothing waiting on Grok"),
           "reads": {f"project spec --json {PROJECT}": {"api_version": 1, "spec": {
               "name": PROJECT, "exists": False, "text": "", "hash": "e3b0c44298fc1c14", "chars": 0, "max": 6000}}}}
    doc.update(over)
    return doc


def canned_run(docs, seen=None, prefix=PREFIX):
    """A `run` for the server's reads: answers from `docs` as the real commands would (stdout on exit 0, the envelope on
    stderr for a refusal), and appends each argv it got to `seen` (a list, or a file's path)."""
    def keep(args):
        if isinstance(seen, list):
            seen.append(list(args))
        elif seen:
            with open(seen, "a", encoding="utf-8") as f:
                f.write(json.dumps(list(args)) + "\n")

    def run(argv, **kwargs):
        args = list(argv[len(prefix):])
        keep(args)
        out, err, code = "", "", 0
        if args == ["status", "--json"]:
            out = json.dumps(docs["status"])
        elif args == ["project", "list", "--json"]:
            out = json.dumps(docs["projects"])
        elif args[:2] == ["log", "--json"]:
            out = json.dumps(docs["log"])
        elif args[:1] == ["show"] and args[-1] == "--json":
            found = docs["shows"].get(args[1])
            if found is None:
                code, err = 2, json.dumps(envelope(2, reason_code="unknown_task", message=f"no task {args[1]}"))
            else:
                out = json.dumps(found)
        elif " ".join(args) in docs.get("reads", {}):  # MCP brief 2: any other read, by its words (a list: one each)
            found = docs["reads"][" ".join(args)]
            found = found.pop(0) if isinstance(found, list) and len(found) > 1 else (found[0] if isinstance(found, list)
                                                                                     else found)
            code = found.get("exit", 0) if isinstance(found, dict) and "reason_code" in found else 0
            if code in (0, 3, 4, 5):
                out = json.dumps(found)
            else:
                err = json.dumps(found)
        elif args == ["check", "--json"]:
            code = docs["check"].get("exit", 0)
            if code in (0, 3, 4, 5):  # the envelope's own stream, as the real command prints it (rules v2.30)
                out = json.dumps(docs["check"])
            else:
                err = json.dumps(docs["check"])
        else:
            code, err = 2, json.dumps(envelope(2, reason_code="usage", message="the canned reads don't know this"))
        return subprocess.CompletedProcess(argv, code, out, err)
    return run


class FakeRuns:
    """Stands in for page_runs.Runs where a test starts no process: keeps what was started and answers as told.
    `answer(args)` gives (exit, envelope) for a run that ends at once; `running=True` leaves each run going, with pid
    4242, until `finish`. `bind` matches a running run to its row by pid, as the real one does."""

    def __init__(self, answer=None, running=False, pid=4242):
        self.started, self._runs, self.running, self.pid = [], {}, running, pid
        self.answer = answer or (lambda args: (0, envelope(0, task_id=TID2, n=8, status="done")))

    def start(self, args, display, kind="action", request=None, stdin=None):
        run = {"id": f"run-{len(self.started) + 1}", "kind": kind, "display": display, "pid": self.pid, "running": True,
               "exit": None, "envelope": None, "message": None, "stderr": "", "task_id": None, "request": request}
        self.started.append(list(args))
        self._runs[run["id"]] = run
        if not self.running:
            self.finish(run["id"], *self.answer(list(args)))
        return dict(self._runs[run["id"]])

    def finish(self, run_id, code, doc):
        self._runs[run_id].update(running=False, exit=code, envelope=doc, message=(doc or {}).get("message"),
                                  task_id=self._runs[run_id]["task_id"] or (doc or {}).get("task_id"))

    def get(self, run_id):
        return dict(self._runs[run_id]) if run_id in self._runs else None

    def bind(self, rows):
        pids = {r.get("pid"): r.get("task_id") for r in rows or [] if isinstance(r, dict) and r.get("pid")}
        for run in self._runs.values():
            if run["running"] and not run["task_id"] and run["pid"] in pids:
                run["task_id"] = pids[run["pid"]]


class Client:
    """Starts the test-only entry as a real process and talks to it over its stdin and stdout, one JSON line each way."""

    def __init__(self, tmp_path, docs=None, project=PROJECT, env=None):
        self.argv_file = tmp_path / "argv.ndjson"
        canned_file = tmp_path / "canned.json"
        canned_file.write_text(json.dumps(docs if docs is not None else canned()))
        self.proc = POPEN([sys.executable, str(Path(__file__).resolve()), project, str(canned_file), str(tmp_path)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT), "FAKE_SR_OUT": str(self.argv_file),
                                              **(env or {})})
        self.lines, self.raw, self._id = queue.Queue(), [], 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.raw.append(line)
            self.lines.put(line)

    def send(self, message):
        self.proc.stdin.write((message if isinstance(message, str) else json.dumps(message)) + "\n")
        self.proc.stdin.flush()

    def read(self, seconds=10):
        return json.loads(self.lines.get(timeout=seconds))

    def ask(self, method, params=None):
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        return self._id

    def answer(self, rid, seconds=10):
        """The answer to request `rid`, with every note that came before it: (answer, notes)."""
        notes, end = [], time.monotonic() + seconds
        while True:
            message = self.read(max(0.1, end - time.monotonic()))
            if message.get("id") == rid and "method" not in message:
                return message, notes
            notes.append(message)

    def request(self, method, params=None, seconds=10):
        return self.answer(self.ask(method, params), seconds)[0]

    def call(self, name, arguments=None, seconds=10, token=None):
        params = {"name": name, "arguments": arguments or {}}
        if token is not None:
            params["_meta"] = {"progressToken": token}
        return self.request("tools/call", params, seconds)

    def hello(self, revision="2025-11-25"):
        found = self.request("initialize", {"protocolVersion": revision, "capabilities": {},
                                            "clientInfo": {"name": "test", "version": "0"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return found

    def argvs(self):
        if not self.argv_file.is_file():
            return []
        return [json.loads(line) for line in self.argv_file.read_text().splitlines() if line.strip()]

    def close(self, seconds=10):
        """Closes the server's stdin, as a session's end does; its exit code."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        return self.proc.wait(timeout=seconds)

    def stderr(self):
        return self.proc.stderr.read()


def entry(argv):
    """The test-only entry: the real server, its reads canned, its commands the fake `sr`."""
    from router import mcp_server, page_runs
    project, docs, root = argv[0], json.loads(Path(argv[1]).read_text()), Path(argv[2])
    sr = mcp_server.Sr(project, prefix=PREFIX, root=root,
                       run=canned_run(docs, seen=os.environ.get("FAKE_SR_OUT")),
                       runs=page_runs.Runs(root=root, prefix=PREFIX), note=mcp_server.stderr_note)
    return mcp_server.Server(project, sr, note=mcp_server.stderr_note).serve(sys.stdin)


if __name__ == "__main__":
    sys.exit(entry(sys.argv[1:]))
