"""The connector brief, row 8 (the server side): the page's commands. A send on Route or a relay team carries one
`--connector` per picked connector, each one status lists, refused on Split and Plan; Settings → Connectors runs
`sr connectors add` (the key only on the command's stdin, never its argv, display or repr), `tools --allow/--off` and
`remove`; a card's click write runs `sr connectors write <task> --run|--skip <k>`. The page never builds `auto`. Every
built argv is handed to the real `sr` parser. Every value here is fake."""
import json

import pytest

from router import __main__ as cli
from router import page_commands as pc

TID = "sr-20261106-180200-ab12"
KEY = "fake-" + "page-" + "key-value-0123456789"


@pytest.fixture
def status():
    every = ["claude", "chatgpt"]
    return {"presets": [{"name": "collab", "slots": [{"name": "plan", "default": "claude", "allowed": every}]}],
            "skills": [{"key": "writing"}], "drop_folder": None,
            "connectors": {"list": [{"name": "seed-prices", "state": "ok"}, {"name": "garden-posts", "state": "ok"}],
                           "problem": None}}


def _parses(command):
    args = list(command.args)
    return cli._parser(None, quiet=True).parse_args(args)


def test_a_route_send_carries_one_connector_flag_per_pick(status):
    command = pc.build({"action": "send", "team": "route", "text": "bitcoin now", "connectors": ["seed-prices",
                                                                                               "garden-posts"]}, status)
    assert command.copy() == "sr route --connector seed-prices --connector garden-posts -- 'bitcoin now'"
    assert _parses(command).connector == ["seed-prices", "garden-posts"]


def test_a_relay_send_carries_them_too(status):
    command = pc.build({"action": "send", "team": "collab", "text": "x", "connectors": ["seed-prices"]}, status)
    assert "--connector" in command.args and _parses(command).connector == ["seed-prices"]


@pytest.mark.parametrize("request_, words", [
    ({"action": "send", "team": "split", "text": "x", "connectors": ["seed-prices"]}, "Route and the relay teams"),
    ({"action": "send", "team": "plan", "text": "x", "project": "garden", "connectors": ["seed-prices"]},
     "Route and the relay teams"),
    ({"action": "send", "team": "route", "text": "x", "connectors": ["nobody"]}, "no connector nobody"),
    ({"action": "send", "team": "route", "text": "x", "connectors": ["seed-prices", "seed-prices"]}, "once"),
    ({"action": "send", "team": "route", "text": "x", "connectors": "seed-prices"}, "a list"),
])
def test_a_bad_connector_pick_is_refused_before_anything_runs(status, request_, words):
    with pytest.raises(pc.Refused) as e:
        pc.build(request_, status)
    assert words in str(e.value)


def test_add_puts_the_key_on_stdin_only(status):
    command = pc.build({"action": "connectors_add", "name": "garden-posts", "url": "https://mcp.example.test/mcp",
                        "key_name": "GARDEN_KEY", "key": KEY}, status)
    assert list(command.args) == ["connectors", "--json", "--source", "ui", "add", "garden-posts",
                                  "https://mcp.example.test/mcp", "--key-name", "GARDEN_KEY"]
    assert command.stdin == KEY and KEY not in repr(command) and KEY not in command.display()
    assert KEY not in json.dumps(command.parts()) and _parses(command).key_name == "GARDEN_KEY"
    none = pc.build({"action": "connectors_add", "name": "seed-prices", "url": "https://mcp.example.test/mcp"}, status)
    assert "--key-name" not in none.args and none.stdin == ""


@pytest.mark.parametrize("request_", [
    {"action": "connectors_add", "name": "Bad Name", "url": "https://mcp.example.test/mcp"},
    {"action": "connectors_add", "name": "x", "url": "-https://mcp.example.test/mcp"},
    {"action": "connectors_add", "name": "x", "url": "ftp://mcp.example.test/mcp"},
    {"action": "connectors_add", "name": "x", "url": "https://mcp.example.test/mcp", "key_name": "lower", "key": "v"},
    {"action": "connectors_add", "name": "x", "url": "https://mcp.example.test/mcp", "key_name": "K", "key": "a\nb"},
    {"action": "connectors_add", "name": "x", "url": "https://mcp.example.test/mcp", "key": "v"},
    {"action": "connectors_tools", "name": "seed-prices", "tool": "execute", "kind": "auto"},
    {"action": "connectors_tools", "name": "seed-prices", "tool": "-x", "kind": "read"},
    {"action": "connectors_auto", "name": "seed-prices"},
    {"action": "connectors_write", "task_id": TID, "run": 1, "skip": 2},
    {"action": "connectors_write", "task_id": "#5", "run": 1},
])
def test_a_bad_connectors_request_is_refused(status, request_):
    with pytest.raises(pc.Refused):
        pc.build(request_, status)


def test_tools_remove_and_write_build_their_commands(status):
    allow = pc.build({"action": "connectors_tools", "name": "seed-prices", "tool": "execute", "kind": "read"}, status)
    assert allow.copy() == "sr connectors tools seed-prices --allow execute=read" and _parses(allow).allow == ["execute=read"]
    off = pc.build({"action": "connectors_tools", "name": "seed-prices", "tool": "execute", "kind": "off"}, status)
    assert off.copy() == "sr connectors tools seed-prices --off execute"
    remove = pc.build({"action": "connectors_remove", "name": "seed-prices"}, status)
    assert remove.copy() == "sr connectors remove seed-prices"
    run = pc.build({"action": "connectors_write", "task_id": TID, "run": 2}, status)
    assert run.copy() == f"sr connectors write {TID} --run 2" and _parses(run).run == 2
    skip = pc.build({"action": "connectors_write", "task_id": TID, "skip": 3}, status)
    assert skip.copy() == f"sr connectors write {TID} --skip 3"
