"""MCP brief 3, row 1 (A14): a SPEC.md with no `## Examples` or `## Done when` list is saved as ever, with one more
line saying no item is labelled, so no step can cover one. Never a refusal."""
from router import __main__ as cli
from router import mcp_tools as mt
from router import spec
from tests.test_filemode_flow import CopyWorker, conn, project, route, runner  # noqa: F401 (fixtures)
from tests.test_handoff_contract import HANDOFF
from tests.test_mcp_spec import P, _srv, spec_doc
from tests.test_mcp_server import call
from tests.test_relay import Chat
from tests import mcp_stdio as kit

FREE = "# Garden\n\nThe basil wants water every morning.\n"
LABELLED = "# Garden\n\n## Examples\n- water the basil\n\n## Done when\n- tests pass\n"


def test_the_line_is_the_one_the_brief_wrote_and_the_servers_copy_matches():
    assert spec.NO_LABELS_LINE == ("This SPEC.md has no `## Examples` or `## Done when` list, so no item is labelled "
                                   "and no step can cover one.")
    assert mt.NO_LABELS_LINE == spec.NO_LABELS_LINE


def _save(conn, text):
    lines = []
    code = cli.cmd_project(["spec", "garden"], conn=conn, save=True, notes=text, expect=None, out=lines.append,
                           secrets=())
    return code, "\n".join(lines)


def test_a_free_text_spec_saves_with_the_line(project, conn):
    code, said = _save(conn, FREE)
    assert code == 0 and "Saved SPEC.md of garden" in said
    assert spec.NO_LABELS_LINE in said
    assert (project / "SPEC.md").read_text() == FREE


def test_a_labelled_spec_saves_without_it(project, conn):
    code, said = _save(conn, LABELLED)
    assert code == 0 and spec.NO_LABELS_LINE not in said


def test_save_to_project_adds_the_line_for_a_free_text_spec(project, conn, runner):
    code, said, row = route(conn, worker=CopyWorker(("# Draft\n\nJust words, no lists.\n\n" + HANDOFF, {})),
                            chatgpt=Chat("PASS"))
    lines = []
    code = cli.cmd_project(["save", "garden"], conn=conn, task=row["task_id"], path="SPEC.md", out=lines.append,
                           secrets=())
    assert code == 0, lines
    assert spec.NO_LABELS_LINE in "\n".join(lines)


def test_save_to_project_of_another_path_never_says_it(project, conn, runner):
    code, said, row = route(conn, worker=CopyWorker(("# Draft\n\nJust words.\n\n" + HANDOFF, {})), chatgpt=Chat("PASS"))
    lines = []
    code = cli.cmd_project(["save", "garden"], conn=conn, task=row["task_id"], path="notes.md", out=lines.append,
                           secrets=())
    assert code == 0, lines
    assert spec.NO_LABELS_LINE not in "\n".join(lines)


def _mcp_save(view):
    answer = lambda args: (0, kit.envelope(0, message="Saved SPEC.md",  # noqa: E731
                                           project={"name": P, "commit": "a1b2c3d4e5f6a7b8", "spec": view}))
    srv, out, runs = _srv(answer=answer)
    text = FREE
    found = call(srv, out, "save_spec", {"part": 1, "of": 1, "text": text, "was": "none", "chars": len(text),
                                         "hash": mt.short_hash(text)}, rid=1)["result"]
    return found["content"][0]["text"]


def test_save_spec_from_chat_adds_the_line_when_the_router_read_no_labels():
    said = _mcp_save({"exists": True, "examples": [], "done_when": []})
    assert said.startswith("Saved: SPEC.md") and mt.NO_LABELS_LINE in said


def test_save_spec_from_chat_without_it_when_labelled():
    said = _mcp_save({"exists": True, "examples": ["E1"], "done_when": ["D1"]})
    assert mt.NO_LABELS_LINE not in said
    assert spec_doc  # the shared helper stays imported for its fixture text
