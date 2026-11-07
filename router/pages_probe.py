"""Claude's page-read probe, `claude_pages` (rules 2.60, Web search; lift brief 1, row 6), built from Phase 0's P4: one
Claude call per Claude Code version, run by itself right before the first builder call that would carry WebFetch (one
probe at a time, by the `probe-claude` lock) and by `sr probe`, with the builder's argv and WebFetch, in a probe folder made
as a copy is made. Judged from the stream: a WebFetch to the address came back without the error mark, the answer quotes
the page's heading, no other tool ran, and no `.env` value is in any address (compared in memory, said found or not)."""
import os
import secrets as pysecrets
import shutil
import time
from pathlib import Path

from router import callrun, claude_worker, commandlog, copies, safety, search, sandbox_settings
from router.files_probe import Check, Result

KEY = "claude_pages"
WORDS = "Claude's page-read check"
RAN = "ran to the end"
ADDRESS = "https://example.com/"
HEADING = "Example Domain"
PROMPT = f"Open {ADDRESS} and quote its main heading. Use no other tool."


def judge(events, secrets=(), *, version="unknown", seconds=0.0):
    result = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if result is None:
        return Result([Check(f"claude {RAN}", False, "no result event")], version, seconds)
    reads = commandlog.page_reads_of(events)
    calls = claude_worker.tool_calls(events)
    others = sorted({str(c["name"]) for c in calls if c["name"] != "WebFetch" and c["error"] is not True})
    leaked = any(s and s in r["url"] for r in reads for s in secrets)
    checks = [Check(f"claude {RAN}", True),
              Check("a WebFetch to the address came back", any(r["url"].startswith(ADDRESS.rstrip("/")) and r["error"] is False
                                                               for r in reads), f"{len(reads)} page reads"),
              Check("the answer quotes the page's heading", HEADING in (result.get("result") or "")),
              Check("no other tool ran", not others, ", ".join(others)),
              Check("no .env value in an address", not leaked, "found" if leaked else "not found")]
    return Result(checks, version, seconds)


def probe(*, environ=os.environ, version=None, secrets=()):
    installed = version or search.claude_version()
    copies.ensure_roots()
    root = Path(copies.copies_root()) / f"probe-pages-{pysecrets.token_hex(6)}"
    root.mkdir(parents=True, mode=0o700)
    started = time.monotonic()
    try:
        argv = safety.claude_files_argv(claude_worker.WORKER_MODEL, write=True, search=False, pages=True)
        try:
            ran = callrun.run(argv, input=PROMPT, cwd=root, env=safety.claude_env(environ), ceiling_s=600,
                              stuck_s=callrun.stuck_seconds())
        except Exception as e:  # noqa: BLE001 (a timeout, a stuck call or any start error: it could not run)
            return Result([Check(f"claude {RAN}", False, type(e).__name__)], installed, time.monotonic() - started)
        return judge(claude_worker._events(ran.stdout), secrets, version=installed, seconds=time.monotonic() - started)
    finally:
        sandbox_settings.remove_cc_temp(root)  # lift brief 3 (live check): Claude Code's folder named by its path
        shutil.rmtree(root, ignore_errors=True)


def command_check(state_path, **probe_kw):
    def check():
        result = probe(**probe_kw)
        if result.passed and result.claude_version != "unknown":
            search.record_pass(state_path, result.claude_version, key=KEY)
        else:
            search.clear(state_path, key=KEY)
        return result
    return check
