// The connector brief, row 8: the page's connector parts. The chip's states, the card's line (connectorLine), the Tools
// pill, the write panel's one bright Run, Settings → Connectors, the password field cleared at Save, and no command line
// that shows the key. Fake data; the page never calls a server itself.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { loadPage } from "./pagedom.js";
import * as app from "../../static/app.js";

const read = (name) => JSON.parse(readFileSync(new URL(`../../demo/${name}`, import.meta.url), "utf8"));
const STATUS = read("status.json");
const KEY = ["fake", "page", "key", "value", "0123456789"].join("-");
const CONNECTORS = { problem: null, list: [
  { name: "seed-prices", state: "ok", why: null, has_key: false, key_name: null, checked_at: "2026-11-06T18:00:00+00:00", drift: [],
    tools: [{ name: "execute", kind: "read", read_only: true, drifted: null, description: "Run code against the prices API." },
            { name: "search_docs", kind: "off", read_only: true, drifted: null, description: "Search the docs." }] },
  { name: "garden-posts", state: "drift", why: null, has_key: true, key_name: "GARDEN_KEY", checked_at: "2026-11-06T18:00:00+00:00",
    drift: ["description changed: inbox"], tools: [{ name: "schedulePostTool", kind: "auto", read_only: false, drifted: null, description: "" },
                                                    { name: "inbox", kind: "off", read_only: true, drifted: "description", description: "x" }] },
  { name: "closed-feed", state: "down", why: "HTTP 503", has_key: false, key_name: null, checked_at: null, drift: [],
    tools: [{ name: "feed", kind: "read", read_only: true, drifted: null, description: "" }] },
] };
const WITH = { ...STATUS, connectors: CONNECTORS };
const read1 = { k: 1, connector: "seed-prices", tool: "execute", kind: "read", state: "done", why: null, chars: 1009,
  fetched_at: "2026-11-06T18:02:00+00:00", data_file: "tasks/sr-x/connector-1.json", result_id: null, draft: null,
  args: { intent: "bitcoin now", code: "async function run(client){ return 1; }" } };
const read2 = { ...read1, k: 2, chars: 20398, data_file: "tasks/sr-x/connector-2.json" };
const refused = { ...read1, k: 3, tool: "search_docs", state: "refused", why: "search_docs isn't an allowed tool of seed-prices",
  chars: null, fetched_at: null, data_file: null };
const leftOut = { ...read1, k: 4, state: "left_out", why: "430,342 characters, past the 50,000 limit: left out whole", chars: 430342,
  fetched_at: null, data_file: null };

function task(extra = {}) {
  return { task_id: "sr-20261106-180200-ab12", n: 7, mode: "route", status: "done", outcome: "passed", waiting_on: null,
    agent: "claude", checker: "chatgpt", text: "bitcoin now", steps: { chain: [{ stage: null, role: "tools", agent: "claude" },
      { stage: null, role: "do", agent: "claude" }, { stage: null, role: "check", agent: "chatgpt" }], now: null },
    connectors: { names: ["seed-prices"], calls: [read1, read2, refused], risk: null }, ...extra };
}

// ---------- pure ----------

test("the chip lists the connectors status gives, each greyed with its state when down or with no tool allowed", () => {
  const view = app.connectorChipView({ team: "route", connectors: ["seed-prices"] }, WITH);
  assert.equal(view.shown, true);
  assert.equal(view.disabled, false);
  assert.equal(view.label, "Connector · seed-prices");
  const by = Object.fromEntries(view.items.map((i) => [i.name, i]));
  assert.equal(by["seed-prices"].picked, true);
  assert.equal(by["garden-posts"].disabled, false);  // its auto tool is allowed
  assert.equal(by["closed-feed"].why, "down: HTTP 503");
  const split = app.connectorChipView({ team: "split", connectors: ["seed-prices"] }, WITH);
  assert.equal(split.disabled, true);
  assert.match(split.why, /Route and the relay teams only/);
  assert.deepEqual(split.picked, []);
  assert.equal(app.connectorChipView({ team: "route" }, STATUS).shown, false);  // no connectors: no chip
});

test("a send carries the picks on Route and a relay team, never on Split or Plan", () => {
  const route = app.sendRequest({ team: "route", text: "x", connectors: ["seed-prices"] }, WITH);
  assert.deepEqual(route.connectors, ["seed-prices"]);
  assert.equal(app.sendRequest({ team: "split", text: "x", connectors: ["seed-prices"] }, WITH).connectors, undefined);
});

test("the card's line names the calls, tools, sizes and fetch time, and each refused or left-out call", () => {
  const line = app.connectorLine(task());
  assert.match(line, /^seed-prices: 2 calls · execute · 1,009 and 20,398 characters · fetched \d\d:\d\d; search_docs refused: search_docs isn't an allowed tool of seed-prices$/);
  assert.match(app.connectorLine(task({ connectors: { names: ["seed-prices"], calls: [leftOut] } })), /execute left out: 430,342 characters/);
  assert.equal(app.connectorLine(task({ connectors: { names: ["seed-prices"], calls: [] } })), "seed-prices: no calls planned");
  assert.equal(app.connectorLine({ connectors: null }), null);
});

test("the Tools pill comes first, done when no calls were planned", () => {
  const show = { calls: [{ call_id: "sr-x-tools", kind: "tools", agent: "claude", status: "done" },
    { call_id: "sr-x", kind: "do", agent: "claude", status: "done" }, { call_id: "sr-x-c1", kind: "check", agent: "chatgpt", status: "done", verdict: "PASS" }] };
  const pills = app.stepPills(task(), show);
  assert.equal(pills[0].text, "✓ Tools: execute · Claude");  // the owner's P: the tool it called; a refused line never was
  assert.equal(pills[0].state, "done");
  const none = task({ connectors: { names: ["seed-prices"], calls: [] } });
  assert.equal(app.stepPills(none, show)[0].text, "✓ Tools: none · Claude");
  const many = task({ connectors: { names: ["x"], calls: ["a", "b", "c"].map((tool, k) => ({ ...read1, k, tool })) } });
  assert.equal(app.toolsPillName(many), "Tools: a, b +1");
  const taken = { calls: [{ call_id: "sr-x-tools", kind: "tools", agent: "claude", status: "failed", reason_code: "plan_limit" },
    { call_id: "sr-x-tools-takeover", kind: "tools", agent: "chatgpt", status: "done" }] };
  assert.equal(app.stepPills(task({ status: "sent", outcome: null }), taken)[1].text, "✓ Tools: execute · ChatGPT");
  const running = app.stepPills(task({ status: "sent", outcome: null, connectors: { names: ["seed-prices"], calls: [] },
    steps: { ...task().steps, now: { kind: "tools", stage: null, role: null, agent: "claude" } } }), null);
  assert.equal(running[0].text, "Tools · Claude, running");
});

test("the connector lines stay on the card while it runs or a write waits, and fold into Details once it has ended", () => {
  assert.equal(app.connectorLive(task({ status: "sent", outcome: null })), true);
  assert.equal(app.connectorLive(task({ waiting_on: "connector_write", outcome: null })), true);
  assert.equal(app.connectorLive(task()), false);
});

test("a click write waits on the card with the exact call; Run is its one bright button", () => {
  const waiting = { k: 5, connector: "postiz", tool: "schedulePostTool", kind: "write", state: "waiting", why: null,
    args: { socialPost: [{ integrationId: "int-1", type: "draft" }] }, chars: null, fetched_at: null, data_file: null, result_id: null,
    draft: { account: "Garden Shop", time: "2026-11-07 18:00 UTC" } };
  const made = { ...waiting, k: 4, state: "made", result_id: "post-1" };
  const t = task({ waiting_on: "connector_write", outcome: null,
    connectors: { names: ["postiz"], calls: [made, waiting], risk: "Text from the connector data can land in a draft: read each one before you publish." } });
  const view = app.connectorWrites(t);
  assert.deepEqual(view.lines, ["Postiz draft made: Garden Shop, 7 Nov 18:00"]);
  assert.equal(view.panel[0].call, 'postiz schedulePostTool {"socialPost":[{"integrationId":"int-1","type":"draft"}]}');
  assert.deepEqual(view.panel[0].run, { action: "connectors_write", task_id: t.task_id, run: 5 });
  assert.match(view.risk, /read each one before you publish/);
  const main = app.cardMainAction(t);
  assert.deepEqual([main.key, main.label, main.from], ["run_write", "Run", "connector"]);
  assert.equal(app.needsYou(t), "Run or skip a draft");
});

test("Details holds one section per call in full: its header, its code and its data file", () => {
  const found = app.connectorDetails(task());
  assert.equal(found.length, 3);
  assert.match(found[0].head, /^seed-prices · execute · call 1 · done · 1,009 characters · fetched/);
  assert.equal(found[0].code, "async function run(client){ return 1; }");
  assert.equal(found[0].file, "tasks/sr-x/connector-1.json");
  assert.equal(found[2].why, "search_docs isn't an allowed tool of seed-prices");
});

test("the Settings row: lights by state, the kinds as a select, read off for a tool the server doesn't mark, auto read only", () => {
  const row = app.connectorsSetupRow(WITH);
  assert.deepEqual([row.tone, row.state], ["bad", "3 connectors"]);
  assert.equal(app.connectorsSetupRow(STATUS).state, "none added");
  const views = app.connectorsRowView(WITH);
  const posts = views.find((v) => v.name === "garden-posts");
  assert.equal(posts.tone, "warn");
  assert.equal(posts.tools[0].words, "auto · set in Terminal");
  assert.equal(posts.tools[1].drifted, "description");
  const execute = views[0].tools[0];
  assert.deepEqual(execute.options.map((o) => [o.value, o.selected, o.disabled]), [["read", true, false], ["write", false, false], ["off", false, false]]);
  const notMarked = app.connectorsRowView({ connectors: { list: [{ name: "x", tools: [{ name: "post", kind: "write", read_only: false }] }] } });
  assert.equal(notMarked[0].tools[0].options[0].disabled, true);
  assert.deepEqual(views[0].on.map((x) => x.name), ["execute"]);  // the owner's P: what runs, first; the rest folded
  assert.deepEqual(views[0].off.map((x) => x.name), ["search_docs"]);
  assert.deepEqual(posts.on.map((x) => x.name), ["schedulePostTool", "inbox"]);  // a drifted tool stays in view
});

// ---------- the page ----------

async function pageWith({ status = WITH, tasks = [], ...options } = {}) {
  const page = await loadPage(options);
  page.resize(1280);
  Object.assign(page.state, { status, project: null, chat: "garden", tasks, team: "route" });
  page.wire();
  page.render();
  return page;
}

test("the composer's chip opens its menu, picks a connector, and Esc closes the menu", async () => {
  const page = await pageWith();
  page.el("conn-btn").click();
  const menu = page.el("team").querySelector(".conn-menu");
  assert.ok(menu);
  menu.querySelectorAll(".team-item")[0].click();
  assert.deepEqual(page.state.connectors, ["seed-prices"]);
  page.key("Escape", page.doc.body);
  assert.ok(!page.el("team").querySelector(".conn-menu"));
});

test("Settings → Connectors: Add sends the key on stdin only, the field clears at Save, and Remove asks first", async () => {
  const page = await pageWith({ answers: { "/api/status": WITH,
    "/api/runs": { runs: [{ id: "run-1", running: false, exit: 0, envelope: { exit: 0, message: "Added seed-notes." } }] } } });
  page.state.view = "settings";
  page.state.settingsTab = "connectors";
  page.render();
  const set = (id, value) => { const el = page.el(id); el.value = value; el.fire("input"); };
  set("conn-url", "https://mcp.example.test/mcp");
  set("conn-name", "seed-notes");
  set("conn-key-name", "SEED_KEY");
  page.el("conn-key").value = KEY;
  page.el("conn-save").click();
  await page.settle();
  const run = page.posts.find((p) => p.path === "/api/run");
  assert.equal(run.body.action, "connectors_add");
  assert.equal(run.body.key, KEY);  // the server hands it to the command's stdin, never its argv (tests/test_page_connectors.py)
  assert.equal(page.el("conn-key") ? page.el("conn-key").value : "", "");
  assert.equal(page.el("stream").textContent.includes(KEY), false);  // no command line or text shows it
  page.el("conn-remove-seed-prices").click();
  assert.ok(page.el("conn-remove-yes-seed-prices"));
});
