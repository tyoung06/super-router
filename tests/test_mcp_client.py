"""The connector brief, row 3: the MCP client (`router/mcp_client.py`), plain JSON-RPC over `requests` against the fake
server (`tests/fake_mcp.py`). `initialize`, `notifications/initialized`, then `Mcp-Session-Id` and `MCP-Protocol-Version`
on every request after; `tools/list` follows `nextCursor`; `tools/call` joins the text items. An answer is JSON or an
event stream. Every failure is `McpError(why)`, redacted, never the key or the request body; the key goes only in the
Bearer header and never in a repr; `https` only, but `http://127.0.0.1` for tests. Every value here is fake."""
import pytest

from router import mcp_client
from tests.fake_mcp import loopback, serve, tool  # noqa: F401 (fixtures)

KEY = "fake-" + "connector-" + "value-0123456789"  # built from pieces; a fake


TOOLS = [tool("get_price", "The price of a coin.", read_only=True, required=("id",)),
         tool("make_draft", "Make a draft.", read_only=False, required=("text",))]
ANSWERS = {"get_price": lambda a: f'{{"result": {{"{a["id"]}": 1009}}}}', "make_draft": lambda a: '{"postId": "p-1"}'}


@pytest.mark.parametrize("style", ["json", "sse"])
def test_both_answer_styles_list_and_call(serve, style):
    fake = serve(style=style, tools=TOOLS, answers=ANSWERS)
    s = mcp_client.Session(fake.url)
    tools = s.list_tools()
    assert [t["name"] for t in tools] == ["get_price", "make_draft"]
    assert tools[0]["annotations"] == {"readOnlyHint": True}
    assert s.call("get_price", {"id": "bitcoin"}) == ('{"result": {"bitcoin": 1009}}', False)
    assert fake.methods() == ["initialize", "notifications/initialized", "tools/list", "tools/call"]


def test_the_session_header_and_protocol_version_ride_on_every_request_after_initialize(serve):
    fake = serve(tools=TOOLS, answers=ANSWERS)
    s = mcp_client.Session(fake.url)
    s.list_tools()
    first, *rest = fake.requests
    assert "Mcp-Session-Id" not in first["headers"] and first["body"]["params"]["protocolVersion"] == "2025-06-18"
    assert first["body"]["params"]["clientInfo"]["name"] == "super-router"
    assert all(r["headers"]["Mcp-Session-Id"] == "fake-session-1" for r in rest)
    assert all(r["headers"]["MCP-Protocol-Version"] == "2025-06-18" for r in rest)
    assert all("text/event-stream" in r["headers"]["Accept"] for r in fake.requests)


def test_list_tools_follows_next_cursor(serve):
    many = [tool(f"t{k}", f"tool {k}", read_only=True) for k in range(7)]
    fake = serve(tools=many, page=3)
    assert [t["name"] for t in mcp_client.Session(fake.url).list_tools()] == [f"t{k}" for k in range(7)]
    assert fake.methods().count("tools/list") == 3


def test_the_key_goes_only_in_the_bearer_header(serve):
    fake = serve(tools=TOOLS, answers=ANSWERS, key=KEY)
    s = mcp_client.Session(fake.url, key=KEY)
    s.list_tools()
    assert all(r["headers"]["has_bearer"] == "True" for r in fake.requests)
    assert all(KEY not in r["path"] and KEY not in str(r["body"]) for r in fake.requests)
    assert KEY not in repr(s) and KEY not in str(vars(s).get("url", ""))


def test_a_wrong_key_is_an_error_that_never_names_it(serve):
    fake = serve(tools=TOOLS, key="the-right-" + "one-0000000000")
    with pytest.raises(mcp_client.McpError) as e:
        mcp_client.Session(fake.url, key=KEY).list_tools()
    assert "401" in str(e.value) and KEY not in str(e.value) and KEY not in repr(e.value)


@pytest.mark.parametrize("how, words", [
    ({"status": 500}, "HTTP 500"),
    ({"rpc_error": ("tools/list", "the server broke")}, "the server broke"),
])
def test_an_http_or_json_rpc_error_is_an_mcp_error(serve, how, words):
    fake = serve(tools=TOOLS, **how)
    with pytest.raises(mcp_client.McpError) as e:
        mcp_client.Session(fake.url).list_tools()
    assert words in str(e.value)


def test_a_tool_error_is_an_mcp_error_with_its_words(serve):
    fake = serve(tools=TOOLS, answers={"get_price": lambda a: ("no such coin", True)})
    with pytest.raises(mcp_client.McpError) as e:
        mcp_client.Session(fake.url).call("get_price", {"id": "x"})
    assert "the tool returned an error: no such coin" in str(e.value)


def test_an_error_never_carries_the_request_body_or_the_key(serve):
    fake = serve(tools=TOOLS, rpc_error=("tools/call", f"bad call {KEY}"), key=KEY)
    with pytest.raises(mcp_client.McpError) as e:
        mcp_client.Session(fake.url, key=KEY).call("get_price", {"id": "secret-argument-words"})
    assert KEY not in str(e.value) and "secret-argument-words" not in str(e.value) and "[REDACTED]" in str(e.value)


def test_a_timeout_is_an_mcp_error(serve):
    fake = serve(tools=TOOLS, answers=ANSWERS, slow=1.5)
    s = mcp_client.Session(fake.url, timeout=0.5)
    with pytest.raises(mcp_client.McpError) as e:
        s.call("get_price", {"id": "bitcoin"})
    assert "timed out" in str(e.value)


def test_a_body_past_2_mb_is_stopped(serve):
    fake = serve(tools=TOOLS, huge=mcp_client.MAX_BODY + 10)
    with pytest.raises(mcp_client.McpError) as e:
        mcp_client.Session(fake.url).call("get_price", {"id": "bitcoin"})
    assert "past the 2 MB limit" in str(e.value)


def test_a_body_under_the_cap_is_read_whole(serve):
    fake = serve(tools=TOOLS, huge=430_342)
    text, is_error = mcp_client.Session(fake.url).call("get_price", {"id": "bitcoin"})
    assert len(text) == 430_342 and not is_error


@pytest.mark.parametrize("url", ["http://mcp.example.test/mcp", "http://localhost:9/mcp", "ftp://x/mcp", "mcp.example.test",
                                 "http://127.0.0.2:9/mcp", "https://user:pw@mcp.example.test/mcp"])
def test_only_https_or_loopback_http_is_taken(url):
    with pytest.raises(mcp_client.McpError):
        mcp_client.Session(url)


def test_https_is_taken_without_a_request_until_one_is_made():
    s = mcp_client.Session("https://mcp.example.test/mcp", key=KEY)
    assert repr(s) == "Session(https://mcp.example.test/mcp)" and KEY not in repr(s)


def test_an_errors_line_breaks_read_as_dots_never_a_mark(serve):
    fake = serve(tools=TOOLS, answers={"get_price": lambda a: ("The code contains TypeScript diagnostics:\n- Type 'string'\n  is wrong", True)})
    with pytest.raises(mcp_client.McpError) as e:
        mcp_client.Session(fake.url).call("get_price", {"id": "x"})
    assert "�" not in str(e.value) and "diagnostics: · - Type 'string' · is wrong" in str(e.value)
