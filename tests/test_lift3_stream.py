"""Lift brief 3, row 2 (the owner's decision 2 of 7 Nov): ChatGPT's raw `--json` stream of a call in its copy, done or
failed, kept redacted beside the call's commands file as `tasks/<task_id>/<NN>-stream-chatgpt.ndjson` (mode 600), named
on the call's served record; none for a text call or a call where Codex never ran. Every value is fake."""
import stat
from pathlib import Path

from router import __main__ as cli, chatgpt_worker, filecalls, log
from tests.test_filemode_flow import BUILD, project, route, runner  # noqa: F401 (fixtures)
from tests.test_lift2_c1 import RESEARCH, CopyChatGPT
from tests.test_resume_run import WRITING  # noqa: F401

FAKE = "garden-" + "x7" * 6 + "-value"  # built from pieces, never a real key
STREAM = '{"type":"thread.started"}\n{"type":"item.completed","item":{"type":"agent_message","text":"%s"}}\n'


class StreamChatGPT(CopyChatGPT):
    def __init__(self, reply, edits, stream=None, fail=None):
        super().__init__(reply, edits)
        self.stream, self.fail = stream, fail

    def __call__(self, prompt, **kw):
        if self.fail:
            self.calls.append({"prompt": prompt})
            raise self.fail
        answer = super().__call__(prompt, **kw)
        if self.stream is not None:
            answer.stream = self.stream
        return answer


def _setup(monkeypatch, tmp_path, fake):
    monkeypatch.setattr(cli, "PROBE_STATE", tmp_path / "probe_state.json")
    monkeypatch.setattr(cli, "CODEX_BUILD_READY", lambda: (True, None))
    monkeypatch.setattr(filecalls, "WRITERS", lambda agent: agent == "chatgpt")
    monkeypatch.setattr(chatgpt_worker, "in_copy", fake)


def _checker():
    return __import__("tests.test_filemode_flow", fromlist=["CopyWorker"]).CopyWorker(("PASS", {}))


def test_a_done_copy_call_keeps_its_stream_beside_its_commands_file(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    fake = StreamChatGPT(*BUILD, stream=STREAM % "built it")
    _setup(monkeypatch, tmp_path, fake)
    code, out, row = route(conn, worker=_checker(), jev=RESEARCH)
    assert code == 0, out
    do = log.calls_for(conn, row["task_id"])[0]
    name = f"tasks/{row['task_id']}/01-stream-chatgpt.ndjson"
    assert log.served_of(do)["stream"] == name
    assert log.call_commands_of(do)["file"] == f"tasks/{row['task_id']}/01-commands-chatgpt.txt"
    path = Path(cli.DB_PATH).parent / name
    assert path.read_text() == STREAM % "built it" and stat.S_IMODE(path.stat().st_mode) == 0o600
    conn.close()


def test_a_failed_copy_call_keeps_its_stream_too(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    error = chatgpt_worker.WorkerError("codex exited 1: boom", served={"asked": "gpt-6.1-sol", "model": None})
    error.stream = STREAM % "half way"
    _setup(monkeypatch, tmp_path, StreamChatGPT(*BUILD, fail=error))
    route(conn, worker=_checker(), jev=RESEARCH)
    task_id = log.recent_tasks(conn)[0]["task_id"]
    failed = next(c for c in log.calls_for(conn, task_id) if c["agent"] == "chatgpt")
    assert failed["status"] == "failed"
    assert log.served_of(failed)["stream"] == f"tasks/{task_id}/01-stream-chatgpt.ndjson"
    conn.close()


def test_the_stream_is_redacted(tmp_path):
    conn = log.init_db(cli.DB_PATH)
    log.add_task(conn, "sr-20261107-010101-abcd", "t", "cli", {"status": "ok", "label": "code", "confidence": 0.9, "tokens": 0})
    answer = chatgpt_worker.Answer("ok", served={"asked": "m", "model": None})
    answer.stream = STREAM % f"leaked {FAKE} here"
    cli._keep_codex_stream(conn, "sr-20261107-010101-abcd", answer, [FAKE])
    path = Path(cli.DB_PATH).parent / answer.served["stream"]
    assert FAKE not in path.read_text() and "leaked" in path.read_text()
    conn.close()


def test_nothing_is_kept_without_a_stream():
    """A text call's answer has none (no --json), nor a call where Codex never ran."""
    answer = chatgpt_worker.Answer("ok", served={"asked": "m", "model": None})
    assert cli._keep_codex_stream(None, "sr-20261107-010101-abcd", answer, []) is None
    assert "stream" not in answer.served
    assert cli._keep_codex_stream(None, "x", chatgpt_worker.WorkerError("could not start codex"), []) is None


def test_the_runner_hands_its_stream_to_an_answer_and_to_a_failure(tmp_path):
    class Proc:
        def __init__(self, code):
            self.returncode, self.stdout, self.stderr = code, STREAM % "x", ""

    def ok(argv, **kw):
        out_file = Path(argv[-1])
        out_file.write_text("done")
        return Proc(0)

    from router import models
    choice = models.Choice("chatgpt", "gpt-6.1-sol", None, 600)
    found = chatgpt_worker.run_in_copy("p", lambda f: ["codex", str(f)], cwd=tmp_path, env={}, choice=choice, run=ok,
                                       environ={})
    assert found.stream == STREAM % "x"
    try:
        chatgpt_worker.run_in_copy("p", lambda f: ["codex", str(f)], cwd=tmp_path, env={}, choice=choice,
                                   run=lambda argv, **kw: Proc(1), environ={})
    except chatgpt_worker.WorkerError as e:
        assert e.stream == STREAM % "x"
    else:
        raise AssertionError("no failure")


def test_sr_show_names_the_stream(project, runner, tmp_path, monkeypatch):
    conn = log.init_db(cli.DB_PATH)
    _setup(monkeypatch, tmp_path, StreamChatGPT(*BUILD, stream=STREAM % "built it"))
    route(conn, worker=_checker(), jev=RESEARCH)
    row = log.recent_tasks(conn)[0]
    from tests.test_relay import ROSTER
    lines = []
    cli.cmd_show(conn=conn, words=[str(row["n"])], secrets=[], roster=ROSTER, history=True, out=lines.append)
    assert f"  raw stream: tasks/{row['task_id']}/01-stream-chatgpt.ndjson" in lines
    conn.close()
