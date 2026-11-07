// Lift brief 1, row 1 (the riders, page half): 37 a card that came back says why on its line; 38 a jump whose older read
// fails says the log couldn't be read; 39 a project still reading shows no "no tasks" flash, and an open task older than
// the newest 50 keeps the 5 s pace; 40 Needs you reads status's open_tasks (every task waiting on the owner, whatever its
// age); 41 pagedom's assert helper prints a node's path, never the whole page. Fixtures are invented.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { cardLine, emptyStreamWords, jumpMissWords, needsYouList, pollInterval, POLL_IDLE_MS, POLL_OPEN_MS } from "../../static/app.js";
import { assertText, loadPage, pathOf } from "./pagedom.js";

const demo = (name) => JSON.parse(readFileSync(new URL(`../../demo/${name}`, import.meta.url), "utf8"));
const TASKS = demo("log.json").tasks;

const OLD = { task_id: "sr-old", n: 3, status: "returned", outcome: null, waiting_on: "pick", mode: "relay", preset: "versus" };
const NEW = { task_id: "sr-new", n: 90, status: "done", outcome: "passed", waiting_on: null };

test("40: Needs you lists an open task older than the newest 50 from status's open_tasks, once", () => {
  const list = needsYouList([NEW], [OLD]);
  assert.deepEqual(list.you.map((i) => i.n), [3]);
  assert.equal(needsYouList([NEW, OLD], [OLD]).you.length, 1);
  assert.equal(needsYouList([NEW]).you.length, 0);
});

test("39: an open task only status knows keeps the 5 s pace", () => {
  assert.equal(pollInterval([NEW], 0, 0, false), POLL_IDLE_MS);
  assert.equal(pollInterval([NEW], 0, 0, false, [OLD]), POLL_OPEN_MS);
});

test("39: a project whose tasks are still being read says so, not that it has none", () => {
  const project = { name: "garden", handoff_lines: 12 };
  const reading = { key: "project:garden", pages: 0 };
  assert.equal(emptyStreamWords({ read: reading, project }), "Loading this project's tasks…");
  assert.match(emptyStreamWords({ read: { key: "project:garden", pages: 1 }, project }), /^No tasks in garden yet/);
  assert.equal(emptyStreamWords({ read: reading, project, logError: "busy" }), "The log could not be read: busy");
  assert.equal(emptyStreamWords({ read: { key: "chat:tray", pages: 0 }, chatKnown: true }), "Loading this chat's tasks…");
  assert.equal(emptyStreamWords({}), "No tasks here yet. Type below and press Enter.");
});

test("37: a card that came back says why on its line", () => {
  const task = TASKS.find((t) => t.outcome === "returned" && /make_media/.test(t.route_reason || ""));
  const line = cardLine(task, null);
  assert.match(line.text, /^came back to you: make_media needs Grok Bot/);
  assert.ok(line.text.length <= "came back to you: ".length + 141, line.text);
  const bare = cardLine({ ...task, route_reason: null }, null);
  assert.equal(bare.text, "came back to you");
});

test("38: a jump whose older read failed says the log couldn't be read", () => {
  assert.equal(jumpMissWords(28, false), "#28 could not be found");
  assert.equal(jumpMissWords(null, false), "That task could not be found");
  assert.equal(jumpMissWords(28, true), "The log could not be read, so #28 can't be shown");
  assert.equal(jumpMissWords(null, true), "The log could not be read, so that task can't be shown");
});

test("41: pagedom's helper names a node by its path and prints only its text", async () => {
  const page = await loadPage();
  const node = page.el("stream");
  assert.match(pathOf(node), /^body > .*#stream$/);
  assertText(node, node.textContent);
  assert.throws(() => assertText(node, "something else"), (e) => {
    assert.match(e.message, /#stream/);
    assert.ok(e.message.length < 600, "the whole page was printed");
    return true;
  });
});
