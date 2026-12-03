import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { effectScope, ref } from "vue";
import { useWorkspaceActivity } from "../src/features/novel/workspace/useWorkspaceActivity";
import type { Activity, Chapter, Workspace } from "../src/features/novel/workspace/types";

const scopes: ReturnType<typeof effectScope>[] = [];
afterEach(() => { scopes.splice(0).forEach(s => s.stop()); });
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const empty = (): Activity => ({ tasks: [], reviews: [], facts: [] });
function setup(blocked = () => false) {
  const owner = ref("owner"), project = ref({ id: "p", revision: 3 } as Workspace);
  const chapter = ref({ id: "c", working_version_id: "v", selected_plan_id: "plan", acceptance_id: "accept" } as Chapter);
  let calls = 0, reads = 0;
  const remote = ref(empty());
  const api = { activity: async () => { reads++; return remote.value; },
    task: async () => { calls++; }, cancel: async () => {} };
  const scope = effectScope(); scopes.push(scope);
  const state = scope.run(() => useWorkspaceActivity(owner, project, chapter, blocked, (() => api) as any))!;
  return { state, api, remote, chapter, owner, scope, calls: () => calls, reads: () => reads };
}

test("polling late generation never changes editor heads or starts another model request", async () => {
  const p = setup(); await tick();
  p.remote.value.tasks.push({ id: "t", kind: "generate", status: "succeeded", result: { version_id: "new" }, error: {}, events: [], attempts: 1 });
  p.remote.value.working_version_id = "new";
  await p.state.refreshActivity();
  assert.equal(p.chapter.value.working_version_id, "v"); assert.equal(p.state.hasNewText.value, true);
  assert.equal(p.calls(), 0);
  p.remote.value.working_version_id = "later-manual";
  await p.state.refreshActivity(); assert.equal(p.state.hasNewText.value, false);
});

test("unsaved input blocks model operations and refresh does not resubmit", async () => {
  const p = setup(() => true); await tick();
  await p.state.startTask("generate"); assert.equal(p.calls(), 0);
  const reopened = setup(); await tick(); assert.equal(reopened.calls(), 0);
});

test('each task sends its matching revision, request key and review parameters', async () => {
  const p = setup(); await tick();
  const sent: any[][] = [];
  p.api.task = async (...args: any[]) => { sent.push(args); };
  p.remote.value.reviews = [{ id: 'review', version_id: 'v', plan_id: 'plan', stale: false, content: { status: 'passed', checks: [] } }];
  p.remote.value.tasks = [{ id: 't', kind: 'review', status: 'succeeded', attempts: 1, result: {}, error: {}, events: [] }];
  await p.state.refreshActivity();
  p.state.instruction.value = '保留手写开头';
  for (const kind of ['generate', 'review', 'revise', 'facts'] as const) await p.state.startTask(kind);
  assert.deepEqual(sent.map(c => c[2]), ['model-tasks/generate', 'model-tasks/review', 'model-tasks/revise', 'fact-tasks']);
  assert.equal(new Set(sent.slice(0, 3).map(c => c[3].request_key)).size, 3);
  assert.deepEqual(sent[3][3], { expected_revision: 3 });
  assert.equal(sent[0][3].instruction, ''); assert.equal(sent[1][3].review_id, null);
  assert.equal(sent[2][3].instruction, '保留手写开头'); assert.equal(sent[2][3].review_id, 'review');
  assert.ok(sent.every(c => c[0] === 'p' && c[1] === 'c' && c[3].expected_revision === 3));
});

test("failed latest check never exposes an older passing report as current", async () => {
  const p = setup(); await tick();
  p.remote.value.reviews.push({ id: "r", version_id: "v", plan_id: "plan", stale: false, content: { status: "passed", checks: [] } });
  p.remote.value.tasks.push({ id: "t", kind: "review", status: "failed", result: {}, error: {}, events: [], attempts: 1 });
  await p.state.refreshActivity(); assert.equal(p.state.currentReview.value, undefined);
  await p.state.startTask("revise"); assert.equal(p.calls(), 0);
});

test("changing chapter or owner ignores a pending status response", async () => {
  const p = setup(); await tick();
  let release!: (value: Activity) => void;
  p.api.activity = () => new Promise(resolve => { release = resolve; });
  const reading = p.state.refreshActivity();
  p.owner.value = "other"; await tick();
  release({ tasks: [{ id: "private", kind: "review", status: "succeeded", result: {}, error: {}, events: [], attempts: 1 }], reviews: [], facts: [] });
  await reading; assert.deepEqual(p.state.activity.value.tasks, []);
});

test("stale facts and report version mismatches are not used by current panels", async () => {
  const p = setup(); await tick();
  p.remote.value.facts = [{ id: "f", acceptance_id: "older", version_id: "v", stale: false, content: { facts: [] } }];
  p.remote.value.reviews = [{ id: "r", version_id: "older", plan_id: "plan", stale: false, content: { status: "passed", checks: [] } }];
  p.remote.value.tasks = [{ id: "t", kind: "review", status: "succeeded", result: {}, error: {}, events: [], attempts: 1 }];
  await p.state.refreshActivity(); assert.equal(p.state.currentFacts.value, undefined); assert.equal(p.state.currentReview.value, undefined);
});
