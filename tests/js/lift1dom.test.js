// Lift brief 1, row 11, on the page's real markup (pagedom): Settings → Commands and Playbooks draw from status, Remove asks
// first, a refusal shows the router's words; a typed /command becomes a pill and leaves the text; Esc takes the newest off.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { loadPage } from "./pagedom.js";

const read = (name) => JSON.parse(readFileSync(new URL(`../../demo/${name}`, import.meta.url), "utf8"));
const BASE = read("status.json");
const STATUS = { ...BASE,
  command_domains: { list: ["registry.npmjs.org", "pypi.org"], changes: [{ at: "2026-11-06T05:00:00+00:00", added: "pypi.org" }] },
  playbooks: { list: [{ name: "break-ui", command: "/break-ui", chars: 812, sha256: "ab".repeat(32), left_out: [], added_at: "2026-11-06T05:00:00+00:00" },
    { name: "animate", command: "/an", chars: 90, sha256: "cd".repeat(32), left_out: [], added_at: "2026-11-06T05:01:00+00:00" }], projects: {} } };

async function pageWith() {
  const page = await loadPage();
  page.resize(1280);
  Object.assign(page.state, { status: STATUS, project: null, chat: "garden", tasks: [], team: "route" });
  page.wire();
  // loadPage listens for keys itself and wire() adds the same handler again, so one Esc would act twice here; a real page
  // wires once (boot). Keep one, since this test counts what one Esc removes.
  page.doc.on.keydown = [...new Set(page.doc.on.keydown)];
  page.render();
  return page;
}

const openTab = async (page, key) => { await page.openSetup(null); page.state.settingsTab = key; page.render(); };

test("row 11: Settings → Commands lists each site; Remove asks before it runs; a refusal shows the router's words", async () => {
  const page = await pageWith();
  await openTab(page, "commands");
  assert.ok(page.el("commands-tab"), "the tab draws");
  assert.match(page.el("commands-state").textContent, /^Commands: /);
  const rows = page.el("commands-tab").querySelectorAll(".conn-tool-name").map((n) => n.textContent);
  assert.deepEqual(rows, ["registry.npmjs.org", "pypi.org"]);
  const remove = page.el("commands-tab").querySelectorAll("button").find((b) => b.textContent === "Remove");
  remove.click();
  assert.equal(page.state.commandsRemove, "registry.npmjs.org");
  assert.equal(page.posts.filter((p) => p.path === "/api/run").length, 0, "nothing ran yet");
  page.state.setFailure = { tab: "commands", message: "Refused: localhost: a site is a plain name. Nothing was written." };
  page.render();
  assert.equal(page.el("commands-failure").textContent, "Refused: localhost: a site is a plain name. Nothing was written.");
});

test("row 11: Settings → Playbooks lists each with its command; Add and Remove are there", async () => {
  const page = await pageWith();
  await openTab(page, "playbooks");
  const tab = page.el("playbooks-tab");
  assert.ok(tab);
  assert.equal(page.el("playbook-cmd-break-ui").getAttribute("value"), "/break-ui");
  assert.ok(page.el("playbooks-add"));
  assert.equal(tab.querySelectorAll("button").filter((b) => b.textContent === "Remove").length, 2);
});

test("row 11: a typed /command becomes a pill once a space follows, leaves the text; Esc takes the newest off", async () => {
  const page = await pageWith();
  const field = page.el("prompt");
  field.value = "Fix the header /break-ui ";
  field.fire("input", { target: field });
  assert.deepEqual(page.state.playbooks, ["break-ui"]);
  assert.equal(page.state.text, "Fix the header ");
  assert.equal(page.el("playbook-pills").hidden, false);
  assert.match(page.el("playbook-pills").textContent, /Playbook: break-ui/);
  field.value = page.state.text + "/an";
  field.fire("input", { target: field });
  assert.deepEqual(page.state.playbooks, ["break-ui"], "no space yet: still text");
  field.value = page.state.text + " ";
  field.fire("input", { target: field });
  assert.deepEqual(page.state.playbooks, ["break-ui", "animate"]);
  page.key("Escape", page.doc.body);
  assert.deepEqual(page.state.playbooks, ["break-ui"]);
});
