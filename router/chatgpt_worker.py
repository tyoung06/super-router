"""Run a prompt through `codex exec` on the owner's ChatGPT plan, in workspace/. Text answers only:
every Codex capability beyond text and web search (the shell tool first of all) is switched off,
and the read-only sandbox stays on. The code-mode host stays on because web search runs through
it; `sr probe` re-checks that its JavaScript reaches no file or command. Never an API key: the environment it gets has four names, and
the router refuses to run at all while OPENAI_API_KEY or CODEX_API_KEY is set."""
import dataclasses
import os
import subprocess
import tempfile
from pathlib import Path

from router import callrun, media, models, plan_limit, safety

WORKER_TIMEOUT = 600
LOGIN_TIMEOUT = 60
WORKSPACE = safety.WORKSPACE
WEB_SEARCH = ("live", "disabled")
LOGIN_OK = "Logged in using ChatGPT"  # what `codex login status` printed on the owner's Mac, 2026-10-13


class WorkerError(safety.SafeError):
    """The worker refused, failed, or timed out. `code` is `plan_limit` when the call stopped on a
    plan limit (rules v2.15, Resume), else None. `served` (brief 33.3): the served record when the call ran."""

    def __init__(self, message, code=None, served=None):
        super().__init__(message)
        self.code = code
        self.served = served


class Answer(str):
    """A ChatGPT answer with its served record (brief 33.3): the model Codex's header printed, as reported."""

    def __new__(cls, text, served=None):
        answer = super().__new__(cls, text)
        answer.served = served
        return answer


def login_status(run=subprocess.run, environ=os.environ):
    """True only when `codex login status` reports a ChatGPT login. Anything else, including a
    failure to run it, is False, so a call can never fall back to an API key."""
    try:
        proc = run(
            ["codex", "login", "status"],
            capture_output=True,
            text=True,
            timeout=LOGIN_TIMEOUT,
            env=safety.claude_env(environ),
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    text = f"{proc.stdout}\n{proc.stderr}".lower()
    return proc.returncode == 0 and LOGIN_OK.lower() in text


def run(prompt, *, model, web_search, run=subprocess.run, environ=os.environ, files=(), tag=None, choice=None):
    """One `codex exec` call. The prompt goes on stdin; the answer comes back through
    --output-last-message in a private temp folder that is removed afterwards. With `files`
    ((source, relative name) pairs) the copies go to workspace/task-<tag>/, the call runs there,
    and each image is attached with --image; the folder is removed afterwards. `choice` (brief 33.3) is the call's
    model, effort and time limit (router/models.py); without one the call runs on `model` (the pin) as before."""
    problems = safety.billing_problems(environ)
    if problems:
        raise WorkerError("refused: " + " ".join(problems))
    if web_search not in WEB_SEARCH:
        raise ValueError(f"web_search must be one of {', '.join(WEB_SEARCH)}, not {web_search!r}.")
    if choice is not None and choice.model:
        model = choice.model
    if not isinstance(model, str) or not model.strip():
        raise ValueError("the ChatGPT model must be a pinned name (config/agents.json).")
    choice = choice or models.Choice("chatgpt", model, timeout=WORKER_TIMEOUT, file=models.AGENTS_NAME)
    if not choice.model:  # an unpinned roster (a test's): the record names the model the call ran on
        choice = dataclasses.replace(choice, model=model)
    effort, timeout = choice.effort, choice.timeout or WORKER_TIMEOUT
    WORKSPACE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sr-codex-") as temp:
        out_file = Path(temp) / "last-message.txt"
        if files:
            with media.workspace_copy(tag or "call", files, WORKSPACE) as folder:
                images = [folder / rel for _, rel in files if media.viewable("chatgpt", rel)]
                proc = _call(run, prompt, environ, safety.codex_argv(model, web_search, out_file, images=images, cd=folder,
                                                                     effort=effort), folder, timeout)
        else:
            proc = _call(run, prompt, environ, safety.codex_argv(model, web_search, out_file, effort=effort), WORKSPACE,
                         timeout)
        served = models.codex_served(proc.stdout, proc.stderr, choice)
        limit = plan_limit.codex(proc.returncode, proc.stdout, proc.stderr, prompt)
        if limit:
            raise WorkerError(f"plan limit on chatgpt: {limit[:300]}", code=plan_limit.CODE, served=served)
        if proc.returncode != 0:
            raise WorkerError(f"codex exited {proc.returncode}: {failure_text(proc.stderr, prompt)}", served=served)
        answer = out_file.read_text().strip() if out_file.exists() else ""
    if not answer:
        raise WorkerError("codex returned an empty answer", served=served)
    return Answer(answer, served=served)


def failure_text(stderr, prompt=""):
    """Cleanup 1 (2.1, real case #159): what a failed call says. Codex's stderr holds the prompt, then its `ERROR:` lines, so
    the tail alone is often the router's own words. With such lines (the prompt's own taken out first) the text is those
    lines, each once, in order; otherwise the tail, as ever."""
    text = (stderr or "").replace(prompt, "") if prompt else (stderr or "")
    lines = [line.strip() for line in text.splitlines() if line.startswith("ERROR:")]
    return "; ".join(dict.fromkeys(lines))[:300] if lines else (stderr or "").strip()[-300:]


def _call(run, prompt, environ, argv, cwd, timeout=None):
    timeout = timeout or WORKER_TIMEOUT
    try:
        return run(argv, input=prompt, capture_output=True, text=True, timeout=timeout,
                   env=safety.claude_env(environ), cwd=cwd)
    except subprocess.TimeoutExpired:
        raise WorkerError(f"codex timed out after {timeout} s") from None
    except OSError as e:
        raise WorkerError(f"could not start codex ({type(e).__name__})") from None


def run_in_copy(prompt, argv_for, *, cwd, env, choice, run=None, environ=os.environ, stuck_s=None, sweep_folders=()):
    """Lift brief 2, row 3: one ChatGPT builder or judge call in its copy, through the call runner (its own process
    group, the stuck watcher, the ceiling `call_ceiling_minutes`, the stop and the sweep of `sweep_folders` at the end).
    `argv_for(out_file)` makes the argv (`safety.codex_build_argv` or `codex_judge_argv`, with `--json`); the prompt goes
    on stdin; the answer comes from `--output-last-message`. The served record keeps what was asked and the ceiling as the
    call's time limit (`config/models.json`'s ChatGPT limit is left unread here); under `--json` Codex names no model
    that answered (Phase 0's P27), so `model` stays None. The answer carries `ran` (the runner's `Ran`: its events, for
    the commands file, and its swept pids). ChatGPT's text calls stay on `run` above (P27's fallback)."""
    problems = safety.billing_problems(environ)
    if problems:
        raise WorkerError("refused: " + " ".join(problems))
    ceiling = callrun.ceiling_seconds()
    choice = dataclasses.replace(choice, timeout=ceiling)
    runner = run or callrun.runner(stuck_s=stuck_s, sweep_folders=sweep_folders)
    with tempfile.TemporaryDirectory(prefix="sr-codex-") as temp:
        out_file = Path(temp) / "last-message.txt"
        try:
            proc = runner(argv_for(out_file), input=prompt, capture_output=True, text=True, timeout=ceiling, env=env,
                          cwd=cwd)
        except subprocess.TimeoutExpired:
            raise WorkerError(f"codex timed out after {ceiling} s") from None
        except callrun.Stuck as e:  # never taken over; Resume once, by ChatGPT (2.60, Limits)
            raise WorkerError(callrun.stuck_words(e.seconds), code=callrun.STUCK) from None
        except OSError as e:
            raise WorkerError(f"could not start codex ({type(e).__name__})") from None
        served = models.codex_served("", proc.stderr, choice)  # the JSON stream holds no header line
        stream = proc.stdout or ""  # lift brief 3, row 2: the raw --json stream, kept by the router done or failed

        def failed(message, code=None):
            error = WorkerError(message, code=code, served=served)
            error.stream = stream
            return error
        limit = plan_limit.codex_events(proc.stdout, prompt) or plan_limit.codex(proc.returncode, "", proc.stderr,
                                                                                    prompt)
        if limit:
            raise failed(f"plan limit on chatgpt: {limit[:300]}", code=plan_limit.CODE)
        if proc.returncode != 0:
            raise failed(f"codex exited {proc.returncode}: {failure_text(proc.stderr, prompt)}")
        answer = out_file.read_text().strip() if out_file.exists() else ""
    if not answer:
        raise failed("codex returned an empty answer")
    found = Answer(answer, served=served)
    found.ran = proc
    found.stream = stream
    return found


def in_copy(prompt, *, copy, model, choice, web_search="disabled", run=None, environ=os.environ):
    """Lift brief 2, rows 4 and 7: a ChatGPT call in its copy (`copy` is filecalls.CopySpec). A builder (`copy.write`)
    runs under `sr_build` with the scratch environment (a scratch temp folder, the caches, the pip and pytest variables);
    a judge under `sr_judge` with no environment carried. Both on the call runner, the copy and the scratch folder swept
    at the end; the answer carries the call's commands from the stream (`commands`) and any process that outlived the
    sweep (`survivors`)."""
    from router import commandlog, sandbox_settings  # kept local: sandbox_settings reads settings
    role = "builder" if copy.write else "judge"
    search = "live" if copy.search else "disabled"
    scratch = sandbox_settings.make_scratch()
    try:
        env = sandbox_settings.codex_env(scratch, safety.claude_env(environ)) if role == "builder" else safety.claude_env(environ)
        features = safety.codex_features_on(environ=environ)
        effort = getattr(choice, "effort", None)

        def argv_for(out_file):
            return safety.codex_copy_argv(choice.model or model, out_file, copy.folder, role=role, web_search=search,
                                          domains=copy.domains, env=env, features_on=features, effort=effort)
        answer = run_in_copy(prompt, argv_for, cwd=copy.folder, env=env, choice=choice, run=run, environ=environ,
                             sweep_folders=[copy.folder, scratch])
        answer.commands = commandlog.codex_commands_of(commandlog.events_of(answer.ran.stdout))
        answer.survivors = list(getattr(answer.ran, "survivors", None) or [])
        return answer
    finally:
        sandbox_settings.remove_scratch(scratch)
