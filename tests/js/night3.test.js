// MCP brief 3, row 12 (the owner's answer 4): a night run's card, small. The Fixes list (tier 3 first), one "Land up
// to before step k" item per tier-3 fix in the ⋯ menu, never the bright button, and Land run's confirm opening with the
// tier-3 count. Every value here is invented (the garden theme).
import { test } from "node:test";
import assert from "node:assert/strict";
import { beforeStepItems, cardMainAction, cardMenuItems, confirmWords, nightFixes, tier3Landing } from "../../static/app.js";

const RUN_ID = "sr-20261117-230000-a001";
const FIX3 = {
  step: 3, attempt: 1, tier: 3, state: "passed", verdict: "PASS", calls: 1, task: 44,
  why: ["step 3's done-when changed"], reason: "The done-when asked for <b>a date</b> the spec never gives.",
  files: [{ path: "tests/test_mulch.py", kind: "test", plus: 2, minus: 1 }],
  words: [{ step: 3, field: "done_when", before: "test_note passes with a date", after: "test_note passes" }], tests: null,
  diff: ["-        self.assertEqual(note.date, '2026-11-17')", "+        self.assertIsNone(note.date)"], diff_more: 0,
  before_step: { k: 3, steps: [1, 2], lands: [1, 2], of: 4, files: 3, plus: 40, minus: 2, snapshot: "step-3-1-start" },
};
const FIX2 = { step: 2, attempt: 1, tier: 2, state: "passed", verdict: "PASS", calls: 1, task: 43, why: ["whitespace only"],
  reason: "A tab where the file uses spaces.", files: [{ path: "tests/test_mulch.py", kind: "test", plus: 1, minus: 1 }],
  words: [], tests: null, diff: [], diff_more: 0 };
const FIX1 = { step: 1, attempt: 1, tier: 1, state: "passed", verdict: "PASS", calls: 1, task: 42, why: [],
  reason: "An off-by-one in the bed count.", files: [{ path: "mulch.py", kind: "code", plus: 1, minus: 1 }], words: [],
  tests: null, diff: [], diff_more: 0 };

function run(state = "finished", fixes = [FIX3, FIX2, FIX1]) {
  return {
    task_id: RUN_ID, n: 51, mode: "auto", project: "mulch-notes", status: "done", waiting_on: state === "finished" ? "land" : "auto",
    project_files: { mode: "on", state: state === "finished" ? "waiting" : "none", copy: true, branch: "main", changed: [] },
    auto: { state, steps: [{ k: 1, state: "done", outcome: "passed" }, { k: 2, state: "done", outcome: "passed" },
      { k: 3, state: "done", outcome: "fixed" }, { k: 4, state: "done", outcome: "passed" }],
    used: 9, budget: 14, stop: null,
    recap: { fixes, tier3: fixes.filter((f) => f.tier === 3).length, steps: [], yardstick: fixes.filter((f) => f.tier === 2) } },
  };
}

test("the Fixes list is tier 3 first, then 2, then 1, each with its step, files, size and the check", () => {
  const found = nightFixes(run("finished", [FIX1, FIX2, FIX3]));
  assert.deepEqual(found.map((f) => [f.step, f.tier]), [[3, 3], [2, 2], [1, 1]]);
  assert.equal(found[0].head, "Step 3 · tier 3 · 1 file, +2 −1 · check pass");
  assert.deepEqual(found[0].words, [{ step: 3, field: "done when", before: "test_note passes with a date", after: "test_note passes" }]);
  assert.equal(found[0].reason, FIX3.reason);  // data: the DOM draws it with textContent, never as markup
  assert.equal(found[0].diff.length, 2);
});

test("a run with no night, or no fixes, has no Fixes list and no before-step item", () => {
  const plain = { ...run(), auto: { ...run().auto, recap: null } };
  assert.deepEqual(nightFixes(plain), []);
  assert.deepEqual(beforeStepItems(plain), []);
  assert.deepEqual(nightFixes(run("finished", [])), []);
  assert.deepEqual(beforeStepItems(run("finished", [FIX2, FIX1])), []);  // no tier-3 fix, no item
  assert.deepEqual(nightFixes(null), []);
});

test("one Land up to before step k item per tier-3 fix, in the ⋯ menu, its request the router's land with before_step", () => {
  const items = beforeStepItems(run());
  assert.equal(items.length, 1);
  assert.equal(items[0].label, "Land up to before step 3 · 3 files, +40 −2");
  assert.deepEqual(items[0].request, { action: "land", task_id: RUN_ID, before_step: 3 });
  assert.equal(items[0].confirm, true);  // it asks first, as Land run does
  const menu = cardMenuItems(run());
  assert.ok(menu.some((m) => m.key === "before-step-3"));
});

test("a before-step item is offered only on a stopped or finished run, and never twice for one step", () => {
  assert.deepEqual(beforeStepItems(run("running")), []);
  const twice = run("stopped", [FIX3, { ...FIX3, attempt: 2 }]);
  assert.equal(beforeStepItems(twice).length, 1);
  const noFacts = run("finished", [{ ...FIX3, before_step: null }]);
  assert.deepEqual(beforeStepItems(noFacts), []);  // the router said it can't land up to there
});

test("Land run stays the one bright button: a before-step item never is", () => {
  const main = cardMainAction(run());
  assert.equal(main.key, "land");
  assert.equal(main.label, "Land run");
  assert.ok(!main.request.before_step);
});

test("Land run's confirm opens with the tier-3 count; up to before step k counts only the fixes that land", () => {
  const task = run();
  assert.equal(confirmWords(task, { action: "land", task_id: RUN_ID }),
    "Includes 1 tier-3 fix: see Fixes. Land run #51? The whole run lands on main as one commit.");
  assert.equal(confirmWords(task, { action: "land", task_id: RUN_ID, before_step: 3 }),
    "Land run #51 up to before step 3? Steps 1 to 2 land on main as one commit; step 3 on stays open.");
  assert.equal(tier3Landing(task, 4), 1);
  assert.equal(confirmWords(run("finished", [FIX2]), { action: "land", task_id: RUN_ID }),
    "Land run #51? The whole run lands on main as one commit.");
  const two = run("finished", [FIX3, { ...FIX3, step: 4 }]);
  assert.match(confirmWords(two, { action: "land", task_id: RUN_ID }), /^Includes 2 tier-3 fixes: see Fixes\./);
});
