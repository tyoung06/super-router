// Lift brief 2: the page's part. Fixtures are invented (the demo's garden theme).
import { test } from "node:test";
import assert from "node:assert/strict";
import { playbookLines } from "../../static/app.js";

test("row 1: a playbook's text comes from show (Details), never from the log's list", () => {
  const task = { playbooks: [{ name: "break-ui", command: "/break-ui", chars: 812, sha256: "ab" }] };
  const show = { playbooks: [{ name: "break-ui", command: "/break-ui", chars: 812, sha256: "ab", text: "Find the worst case." }] };
  assert.deepEqual(playbookLines(task, show), [{ line: "Playbook: break-ui", text: "Find the worst case." }]);
  assert.deepEqual(playbookLines(task, null), [{ line: "Playbook: break-ui", text: "" }]);
  assert.deepEqual(playbookLines({ playbooks: null }, show), []);
});

// ---------- row 10: every make_media image in the card ----------
import { readFileSync } from "node:fs";
import { copyImageWords, madeImages, madeImagesView } from "../../static/app.js";

const MEDIA = { task_id: "sr-m", skill: "make_media", status: "done", result: "Here is the badge." };
const img = (name, root = "media/out") => ({ path: `${root}/sr-m/${name}`, name, root, kind: "image", size: 2048 });

test("row 10: one, two and four images; nothing on a card with none or on another skill", () => {
  assert.deepEqual(madeImages(MEDIA, [img("a.png"), { ...img("notes.txt"), kind: "text" }, img("in.png", "media/in")]).map((f) => f.name), ["a.png"]);
  assert.deepEqual(madeImages({ ...MEDIA, skill: "code" }, [img("a.png")]), []);
  assert.deepEqual(madeImages(MEDIA, []), []);
  const one = madeImagesView([img("a.png")]);
  assert.equal(one.grid, false);
  assert.equal(one.items.length, 1);
  const two = madeImagesView([img("a.png"), img("b.png")]);
  assert.equal(two.grid, true);
  const four = madeImagesView(["a", "b", "c", "d"].map((n) => img(`${n}.png`)));
  assert.equal(four.grid, true);
  assert.equal(four.items.length, 4);
  assert.deepEqual(four.items[0].download, { path: "media/out/sr-m/a.png", name: "a.png" });
  assert.equal(madeImagesView([]), null);
});

test("row 10: the buttons' words and the copy refusal", () => {
  assert.equal(copyImageWords(true), "Copy image");
  assert.equal(copyImageWords(false), "Copy isn't available here");
  const item = madeImagesView([img("a.png")]).items[0];
  assert.deepEqual([item.downloadLabel, item.copyLabel], ["Download", "Copy image"]);
});

test("row 10: neither image button is bright, the grid breaks at 600 px, the image sits in the result", () => {
  const source = readFileSync(new URL("../../static/app.js", import.meta.url), "utf8");
  const css = readFileSync(new URL("../../static/app.css", import.meta.url), "utf8");
  const block = source.slice(source.indexOf("function madeImagesBlock"), source.indexOf("function madeImagesBlock") + 2500);
  assert.ok(block.includes("btn btn-quiet") && !block.includes("btn-primary"));
  assert.match(css, /\.made-images\.grid\s*{[^}]*grid-template-columns: repeat\(2/);
  assert.match(css, /@media \(max-width: 600px\)\s*{[^}]*\.made-images\.grid/);
  assert.ok(source.includes("madeImagesBlock(task)"));
});

// ---------- row 11: the page ----------
import { agentRoleLine, builtInTextLines, commandsTabView, slotViews } from "../../static/app.js";

const CHATGPT_ON = { name: "chatgpt", version: "0.162.1", abilities: { commands: { on: true, why: null },
  files_write: { on: true, why: null }, judge_reads: { on: true, why: null } } };
const CHATGPT_OFF = { name: "chatgpt", version: "0.162.1", abilities: {
  commands: { on: false, why: "Codex 0.162.1's build check hasn't run yet" },
  files_write: { on: false, why: "Codex 0.162.1's build check hasn't run yet" },
  judge_reads: { on: false, why: "Codex 0.162.1's read-only check hasn't run yet" } } };
const CURSOR = { name: "cursor", version: "2026.11.05-86047df", abilities: {
  files_write: { on: false, why: "a later brief (Cursor's own safety check failed on 2026.10.22 and 2026.11.05)" } } };

test("row 11: Settings → Commands has ChatGPT's line beside Claude's, with its venv words", () => {
  const claude = { name: "claude", version: "2.1.319", abilities: { commands: { on: true, why: null } } };
  const on = commandsTabView({ agents: [claude, CHATGPT_ON], command_domains: { list: [], changes: [] } });
  assert.equal(on.state, "Commands: on (Claude Code 2.1.319)");
  assert.equal(on.chatgpt, "ChatGPT's commands: on (Codex 0.162.1). A .venv, npm and git work in its copy; it writes files with its shell, since the patch tool can't run there.");
  const off = commandsTabView({ agents: [claude, CHATGPT_OFF], command_domains: { list: [], changes: [] } });
  assert.equal(off.chatgpt, "ChatGPT's commands: off: Codex 0.162.1's build check hasn't run yet");
  assert.equal(commandsTabView({ agents: [claude] }).chatgpt, null);
});

test("row 11: Settings → Agents says what ChatGPT and Cursor do by role", () => {
  assert.equal(agentRoleLine(CHATGPT_ON), "Builds in its copy with commands; judges with a read-only shell");
  assert.equal(agentRoleLine(CHATGPT_OFF), "Builds in text: Codex 0.162.1's build check hasn't run yet; judges in text: Codex 0.162.1's read-only check hasn't run yet");
  assert.equal(agentRoleLine(CURSOR), "In text: its safety check failed (2026.10.22 and 2026.11.05)");
  assert.equal(agentRoleLine({ name: "claude", abilities: {} }), null);
});

test("row 11: Details says Built in text where a builder used the file view, and past the view's cap", () => {
  const show = { project_files: { view_left_out: true }, calls: [
    { call_id: "c1", kind: "do", agent: "chatgpt", abilities: { role: "builder", off: { files_write: "Codex 0.162.1's build check hasn't run yet" } } },
    { call_id: "c2", kind: "check", agent: "claude", abilities: { role: "judge", off: {} } },
    { call_id: "c3", kind: "stage", role: "build", agent: "cursor", abilities: { role: "builder", off: { files_write: "a later brief (Cursor's own safety check failed on 2026.10.22 and 2026.11.05)" } } },
    { call_id: "c4", kind: "do", agent: "claude", abilities: { role: "builder", off: { files_write: "file mode off" } } }] };
  const lines = builtInTextLines(show);
  assert.equal(lines.length, 3);
  assert.match(lines[0], /^ChatGPT: Built in text: Codex 0\.162\.1's build check hasn't run yet$/);
  assert.match(lines[1], /^Cursor: Built in text: /);
  assert.equal(lines[2], "Built in text: the project's files are past 100,000 characters for a file view");
  assert.deepEqual(builtInTextLines({ calls: [] }), []);
});

test("row 11: every slot select lists Cursor and the 'Cursor may fill … only' note is gone", () => {
  const preset = { name: "research-build", slots: [{ name: "research", default: "grok", allowed: ["claude", "chatgpt", "grok", "cursor"] },
    { name: "build", default: "claude", allowed: ["claude", "chatgpt", "grok", "cursor"] }] };
  const view = slotViews(preset, {}, { presets: [preset] });
  assert.equal(view.note, null);
  assert.ok(view.slots.every((s) => s.options.some((o) => o.agent === "cursor" && !o.disabled)));
});
