// Lift brief 3: the page's pure functions (row 2's Raw stream line; row 6's Sub-agents row, Details line and tooltip).
import { test } from "node:test";
import assert from "node:assert/strict";
import { callStreamLines, callSubagentLines, rescueOffers, stateWords, stepPills, subagentsRowView, taskSummary }
  from "../../static/app.js";

const SHOW = { calls: [
  { call_id: "c1", kind: "do", agent: "chatgpt", status: "done", order: 1,
    commands: { ran: 3, failed: 0, file: "tasks/sr-1/01-commands-chatgpt.txt" },
    served: { asked: "gpt-6.1-sol", model: null, stream: "tasks/sr-1/01-stream-chatgpt.ndjson" } },
  { call_id: "c2", kind: "check", agent: "claude", status: "done", order: 2, served: { asked: "sonnet" } },
  { call_id: "c3", kind: "fix", agent: "chatgpt", status: "failed", order: 3, served: null },
] };

test("row 2: Details lists ChatGPT's raw stream under its call, opening the file", () => {
  assert.deepEqual(callStreamLines(SHOW), [{ who: "do · ChatGPT", line: "Raw stream", file: "tasks/sr-1/01-stream-chatgpt.ndjson" }]);
  assert.deepEqual(callStreamLines({ calls: [] }), []);
  assert.deepEqual(callStreamLines(null), []);
});

// ---------- row 6: Settings -> Sub-agents ----------

const READY = { subagents: { setting: "off", max: 3, ready: true, why: null } };

test("row 6: the row's switch, its lines and the limit box", () => {
  const off = subagentsRowView(READY, null);
  assert.equal(off.on, false);
  assert.equal(off.switchLabel, "Off");
  assert.equal(off.to, "on");
  assert.equal(off.line, "Builders may start helpers that work side by side. Can be faster on big jobs; uses more of your plan. Checks never use them.");
  assert.equal(off.only, "Claude only for now");
  assert.equal(off.maxLabel, "Most per call");
  assert.equal(off.typed, "3");
  assert.equal(off.canSave, false);
  assert.equal(off.warning, "A big number can spend a lot of your plan.");
  assert.equal(off.why, null);
  const on = subagentsRowView({ subagents: { ...READY.subagents, setting: "on" } }, "5");
  assert.equal(on.switchLabel, "On");
  assert.equal(on.to, "off");
  assert.equal(on.canSave, true);
  assert.deepEqual(on.saveRequest, { action: "subagents_switch", max: 5 });
  assert.deepEqual(on.switchRequest, { action: "subagents_switch", to: "off" });
  for (const bad of ["0", "-1", "two", "2.5", ""]) assert.equal(subagentsRowView(READY, bad).canSave, false, bad);
  assert.equal(subagentsRowView(READY, "9999").canSave, true);
});

test("row 6: with Claude's check failed the row says why and the switch still works", () => {
  const failed = subagentsRowView({ subagents: { setting: "on", max: 3, ready: false,
    why: "Claude Code 2.1.319's sub-agent check failed" } }, null);
  assert.equal(failed.why, "Claude Code 2.1.319's sub-agent check failed: builders run without them");
  assert.equal(failed.switchDisabled, false);
  assert.equal(subagentsRowView(null, null).switchDisabled, true);  // before status loads
  assert.equal(subagentsRowView(READY, null, { running: true }).switchDisabled, true);
});

// ---------- row 6: Details and the pill ----------

const HELPED = { calls: [
  { call_id: "c1", kind: "do", agent: "claude", status: "done", order: 1, subagents: { used: 3, max: 3, refused: 0 },
    commands: { ran: 14, failed: 0, file: "f" } },
  { call_id: "c2", kind: "check", agent: "chatgpt", status: "done", order: 2, subagents: null },
  { call_id: "c3", kind: "fix", agent: "claude", status: "failed", order: 3, subagents: { used: 1, max: 1, refused: 1 } },
  { call_id: "c4", kind: "fix", agent: "claude", status: "done", order: 4, subagents: { used: 0, max: 3, refused: 0 } },
] };

test("row 6: Details says how many each builder call had, and a stop at the limit", () => {
  assert.deepEqual(callSubagentLines(HELPED), [
    "do · Claude: Sub-agents: 3 of 3",
    "fix · Claude: Sub-agents: stopped at the limit (2 of 1)",
    "fix · Claude: Sub-agents: 0 of 3",
  ]);
  assert.deepEqual(callSubagentLines({ calls: [{ call_id: "x", kind: "do", agent: "claude", subagents: null }] }), []);
});

test("row 6: the step pill's tooltip names them beside the commands", () => {
  const task = { task_id: "sr-1", mode: "route", agent: "claude", checker: "chatgpt", outcome: "passed",
    steps: { chain: null, now: null } };
  const show = { calls: [HELPED.calls[0], HELPED.calls[1]] };
  const pills = stepPills(task, show);
  assert.equal(pills[0].title, "14 commands · 3 sub-agents");
  const none = stepPills(task, { calls: [{ ...HELPED.calls[0], commands: null, subagents: { used: 0, max: 3, refused: 0 } }] });
  assert.equal(none[0].title, undefined);
});

test("row 6: a limit stop reads as a stop with Resume by the same agent", () => {
  const task = { task_id: "sr-1", mode: "route", agent: "claude", outcome: "subagent_limit",
    result: "Stopped: 4 sub-agents, your limit is 3", resume: { ok: true, agent: "claude", substitute: "claude" } };
  assert.equal(stateWords(task), "stopped: 4 sub-agents, your limit is 3");
  assert.equal(taskSummary(task).tone, "bad");
  assert.equal(taskSummary(task).state, "stopped: 4 sub-agents, your limit is 3");
  const offer = rescueOffers(task).find((o) => o.key === "resume");
  assert.equal(offer.label, "Resume: Claude again");
});
