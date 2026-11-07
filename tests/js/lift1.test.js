// Lift brief 1 (rows 2 to 11): the page's part. Row 2: a stuck call's card says "Stuck: no output for 10 minutes", Needs
// you lists it, and Resume makes the same agent's call again. Fixtures are invented.
import { test } from "node:test";
import assert from "node:assert/strict";
import { cardLine, needsYou, rescueOffers, stuckWords, taskSummary, verdictLine } from "../../static/app.js";

const STUCK = { task_id: "sr-s", n: 41, status: "failed", outcome: "stuck", waiting_on: null, agent: "claude", mode: "route",
  result: "stuck: no output for 10 minutes", resume: { ok: true, agent: "claude", substitute: "claude" } };

test("row 2: a stuck card says why, Needs you lists it, and Resume is the same agent again", () => {
  assert.equal(stuckWords(STUCK), "Stuck: no output for 10 minutes");
  assert.equal(stuckWords({ ...STUCK, result: null }), "Stuck");
  assert.equal(cardLine(STUCK, null).text, "stuck: no output for 10 minutes");
  assert.equal(verdictLine(STUCK, null).text, "Stuck: no output for 10 minutes");
  assert.equal(needsYou(STUCK), "Stuck");
  assert.equal(needsYou({ ...STUCK, resume: { ok: false } }), null);
  assert.equal(taskSummary(STUCK).tone, "bad");
  const resume = rescueOffers(STUCK).find((o) => o.key === "resume");
  assert.equal(resume.label, "Resume: Claude again");
});

// ---------- row 11: the page ----------
import {
  callCommandsLines, callInstructionsLines, callLessLines, callPagesLines, commandsTabView, notesPieceTabs, parseCommandsFile,
  playbookLines, playbooksTabView, stepPills, takePlaybookSlashes,
} from "../../static/app.js";

const STATUS = {
  agents: [{ name: "claude", version: "2.1.319", abilities: { commands: { on: true, why: null }, pages: { on: false, why: "the pages check failed" } } }],
  command_domains: { list: ["registry.npmjs.org", "pypi.org"], changes: [{ at: "2026-11-06T05:00:00+00:00", added: "pypi.org" }] },
  playbooks: { list: [{ name: "break-ui", command: "/break-ui", chars: 812, sha256: "ab".repeat(32), left_out: ["worst.json"], added_at: "2026-11-06T05:00:00+00:00" },
    { name: "animate", command: "/an", chars: 90, sha256: "cd".repeat(32), left_out: [], added_at: "2026-11-06T05:01:00+00:00" }],
  projects: { "seed-trays": ["break-ui"] } },
};

test("row 11: Settings → Commands says the check's state and lists each site with its change log", () => {
  const view = commandsTabView(STATUS);
  assert.equal(view.state, "Commands: on (Claude Code 2.1.319)");
  assert.deepEqual(view.domains, ["registry.npmjs.org", "pypi.org"]);
  assert.equal(view.changes[0], "added pypi.org");
  const off = commandsTabView({ ...STATUS, agents: [{ name: "claude", version: "2.1.319", abilities: { commands: { on: false, why: "the commands check hasn't run yet" } } }] });
  assert.equal(off.state, "Commands: off: the commands check hasn't run yet");
  assert.equal(commandsTabView({}).state, "Commands: off: Claude isn't set up");
});

test("row 11: Settings → Playbooks lists each with its command, size, left-out files and a project's defaults", () => {
  const view = playbooksTabView(STATUS);
  assert.deepEqual(view.rows.map((r) => [r.name, r.command, r.size]), [["break-ui", "/break-ui", "812 characters"], ["animate", "/an", "90 characters"]]);
  assert.equal(view.rows[0].leftOut, "Left out: worst.json");
  assert.deepEqual(view.projects, [{ project: "seed-trays", names: ["break-ui"] }]);
  assert.deepEqual(playbooksTabView({}).rows, []);
});

test("row 11: Router notes has a tab per piece with its count, cap and hash, Grok's warning and the import line once", () => {
  const doc = { pieces: [{ key: "all_agents", title: "All agents", chars: 120, max: 8000, hash: "0123456789abcdef" },
    { key: "grok", title: "Grok", chars: 2100, max: 8000, hash: "fedcba9876543210" }],
  grok: { warning: "Grok's piece is long: it gives way first on Grok's limit." }, imported_at: "2026-11-06T04:50:00+00:00" };
  const tabs = notesPieceTabs(doc);
  assert.deepEqual(tabs.tabs.map((t) => [t.key, t.label, t.count]), [["all_agents", "All agents", "120 / 8,000"], ["grok", "Grok", "2,100 / 8,000"]]);
  assert.equal(tabs.tabs[1].warning, "Grok's piece is long: it gives way first on Grok's limit.");
  assert.equal(tabs.tabs[0].warning, null);
  assert.match(tabs.imported, /^Imported once from config\/router-notes\.md/);
  assert.equal(notesPieceTabs({ ...doc, imported_at: null }).imported, null);
});

test("row 11: a /command at the start of a word becomes a pill, stripped from the text; at most 3; any other /word stays", () => {
  const found = takePlaybookSlashes("Fix the header /break-ui then /an the menu", STATUS, []);
  assert.deepEqual(found.playbooks, ["break-ui", "animate"]);
  assert.equal(found.text, "Fix the header then the menu");
  assert.deepEqual(takePlaybookSlashes("see /etc/hosts and a/break-ui", STATUS, []).playbooks, []);
  assert.equal(takePlaybookSlashes("see /etc/hosts", STATUS, []).text, "see /etc/hosts");
  assert.deepEqual(takePlaybookSlashes("/break-ui again", STATUS, ["break-ui"]).playbooks, ["break-ui"]);  // once each
  const full = takePlaybookSlashes("/an", STATUS, ["a1", "a2", "a3"]);
  assert.deepEqual(full.playbooks, ["a1", "a2", "a3"]);
  assert.equal(full.text, "/an");  // past 3 it stays text
  assert.equal(full.refused, "A task takes at most 3 playbooks");
  assert.equal(takePlaybookSlashes("typing /break-u", STATUS, []).text, "typing /break-u");  // only a whole command
});

const SHOW = { calls: [
  { call_id: "c1", kind: "do", agent: "claude", status: "done", order: 1, commands: { ran: 14, failed: 2, file: "01-commands-claude.txt" },
    page_reads: [{ url: "https://docs.python.org/3/", chars: 5120 }, { url: "https://pypi.org/project/x/", chars: 800 }],
    less: "Ran without commands: the commands check hasn't run yet", instructions: { "CLAUDE.md": "pointer", "AGENTS.md": "left_out" } },
  { call_id: "c2", kind: "check", agent: "chatgpt", status: "done", order: 2, commands: null, page_reads: null, less: null, instructions: { "CLAUDE.md": "inline" } },
] };

test("row 11: Details' Commands, Pages, the less line and the instructions' left-out line", () => {
  assert.deepEqual(callCommandsLines(SHOW), [{ who: "do · Claude", line: "Commands · 14 ran · 2 failed", file: "01-commands-claude.txt" }]);
  assert.deepEqual(callPagesLines(SHOW), [{ who: "do · Claude", line: "Pages · 2 read",
    pages: ["https://docs.python.org/3/ · 5,120 characters", "https://pypi.org/project/x/ · 800 characters"] }]);
  assert.deepEqual(callLessLines(SHOW), ["do · Claude: Ran without commands: the commands check hasn't run yet"]);
  assert.deepEqual(callInstructionsLines(SHOW), ["do · Claude: AGENTS.md left out (past its cap)"]);
});

test("row 11: the commands file reads back one command per block, its output folded", () => {
  const text = "$ pip install x\nexit 0\n# install\nok\n\nline two\n\n$ pytest\nexit 1 (failed)\nE assert\n";
  const found = parseCommandsFile(text);
  assert.deepEqual(found.map((c) => [c.command, c.exit, c.failed]), [["pip install x", "exit 0", false], ["pytest", "exit 1 (failed)", true]]);
  assert.equal(found[0].output, "# install\nok\n\nline two");
  assert.deepEqual(parseCommandsFile(""), []);
});

test("row 11: a playbook's line and its text in Details", () => {
  const task = { playbooks: [{ name: "break-ui", chars: 812, text: "Find the worst case." }] };
  assert.deepEqual(playbookLines(task), [{ line: "Playbook: break-ui", text: "Find the worst case." }]);
  assert.deepEqual(playbookLines({ playbooks: null }), []);
});

test("row 11: a step pill's tooltip counts the commands its call ran", () => {
  const task = { task_id: "sr-1", mode: "route", status: "done", outcome: "passed", agent: "claude", checker: "chatgpt", steps: { chain: null } };
  const pills = stepPills(task, SHOW);
  assert.equal(pills[0].title, "14 commands");
  assert.equal(pills[1].title, undefined);
});

import { connectorWrites } from "../../static/app.js";

test("rider 23: a made draft's line has Open in Postiz from the link the router kept; never a plain-http one", () => {
  const draft = { account: "Garden Shop", time: "2026-11-07 15:00 UTC" };
  const task = { task_id: "sr-w", connectors: { calls: [
    { k: 2, connector: "postiz", tool: "schedulePostTool", state: "made", draft, link: "https://postiz.com/p/9/preview" },
    { k: 3, connector: "postiz", tool: "schedulePostTool", state: "made", draft, link: "http://postiz.com/p/9" },
    { k: 4, connector: "postiz", tool: "schedulePostTool", state: "failed", draft, why: "no", link: null }] } };
  assert.deepEqual(connectorWrites(task).links, ["https://postiz.com/p/9/preview", null, null]);
});
