// MCP cleanup, row 8 (e): a card sent from chat says so. The task's `source` is already in its JSON
// (router/jsonview.py); "from chat" goes in the card's meta line when it is `mcp`, and nowhere else. Every value is fake.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { cardMeta } from "../../static/app.js";

const TASK = { task_id: "sr-20261120-100000-0001", n: 12, mode: "route", skill: "code", agent: "claude",
  project: "garden-site", created_at: null, status: "done", calls: [] };

test("a task the MCP sent reads 'from chat' after its tag", () => {
  const meta = cardMeta({ ...TASK, source: "mcp" });
  assert.match(meta, /^#12 · .* · project garden-site · from chat$/);
});

for (const source of ["ui", "cli", "split", null, undefined, "MCP", "chat"]) {
  test(`a task with source ${JSON.stringify(source)} doesn't say it`, () => {
    const meta = cardMeta({ ...TASK, source });
    assert.doesNotMatch(meta, /from chat/);
    assert.match(meta, /^#12 · .* · project garden-site$/);
  });
}

test("the card draws its meta line from cardMeta", () => {
  const js = readFileSync(new URL("../../static/app.js", import.meta.url), "utf8");
  assert.match(js, /h\("div", \{ class: "bubble-meta", text: cardMeta\(task, summary\) \}\)/);
});
