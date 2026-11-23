"""MCP brief 1, row 8: `wait`, the waiting read. It returns when the job has an outcome or waits on the owner, else
at its limit, and it waits with no model call, one of three ways: a job this server started, by watching its own run
end; a job that waits on Grok, by running `sr check --json` once a minute, as the page does; any other job, by reading
`sr show <id> --json` every 15 seconds. A progress note goes out each minute when the call carried a token. The clock
here is a fake one: nothing sleeps. The reads are canned, the commands a stand-in."""
import pytest

from router import mcp_server as ms
from tests import mcp_stdio as kit
from tests.mcp_stdio import OTHER_ID, PROJECT, TID, TID2
from tests.test_mcp_reads import docs, refusal_of, text_of
from tests.test_mcp_server import call, server

SHOW8, CHECK = ["show", "8", "--json"], ["check", "--json"]
LOG = ["log", "--json", "--limit", "20", "--project", PROJECT]


class World:
    """A server on a fake clock. `at(seconds, do)` runs `do` once the clock reaches that time; a pause never sleeps."""

    def __init__(self, found, runs=None):
        self.found, self.now, self.events, self.pauses = found, 0.0, [], []
        self.runs = runs or kit.FakeRuns()
        self.srv, self.out, self.seen, self.notes = server(found, runs=self.runs)
        self.srv.clock = lambda: self.now
        self.srv.pause = self.pause
        self.srv.dispatch_wait = 0

    def pause(self, seconds):
        self.pauses.append(seconds)
        self.now += seconds
        for when, do in list(self.events):
            if self.now >= when:
                self.events.remove((when, do))
                do()

    def at(self, seconds, do):
        self.events.append((seconds, do))

    def becomes(self, job):
        """What `show` gives for the job from now on."""
        def change():
            self.found["shows"][str(job["n"])] = self.found["shows"][job["task_id"]] = job
        return change

    def wait(self, given, token=None, rid=50):
        return call(self.srv, self.out, "wait", given, rid=rid, token=token)

    def notes_sent(self):
        return [m["params"] for m in self.out.messages() if m.get("method") == "notifications/progress"]


LANDS = kit.show(task_id=TID2, n=8)  # job 8 once it has ended: its change waits to land, check passed


# ---------- a job this server started: it watches its own run end ----------

def own_world():
    found = docs(kit.running(pid=4242))
    found["log"]["tasks"] = [{k: v for k, v in kit.running(pid=4242).items() if k not in ("calls", "result")}]
    world = World(found, kit.FakeRuns(running=True))
    sent = text_of(call(world.srv, world.out, "dispatch", {"team": "route", "text": "Water the basil.", "calls": 2}))
    assert "Call wait(job=8) once" in sent
    del world.seen[:]
    return world


def test_a_job_this_server_started_is_waited_for_by_watching_its_own_run_and_never_by_show():
    world = own_world()
    reads_while_alive = []

    def run_ends():
        reads_while_alive.extend(world.seen)
        world.becomes(LANDS)()
        world.runs.finish("run-1", 0, kit.envelope(0, task_id=TID2, n=8, status="done", waiting_on="land"))
    world.at(95, run_ends)
    text = text_of(world.wait({"job": 8}))
    assert reads_while_alive == []  # no show, no log, no check while its own run was alive
    assert world.seen == [["show", TID2, "--json"]]  # one look, once the run had ended
    assert 95 <= world.now < 97
    assert text.splitlines()[0] == "Job #8 is waiting to land, after about 2 minutes of waiting."
    assert 'To land it: land(job=8, verdict="passed", files=2, plus=46, minus=2)' in text


def test_it_is_found_by_its_id_as_well_as_by_its_number():
    world = own_world()
    world.at(10, lambda: (world.becomes(LANDS)(), world.runs.finish("run-1", 0, kit.envelope(0, task_id=TID2, n=8))))
    assert "Job #8 is waiting to land" in text_of(world.wait({"job": TID2}))
    assert world.seen == [["show", TID2, "--json"]]


def test_a_run_that_ended_before_the_wait_is_just_read():
    world = own_world()
    world.becomes(LANDS)()
    world.runs.finish("run-1", 0, kit.envelope(0, task_id=TID2, n=8))
    assert "Job #8 is waiting to land" in text_of(world.wait({"job": 8}))
    assert world.pauses == [] and world.seen == [["show", TID2, "--json"]]


def test_a_run_that_ended_with_the_job_still_open_goes_on_waiting_the_other_way():
    world = own_world()
    still = kit.running(pid=None)  # its command returned; the job is still in progress
    world.at(5, lambda: (world.becomes(still)(), world.runs.finish("run-1", 0, kit.envelope(0, task_id=TID2, n=8))))
    world.at(40, world.becomes(LANDS))
    assert "Job #8 is waiting to land" in text_of(world.wait({"job": 8}))
    assert world.seen.count(["show", TID2, "--json"]) >= 3 and CHECK not in world.seen


# ---------- a job that waits on Grok: `sr check` once a minute ----------

def test_a_job_that_waits_on_grok_gets_sr_check_once_a_minute_as_the_page_does():
    grok = kit.running(waiting_on="grok")
    world = World(docs(grok))
    world.at(130, world.becomes(LANDS))
    text = text_of(world.wait({"job": 8}))
    assert "Job #8 is waiting to land" in text
    assert world.seen.count(CHECK) == 3  # at once, then at 60 and 120 seconds
    checks_at = [i for i, a in enumerate(world.seen) if a == CHECK]
    assert all(world.seen[i + 1] == SHOW8 for i in checks_at)  # each check is followed by a fresh look
    assert 120 <= world.now <= 181


def test_a_job_that_stops_waiting_on_grok_gets_no_more_checks():
    world = World(docs(kit.running(waiting_on="grok")))
    world.at(30, world.becomes(kit.running(waiting_on=None)))  # Grok answered; Claude is building now
    world.at(200, world.becomes(LANDS))
    text_of(world.wait({"job": 8}))
    assert world.seen.count(CHECK) == 1


# ---------- any other job: `sr show` every 15 seconds ----------

def test_any_other_job_is_read_every_15_seconds_and_nothing_else_runs():
    world = World(docs(kit.running()))
    world.at(50, world.becomes(LANDS))
    text = text_of(world.wait({"job": 8}))
    assert "Job #8 is waiting to land, after about 1 minute of waiting." in text
    assert world.seen == [SHOW8] * 5  # at 0, 15, 30, 45 and 60 seconds
    assert world.pauses == [15, 15, 15, 15] and CHECK not in world.seen and LOG not in world.seen


@pytest.mark.parametrize("job,head", [
    (kit.show(), "Job #7 is waiting to land."),
    (kit.failed(), "Job #8 failed its check."),
    (kit.floor(), "Job #8 needs a skill."),
    (kit.running(status="returned", waiting_on="pick"), "Job #8 is waiting on the owner (pick), on the page."),
    (kit.running(status="cancelled", outcome="cancelled"), "Job #8 is cancelled."),
])
def test_a_job_that_already_ended_or_waits_on_the_owner_returns_at_once(job, head):
    world = World(docs(job))
    text = text_of(world.wait({"job": job["n"]}))
    assert text.splitlines()[0] == head and world.pauses == [] and len(world.seen) == 1
    assert f"Job #{job['n']} ({job['task_id']})" in text  # then everything `job` gives


# ---------- the limit ----------

def test_at_the_limit_it_says_still_running():
    world = World(docs(kit.running()))
    text = text_of(world.wait({"job": 8, "minutes": 2}))
    assert text == ("Still running after 2 minutes: job #8 (running). Call wait(job=8) again to go on waiting; "
                    "check() lets the router notice a call that ended.")
    assert world.now == 120 and world.seen == [SHOW8] * 9


def test_the_default_limit_is_30_minutes_and_the_most_is_60():
    world = World(docs(kit.running()))
    assert "Still running after 30 minutes" in text_of(world.wait({"job": 8}))
    assert world.now == 30 * 60
    world = World(docs(kit.running()))
    assert "Still running after 60 minutes" in text_of(world.wait({"job": 8, "minutes": 60}))
    for minutes in (0, 61, -5, 1.5, "30"):
        assert "Refused (bad_input)" in refusal_of(World(docs(kit.running())).wait({"job": 8, "minutes": minutes}))


# ---------- progress notes, and a cancel note ----------

def test_a_progress_note_goes_out_each_minute_when_the_call_carried_a_token():
    world = World(docs(kit.running()))
    text_of(world.wait({"job": 8, "minutes": 3}, token="tok-1"))
    sent = world.notes_sent()
    assert [p["progress"] for p in sent] == [1, 2] and all(p["progressToken"] == "tok-1" for p in sent)
    assert sent[0]["message"] == "job #8: running, 1 of 3 minutes" and sent[0]["total"] == 3
    world = World(docs(kit.running()))
    text_of(world.wait({"job": 8, "minutes": 3}))
    assert world.notes_sent() == []  # no token, no notes


def test_the_notes_keep_a_30_minute_wait_inside_claude_codes_idle_limit():
    world = World(docs(kit.running()))
    text_of(world.wait({"job": 8, "minutes": 30}, token="t"))
    assert len(world.notes_sent()) == 29


def test_a_cancel_note_ends_the_wait_at_its_next_look_and_the_job_goes_on():
    world = World(docs(kit.running()))
    calls = []

    def cancel():
        world.srv.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 50}})
        calls.append(world.now)
    world.srv.thread = type("Later", (), {"__init__": lambda self, target, args, daemon: setattr(self, "go", (target, args)),
                                         "start": lambda self: world.at(30, cancel) or self.go[0](*self.go[1])})
    world.srv.handle({"jsonrpc": "2.0", "id": 50, "method": "tools/call",
                      "params": {"name": "wait", "arguments": {"job": 8}}})
    assert calls == [30] and world.now == 30
    assert [m for m in world.out.messages() if m.get("id") == 50] == []  # a cancelled call gets no answer
    assert not world.runs.started and CHECK not in world.seen  # nothing was run to stop the job


# ---------- the guards ----------

def test_a_job_from_another_project_is_refused_before_any_waiting():
    world = World(docs(kit.elsewhere()))
    said = refusal_of(world.wait({"job": 3}))
    assert "Refused (other_project)" in said and world.pauses == []
    assert "Refused (other_project)" in refusal_of(World(docs(kit.elsewhere())).wait({"job": OTHER_ID}))


def test_wait_starts_no_command_and_is_not_marked():
    world = World(docs(kit.running()))
    world.wait({"job": 8, "minutes": 1})
    assert world.runs.started == [] and all(ms.allowed(a, PROJECT) for a in world.seen)
    assert "wait" in ms.HANDLERS and sorted(ms.HANDLERS) == sorted(ms.tools.NAMES)
