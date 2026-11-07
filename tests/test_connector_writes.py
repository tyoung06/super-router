"""The connector brief, row 9: the `## Drafts` form and the writes. A task with a write or auto tool gets the form line on
every prompt whose result can be delivered; after a passed or fixed check only, code reads the form (`read_drafts`),
refuses a block alone (an account not in the read round's list, a time that isn't in the future, an empty text; more
than 10 refuses the whole form) and builds `schedulePostTool` itself with the entry's pins (never the model's): the
text as HTML paragraphs, `type`, `shortLink`, `isPremium`, `settings` and `attachments` pinned. An auto write runs at
once; a click write waits (`waiting_on: connector_write`) for `sr connectors write <n> --run <k> | --skip <k>`. A
failed write never fails the task. The fake server's request log shows exactly the built calls. Every value is fake."""
import json
from datetime import datetime, timezone

import pytest

from router import __main__ as cli
from router import checking, connectors, connread, jsonview, log, receipt
from tests.fake_mcp import ACCOUNTS, loopback, made_post, post_tool, serve, tool  # noqa: F401 (fixtures)
from tests.test_connector_plan import CONFIG, ROSTER, TASK, WRITING, Chat, Clock, Scripted, Webhook
from tests.helpers import fake_label

PINS = ['type="draft"', "shortLink=false", "attachments=[]", "settings=[]", "isPremium=false"]
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
READ = "## Calls\n- postiz integrationList {}"


def _form(*drafts):
    blocks = [f"### Draft {k}\naccount: {a}\ntime: {t}\ntext: {x}" for k, (a, t, x) in enumerate(drafts, 1)]
    return "Three captions.\n\n## Drafts\n" + "\n\n".join(blocks)


GOOD = _form(("Garden Shop", "2026-11-07 15:00 UTC", "Tomatoes <b>now</b>\n\nSecond line"),
             ("seed notes", "2026-11-07 18:00 UTC", "Seeds."))


@pytest.fixture
def postiz(tmp_path, serve, monkeypatch):
    fake = serve(tools=[tool("integrationList", "List the accounts.", read_only=True), post_tool()],
                 answers={"integrationList": lambda a: ACCOUNTS, "schedulePostTool": made_post})
    env = tmp_path / "router.env"
    env.write_text("")
    monkeypatch.setattr(cli, "ENV_PATH", env)
    run = cli.DB_PATH.parent / "run"
    connectors.add("postiz", fake.url, None, "", env_path=env, run_folder=run)
    connectors.set_tools("postiz", ["integrationList=read"], [], env_path=env, run_folder=run)
    connectors.set_auto("postiz", "schedulePostTool", PINS, run_folder=run)
    monkeypatch.setattr(connread, "_now", lambda now=None: now or NOW)
    conn = log.init_db(cli.DB_PATH)
    yield fake, conn
    conn.close()


def _route(conn, worker, chatgpt=None):
    lines, clock, hook = [], Clock(), Webhook()
    code = cli.cmd_route(TASK, conn=conn, config=CONFIG, roster=ROSTER, environ={}, settings_paths=[],
                         label=fake_label(WRITING), post=hook.post, worker=worker, chatgpt=chatgpt or Chat("PASS"),
                         codex_login=lambda: True, fetch=hook.fetch, close=hook.close, sleep=clock.sleep, clock=clock,
                         wait=True, out=lines.append, connector_names=("postiz",))
    return code, "\n".join(lines), log.recent_tasks(conn)[0]


def _writes(conn, row):
    return [(r["k"], r["state"], r["why"], r["result_id"]) for r in log.connector_calls_for(conn, row["task_id"])
            if r["kind"] in ("auto", "write")]


def _posts(fake):
    return [a for name, a in fake.calls if name == "schedulePostTool"]


# ---------- the form (pure) ----------

def test_read_drafts_reads_each_block_and_its_text_lines():
    found = connread.read_drafts(GOOD)
    assert [(d["account"], d["time"], d["text"]) for d in found] == [
        ("Garden Shop", "2026-11-07 15:00 UTC", "Tomatoes <b>now</b>\n\nSecond line"),
        ("seed notes", "2026-11-07 18:00 UTC", "Seeds.")]
    assert connread.read_drafts("No form here.") == []


def test_the_html_escapes_each_line_and_keeps_an_empty_one():
    assert connread.html_of("Tomatoes <b>now</b>\n\nSecond line") == "<p>Tomatoes &lt;b&gt;now&lt;/b&gt;</p><p></p><p>Second line</p>"


def test_the_word_count_ends_before_the_drafts_form_only_when_it_is_the_form():
    assert checking.word_count(GOOD) == 2
    assert checking.word_count("One two.\n\n## Drafts\nthree four") == 5  # not the form: counted as before


# ---------- the writes ----------

def test_after_a_pass_each_draft_is_made_with_the_pins_from_the_entry(postiz):
    fake, conn = postiz
    code, out, row = _route(conn, Scripted(READ, GOOD))
    assert code == 0, out
    assert [(k, s) for k, s, _, _ in _writes(conn, row)] == [(2, "made"), (3, "made")]
    first, second = _posts(fake)
    post = first["socialPost"][0]
    assert post == {"integrationId": "int-1", "date": "2026-11-07T15:00:00.000Z", "type": "draft", "shortLink": False,
                    "isPremium": False, "settings": [],
                    "postsAndComments": [{"content": "<p>Tomatoes &lt;b&gt;now&lt;/b&gt;</p><p></p><p>Second line</p>",
                                          "attachments": []}]}
    assert second["socialPost"][0]["integrationId"] == "int-2"  # matched case-insensitively
    assert _writes(conn, row)[0][3] == "post-63" and connread.RISK_LINE in out


def test_the_form_line_is_on_the_build_prompt_and_never_on_the_check(postiz):
    fake, conn = postiz
    worker, chat = Scripted(READ, GOOD), Chat("PASS")
    _route(conn, worker, chat)
    assert connread.DRAFTS_LINE in worker.prompts[1] and connread.DRAFTS_LINE not in worker.prompts[0]
    assert connread.DRAFTS_LINE not in chat.prompts[0]


@pytest.mark.parametrize("draft, why", [
    (("Nobody", "2026-11-07 15:00 UTC", "x"), "account Nobody isn't in postiz's account list"),
    (("Garden Shop", "2026-11-05 15:00 UTC", "x"), "time 2026-11-05 15:00 UTC isn't in the future"),
    (("Garden Shop", "tomorrow at three", "x"), "time tomorrow at three doesn't read as YYYY-MM-DD HH:MM UTC"),
    (("Garden Shop", "2026-11-07 15:00 UTC", ""), "the text is empty"),
])
def test_a_bad_block_is_refused_alone_and_the_rest_are_made(postiz, draft, why):
    fake, conn = postiz
    form = _form(draft, ("Seed Notes", "2026-11-07 18:00 UTC", "Seeds."))
    code, out, row = _route(conn, Scripted(READ, form))
    writes = _writes(conn, row)
    assert (writes[0][1], writes[0][2]) == ("refused", why) and writes[1][1] == "made" and len(_posts(fake)) == 1


def test_eleven_drafts_refuse_the_whole_form_and_ten_go(postiz):
    fake, conn = postiz
    many = [("Garden Shop", "2026-11-07 15:00 UTC", f"caption {k}") for k in range(11)]
    code, out, row = _route(conn, Scripted(READ, _form(*many)))
    assert {w[1] for w in _writes(conn, row)} == {"refused"} and _posts(fake) == []
    assert _writes(conn, row)[0][2] == "11 drafts, past the 10 limit"
    code, out, row = _route(conn, Scripted(READ, _form(*many[:10])))
    assert [w[1] for w in _writes(conn, row)] == ["made"] * 10


def test_no_write_on_a_failed_check(postiz):
    fake, conn = postiz
    code, out, row = _route(conn, Scripted(READ, GOOD, GOOD), Chat("FIX\n1. [must] wrong", "FIX\n1. not fixed: still"))
    assert log.get_task(conn, row["task_id"])["check_state"] == "failed" and _writes(conn, row) == [] and _posts(fake) == []


def test_a_pin_the_entry_lacks_refuses_that_write(postiz):
    fake, conn = postiz
    connectors.set_auto("postiz", "schedulePostTool", ['type="draft"'], run_folder=cli.DB_PATH.parent / "run")
    code, out, row = _route(conn, Scripted(READ, GOOD))
    assert _writes(conn, row)[0][1:3] == ("refused", "pin missing: shortLink") and _posts(fake) == []


def test_a_failed_write_never_fails_the_task(postiz):
    fake, conn = postiz
    fake.answers["schedulePostTool"] = lambda a: json.dumps({"errors": ["the account is disconnected"]})
    code, out, row = _route(conn, Scripted(READ, GOOD))
    task = log.get_task(conn, row["task_id"])
    assert task["status"] == "done" and task["check_state"] == "passed"
    assert _writes(conn, row)[0][1:3] == ("failed", "the server said: the account is disconnected")


def test_a_click_write_waits_then_run_makes_it_and_skip_skips_it(postiz):
    fake, conn = postiz
    connectors.set_tools("postiz", ["schedulePostTool=write"], [], env_path=cli.ENV_PATH,
                         run_folder=cli.DB_PATH.parent / "run")
    connectors.set_auto("postiz", "schedulePostTool", PINS, run_folder=cli.DB_PATH.parent / "run")
    doc = connectors.load()
    doc["connectors"]["postiz"]["tools"]["schedulePostTool"]["kind"] = "write"  # a click write with its pins
    connectors.save(doc)
    code, out, row = _route(conn, Scripted(READ, GOOD))
    assert [w[1] for w in _writes(conn, row)] == ["waiting", "waiting"] and _posts(fake) == []
    view = jsonview.task_view(conn, log.get_task(conn, row["task_id"]))
    assert view["waiting_on"] == "connector_write"
    assert view["connectors"]["calls"][1]["draft"] == {"account": "Garden Shop", "time": "2026-11-07 15:00 UTC"}
    out1 = receipt.Receipt()
    assert cli.cmd_connectors_write(conn, [row["task_id"]], run=2, skip=None, secrets=[], out=out1) == 0
    out2 = receipt.Receipt()
    assert cli.cmd_connectors_write(conn, [row["task_id"]], run=None, skip=3, secrets=[], out=out2) == 0
    assert [w[1] for w in _writes(conn, row)] == ["made", "skipped"] and len(_posts(fake)) == 1
    assert jsonview.task_view(conn, log.get_task(conn, row["task_id"]))["waiting_on"] is None
    out3 = receipt.Receipt()
    assert cli.cmd_connectors_write(conn, [row["task_id"]], run=2, skip=None, secrets=[], out=out3) == 2
    assert out3.code == "wrong_state"


def test_the_servers_log_shows_exactly_the_built_calls(postiz):
    fake, conn = postiz
    code, out, row = _route(conn, Scripted(READ, GOOD))
    built = [json.loads(r["args"]) for r in log.connector_calls_for(conn, row["task_id"]) if r["kind"] == "auto"]
    assert _posts(fake) == built
    assert [name for name, _ in fake.calls] == ["integrationList", "schedulePostTool", "schedulePostTool"]


# ---------- the live check's B2 (6 Nov): two accounts share a name ----------

TWINS = [{"id": "t-1", "name": "Respawn Room", "platform": "tiktok-business"},
         {"id": "i-1", "name": "Respawn Room", "platform": "instagram-standalone"},
         {"id": "y-1", "name": "HotMic Moments", "platform": "youtube"}]


def test_the_form_line_says_how_to_name_an_account_that_shares_its_name():
    assert "when two accounts share a name, write it as `name (platform)`" in connread.DRAFTS_LINE


def test_a_shared_name_needs_its_platform_and_then_matches_that_account():
    draft = {"account": "Respawn Room", "time": "2026-11-07 15:00 UTC", "text": "TEST DO NOT POST"}
    pins = {"type": "draft", "shortLink": False, "isPremium": False, "settings": [], "attachments": []}
    args, why = connread.build_call(draft, TWINS, pins, "postiz", NOW)
    assert args is None and why == "two accounts are named Respawn Room: write it as name (platform)"
    args, why = connread.build_call({**draft, "account": "Respawn Room (tiktok-business)"}, TWINS, pins, "postiz", NOW)
    assert why is None and args["socialPost"][0]["integrationId"] == "t-1"
    args, why = connread.build_call({**draft, "account": "hotmic moments"}, TWINS, pins, "postiz", NOW)
    assert why is None and args["socialPost"][0]["integrationId"] == "y-1"


@pytest.mark.parametrize("answer, found", [
    ('[{"postId": "p-1", "integration": "int-1"}]', ("p-1", None)),                      # Phase 0's documented shape
    ('{"output": [{"postId": "p-2", "previewUrl": "https://x.example.test/p/2"}]}', ("p-2", None)),
    ('{"output": [{"id": "p-3", "previewUrl": "https://x.example.test/p/3"}]}', ("p-3", None)),  # an id beside its link
    ('{"output": {"errors": ["no integration"]}}', (None, "the server said: no integration")),
])
def test_the_servers_answer_is_read_wherever_its_id_or_errors_sit(answer, found):
    """The live check's B2 (6 Nov): Postiz made the 3 drafts, but its answer wasn't the documented shape, so the row read
    `failed`. The reader walks the whole answer: an error anywhere first, then a postId, then an id beside a previewUrl."""
    assert connread._post_id(answer) == found


# ---------- lift brief 1, rider 23: the draft's link ----------

@pytest.mark.parametrize("answer, url, link", [
    ('[{"postId": "p-1", "previewUrl": "https://postiz.com/p/1/preview"}]', "https://mcp.example.test/mcp", "https://postiz.com/p/1/preview"),
    ('[{"postId": "p-1", "previewUrl": "https://app.postiz.com/p/1"}]', "https://mcp.example.test/mcp", "https://app.postiz.com/p/1"),
    ('[{"postId": "p-1", "previewUrl": "https://mcp.example.test/p/1"}]', "https://mcp.example.test/mcp", "https://mcp.example.test/p/1"),
    ('[{"postId": "p-1", "previewUrl": "http://postiz.com/p/1"}]', "https://mcp.example.test/mcp", None),  # not https
    ('[{"postId": "p-1", "previewUrl": "https://evil.example.test/p/1"}]', "https://mcp.example.test/mcp", None),  # another host
    ('[{"postId": "p-1", "previewUrl": "https://postiz.com.evil.test/p"}]', "https://mcp.example.test/mcp", None),
    ('[{"postId": "p-1"}]', "https://mcp.example.test/mcp", None),
    ('not json', "https://mcp.example.test/mcp", None),
])
def test_the_preview_link_is_kept_only_on_https_on_the_connectors_host_or_postiz(answer, url, link):
    assert connread.preview_link(answer, url) == link


def test_a_made_write_keeps_its_link_on_the_row(tmp_path, serve, monkeypatch):
    answer = lambda a: json.dumps([{"postId": "p-9", "previewUrl": "https://postiz.com/p/9/preview"}])  # noqa: E731
    fake = serve(tools=[tool("integrationList", "List the accounts.", read_only=True), post_tool()],
                 answers={"integrationList": lambda a: ACCOUNTS, "schedulePostTool": answer})
    env = tmp_path / "router.env"
    env.write_text("")
    monkeypatch.setattr(cli, "ENV_PATH", env)
    run = cli.DB_PATH.parent / "run"
    connectors.add("postiz", fake.url, None, "", env_path=env, run_folder=run)
    connectors.set_tools("postiz", ["integrationList=read"], [], env_path=env, run_folder=run)
    connectors.set_auto("postiz", "schedulePostTool", PINS, run_folder=run)
    monkeypatch.setattr(connread, "_now", lambda now=None: now or NOW)
    conn = log.init_db(cli.DB_PATH)
    code, out, row = _route(conn, Scripted(READ, GOOD))
    assert code == 0, out
    made = [r for r in log.connector_calls_for(conn, row["task_id"]) if r["state"] == "made"]
    assert [r["link"] for r in made] == ["https://postiz.com/p/9/preview"] * 2
    conn.close()
