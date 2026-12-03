import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { effectScope, ref } from "vue";
import { workspaceDrafts, workspaceDraftKey } from "../src/features/novel/workspace/drafts";
import { emptyPlan, clone, type Workspace, type CachedDraft } from "../src/features/novel/workspace/types";
import { useWorkspace } from "../src/features/novel/workspace/useWorkspace";
import { asConditions, planReady } from "../src/features/novel/workspace/plan";
import { useWorkspaceFeedback } from "../src/features/novel/workspace/useWorkspaceFeedback";
import { useChapterWorkflow } from "../src/features/novel/workspace/useChapterWorkflow";

let values: Map<string, string>, scopes: ReturnType<typeof effectScope>[], fail: boolean;
beforeEach(() => {
  values = new Map(); scopes = []; fail = false;
  Object.defineProperty(globalThis, "window", { configurable: true, value: {
    addEventListener() {}, removeEventListener() {}, localStorage: {
      getItem: (k: string) => values.get(k) ?? null,
      setItem: (k: string, v: string) => { if (fail) throw new Error("quota"); values.set(k, v); },
    },
  } });
});
afterEach(() => scopes.forEach(scope => scope.stop()));
const cached = (): CachedDraft => ({ version: 2, base: "base", draft: { title: "章", body: "草稿", plan: emptyPlan() } });
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

function fixture(): Workspace {
  return { id: "p", owner_id: "owner", title: "作品", revision: 1, settings_revision: 0, origin: null,
    settings: { protagonist: "", worldview: "", outline: "", style: "", target_length: 1800 },
    chapters: ["a", "b"].map((id, i) => ({ id, title: id, chapter_order: i + 1, candidate_plan: null, selected_plan: null,
      candidate_plan_id: null, selected_plan_id: null, working_version_id: `${id}-v1`, accepted_version_id: null, acceptance_id: null,
      working_version: { id: `${id}-v1`, title: id, body: `saved ${id}`, plan_id: null, source: "manual", created_at: "now", origin_id: null },
      accepted_version: null, dependency_status: "current", plan_stale: false, fact_task: null })) };
}

function page(server = fixture()) {
  const source = { value: server }, owner = ref("owner");
  const api = { list: async () => [{ id: "p", title: "作品" }], legacy: async () => [], get: async () => clone(source.value),
    history: async () => ({ acceptances: [], plans: [], versions: [] }),
    update: async (_p: string, payload: any) => {
      assert.equal(payload.expected_revision, source.value.revision);
      source.value.title = payload.title; source.value.settings = clone(payload.settings);
      source.value.revision++; source.value.settings_revision++;
      return clone(source.value);
    },
    act: async (_p: string, c: string, action: string, payload: any) => {
      assert.equal(payload.expected_revision, source.value.revision);
      const chapter = source.value.chapters.find(ch => ch.id === c)!; source.value.revision++;
      if (action === "plans") { chapter.candidate_plan_id = "new-plan"; chapter.candidate_plan = { id: "new-plan", content: payload.content, revision: 1, origin_id: null }; }
      if (action === "plan-selection") { chapter.selected_plan_id = chapter.candidate_plan_id; chapter.selected_plan = clone(chapter.candidate_plan); }
      if (action === "versions") { chapter.working_version_id = "new-version"; chapter.working_version = { ...chapter.working_version!, id: "new-version", body: payload.body, title: payload.title }; }
      return clone(source.value);
    },
  };
  const scope = effectScope(); scopes.push(scope);
  const state = scope.run(() => useWorkspace(owner, (() => api) as any))!;
  return { state, source, owner, scope, api };
}

test("draft keys isolate owner, project and chapter without a session", () => {
  assert.notEqual(workspaceDraftKey("a:b", "p", "c"), workspaceDraftKey("a", "b:p", "c"));
  assert.notEqual(workspaceDraftKey("a", "p", "c"), workspaceDraftKey("b", "p", "c"));
});

test('late history from an earlier chapter cannot replace the selected chapter history', async () => {
  const p = page(); await tick();
  const old = deferred<{ acceptances: never[]; plans: never[]; versions: any[] }>();
  p.api.history = async (_project?: string, chapter?: string) => chapter === 'b' ? old.promise : { acceptances: [], plans: [], versions: [clone(p.source.value.chapters[0].working_version!)] };
  const earlier = p.state.selectChapter('b');
  await p.state.selectChapter('a');
  old.resolve({ acceptances: [], plans: [], versions: [clone(p.source.value.chapters[1].working_version!)] });
  await earlier;
  assert.equal(p.state.chapterId.value, 'a');
  assert.equal(p.state.history.value.versions[0].id, 'a-v1');
});

test('clearing owner clears every editor and ignores an outstanding history response', async () => {
  const p = page(); await tick();
  const old = deferred<{ acceptances: never[]; plans: never[]; versions: any[] }>();
  p.api.history = () => old.promise;
  const pending = p.state.selectChapter('b');
  p.state.draft.value.body = 'private unsaved body';
  p.state.settings.value.worldview = 'private settings';
  p.owner.value = '';
  assert.equal(p.state.project.value, null);
  assert.equal(p.state.draft.value.body, '');
  assert.equal(p.state.settings.value.worldview, '');
  assert.equal(p.state.busy.value, false);
  old.resolve({ acceptances: [], plans: [], versions: [clone(p.source.value.chapters[1].working_version!)] }); await pending;
  assert.deepEqual(p.state.history.value, { acceptances: [], plans: [], versions: [] });
  assert.equal(p.state.error.value, '');
});

test('late fact save cannot clear the next owner fact editing session', async () => {
  const server = fixture(); server.chapters[0].acceptance_id = 'accept';
  const p = page(server); await tick();
  const old = deferred<Workspace>(); p.api.act = () => old.promise;
  p.state.editFacts(); p.state.addFact();
  Object.assign(p.state.factDraft.value![0], { statement: '旧事实', evidence: '旧原文' });
  const pending = p.state.saveFacts();
  p.owner.value = 'new-owner'; await tick();
  p.state.editFacts(); p.state.addFact();
  Object.assign(p.state.factDraft.value![0], { statement: '新事实', evidence: '新原文' });
  old.resolve(clone(server)); await pending;
  assert.equal(p.state.factDraft.value![0].statement, '新事实');
  assert.equal(p.state.canLeave(), false);
});

test('late migration preview is discarded after owner changes', async () => {
  const p = page(); await tick();
  const old = deferred<any>(); Object.assign(p.api, { preview: () => old.promise });
  const pending = p.state.showPreview('old');
  p.owner.value = 'new-owner'; await tick();
  old.resolve({ project_id: 'old', chapters: [] }); await pending;
  assert.equal(p.state.preview.value, null); assert.deepEqual(p.state.choices.value, {});
  assert.equal(p.state.busy.value, false);
});

test('late migration completion cannot clear a new owner preview', async () => {
  const p = page(); await tick();
  const old = deferred<Workspace>();
  Object.assign(p.api, { preview: async (id: string) => ({ project_id: id, source_fingerprint: id, chapters: [] }), migrate: () => old.promise });
  await p.state.showPreview('old'); const pending = p.state.migrate();
  p.owner.value = 'new-owner'; await tick(); await p.state.showPreview('new');
  old.resolve(clone(p.source.value)); await pending;
  assert.equal(p.state.preview.value?.project_id, 'new');
});

test('successful migration remains successful when refreshing the legacy list fails', async () => {
  const p = page(); await tick(); let payload: any;
  Object.assign(p.api, {
    preview: async () => ({ project_id: 'old', source_fingerprint: 'fingerprint', chapters: [{ chapter_id: 'old-chapter' }] }),
    migrate: async (_id: string, input: unknown) => { payload = input; return clone(p.source.value); },
    legacy: async () => { throw Error('legacy list offline'); },
  });
  await p.state.showPreview('old'); await p.state.migrate();
  assert.deepEqual(payload, { fingerprint: 'fingerprint', choices: [{ chapter_id: 'old-chapter', plan_source: 'editor', adopt_current: false }] });
  assert.equal(p.state.preview.value, null); assert.equal(p.state.error.value, '');
  assert.match(p.state.notice.value, /已迁移/); assert.match(p.state.notice.value, /列表暂未刷新/);
});

test("facts can be added without a model snapshot; empty or unowned facts cannot be saved", async () => {
  const server = fixture(); server.chapters[0].acceptance_id = 'accept';
  server.chapters[0].accepted_version = clone(server.chapters[0].working_version);
  const p = page(server); await tick();
  const writes: any[] = [];
  const original = p.api.act;
  p.api.act = async (...args) => { writes.push(args[3]); return original(...args); };
  p.state.editFacts(); p.state.addFact();
  assert.equal(p.state.canLeave(), false);
  await p.state.saveFacts(); assert.equal(writes.length, 0);
  Object.assign(p.state.factDraft.value![0], { category: 'knowledge', statement: '她打算明天到访', evidence: '明天到访' });
  await p.state.saveFacts(); assert.equal(writes.length, 0);
  p.state.factDraft.value![0].subject = '林遥';
  await p.state.saveFacts();
  assert.equal(writes[0].acceptance_id, 'accept'); assert.equal(writes[0].expected_fact_id, null);
  assert.equal(writes[0].content.facts.length, 1); assert.equal(p.state.factDraft.value, null);
});

test("failed correction keeps added facts and the original snapshot reference", async () => {
  const server = fixture(); server.chapters[0].acceptance_id = 'accept';
  const p = page(server); await tick();
  p.state.model.activity.value.facts = [{ id: 'snapshot1', acceptance_id: 'accept', version_id: 'a-v1', stale: false, content: { facts: [] } }];
  p.state.editFacts(); p.state.addFact();
  Object.assign(p.state.factDraft.value![0], { statement: '已完成预约', evidence: '预约完成' });
  p.state.model.activity.value.facts[0].id = 'snapshot2';
  let submitted: any;
  p.api.act = async (_p, _c, _a, payload) => { submitted = payload; throw new Error('事实摘要已更新'); };
  await p.state.saveFacts();
  assert.equal(submitted.expected_fact_id, 'snapshot1');
  assert.equal(p.state.factDraft.value![0].statement, '已完成预约');
  assert.match(p.state.error.value, /已更新/);
});

test("legacy conversion preserves full statements and stable IDs without mutating the source", () => {
  const old = { ...emptyPlan(), completion_mode: undefined, goal: "推动调查", end_state: "核对日期；保留疑问。", requirements: [{ id: "original", text: "记录安排" }] };
  const next = asConditions(old);
  assert.equal(old.end_state, "核对日期；保留疑问。");
  assert.equal(next.end_state, ""); assert.equal(next.requirements[0].id, "original");
  assert.deepEqual(next.requirements.map(r => r.text), ["记录安排", "推动调查", "核对日期；保留疑问。"]);
  assert.deepEqual(asConditions(next), next); assert.equal(planReady(next), true);
  next.requirements[0].text = " "; assert.equal(planReady(next), false);
});

test("condition edits survive save, chapter switching and local recovery with IDs intact", async () => {
  const first = page(); await tick();
  const plan = first.state.draft.value.plan;
  plan.goal = "形成安排"; plan.requirements = [{ id: "arrange", text: "写下下次申请安排" }];
  await first.state.savePlan();
  assert.equal(first.source.value.chapters[0].candidate_plan!.content.completion_mode, "conditions");
  first.state.draft.value.plan.requirements[0].text = "确认下次申请安排";
  await first.state.selectChapter("b"); await first.state.selectChapter("a");
  assert.equal(first.state.draft.value.plan.requirements[0].text, "确认下次申请安排");
  first.scope.stop(); const reopened = page(first.source.value); await tick();
  assert.deepEqual(reopened.state.draft.value.plan.requirements, [{ id: "arrange", text: "确认下次申请安排" }]);
  assert.equal(reopened.state.draft.value.plan.end_state, "");
});

test("two tabs cannot silently replace one another's drafts", () => {
  const first = workspaceDrafts(), second = workspaceDrafts();
  first.load("key"); second.load("key"); first.save("key", cached());
  assert.throws(() => second.save("key", cached()), /另一页面/);
});

test("invalid local draft is retained instead of entering editor", () => {
  values.set("key", '{"version":2}');
  assert.throws(() => workspaceDrafts().load("key"), /不完整/);
  assert.equal(values.get("key"), '{"version":2}');
});

test("legacy local draft is offered independently and the old record remains", () => {
  const project = fixture(); project.origin = { project_id: "old", session_id: "session", chapter_map: { oldChapter: "a" } };
  const key = "campus.chapter-draft.v1:owner:session:old:oldChapter";
  const raw = JSON.stringify({ version: 1, draft: { title: "旧标题", body: "未保存正文", goal: "旧目标", scene_card: { ending_beat: "新结尾" } } });
  values.set(key, raw);
  const result = workspaceDrafts().legacy(project, project.chapters[0]);
  assert.equal(result?.body, "未保存正文"); assert.equal(result?.plan.end_state, "新结尾"); assert.equal(values.get(key), raw);
});

test("closing and reopening restores chapter fields and last chapter", async () => {
  const first = page(); await tick();
  await first.state.selectChapter("b");
  first.state.draft.value.body = "未保存第二章"; first.state.draft.value.plan.end_state = "约好了"; first.scope.stop();
  const reopened = page(); await tick();
  assert.equal(reopened.state.chapterId.value, "b"); assert.equal(reopened.state.draft.value.body, "未保存第二章");
  assert.equal(reopened.state.draft.value.plan.end_state, "约好了");
});

test("saving a plan retains unsaved prose, saving prose retains unsaved plan", async () => {
  const p = page(); await tick(); p.state.draft.value.plan.goal = "目标"; p.state.draft.value.body = "未保存正文";
  await p.state.savePlan(); assert.equal(p.state.draft.value.body, "未保存正文"); assert.equal(p.state.textDirty.value, true);
  p.state.draft.value.plan.end_state = "又修改了计划";
  await p.state.saveText(); assert.equal(p.state.draft.value.plan.end_state, "又修改了计划"); assert.equal(p.state.planDirty.value, true);
});

test("changed server baseline offers a choice instead of applying old local content", async () => {
  const first = page(); await tick(); first.state.draft.value.body = "本机版本"; first.scope.stop();
  const changed = fixture(); changed.chapters[0].working_version_id = "remote-new"; changed.chapters[0].working_version!.body = "服务端新稿";
  const next = page(changed); await tick(); assert.ok(next.state.pendingDraft.value); assert.equal(next.state.draft.value.body, "服务端新稿");
  next.state.chooseDraft(true); assert.equal(next.state.draft.value.body, "本机版本"); assert.equal(next.state.pendingDraft.value, null);
  assert.ok([...values.keys()].some(k => k.includes(":backup:")));
});

test("local persistence failure prevents chapter switching and preserves input", async () => {
  const p = page(); await tick(); fail = true; p.state.draft.value.body = "不能丢失";
  await p.state.selectChapter("b"); assert.equal(p.state.chapterId.value, "a"); assert.equal(p.state.draft.value.body, "不能丢失");
  assert.match(p.state.draftWarning.value, /暂存失败/); fail = false;
});

test("unsaved project settings prevent navigation without being discarded", async () => {
  const p = page(); await tick(); p.state.settings.value.worldview = "未保存世界观";
  assert.equal(p.state.canLeave(), false); await p.state.selectChapter("b"); assert.equal(p.state.chapterId.value, "a");
  p.state.discardSettings(); assert.equal(p.state.canLeave(), true);
});

test("a save response cannot overwrite another tab's newer local backup", async () => {
  const p = page(); await tick();
  p.state.draft.value.body = "本页尚未保存的正文";
  p.state.draft.value.plan.goal = "本页计划";
  const act = p.api.act; let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  p.api.act = async (...args) => { const result = await act(...args); await gate; return result; };
  const action = p.state.savePlan(); await tick();
  const key = workspaceDraftKey("owner", "p", "a");
  const other = JSON.parse(values.get(key)!); other.draft.body = "另一个页面的新草稿";
  const raw = JSON.stringify(other); values.set(key, raw); release(); await action;
  assert.equal(values.get(key), raw);
  assert.equal(p.state.draft.value.body, "本页尚未保存的正文");
  assert.ok(p.state.pendingDraft.value);
});

for (const order of ['settings-first', 'chapter-first']) {
  test(`independent saves preserve all three editors and revisions: ${order}`, async () => {
    const p = page(); await tick();
    p.state.projectTitle.value = '新作品名'; p.state.settings.value.worldview = '新世界规则';
    p.state.draft.value.plan.goal = '未完成的计划';
    p.state.draft.value.title = '新章名'; p.state.draft.value.body = '手写新正文';
    const feedback = useWorkspaceFeedback(p.state);
    assert.equal(feedback.value.saveSettings, ''); assert.equal(feedback.value.savePlan, ''); assert.equal(feedback.value.saveText, '');
    if (order === 'settings-first') {
      await p.state.saveSettings();
      assert.equal(p.state.planDirty.value, true); assert.equal(p.state.textDirty.value, true);
      assert.equal(p.state.draft.value.title, '新章名'); assert.equal(p.state.draft.value.body, '手写新正文');
      assert.equal(p.state.draft.value.plan.goal, '未完成的计划');
      await p.state.savePlan(); await p.state.saveText();
    } else {
      await p.state.savePlan(); await p.state.saveText();
      assert.equal(p.state.settingsDirty.value, true);
      assert.equal(p.state.projectTitle.value, '新作品名'); assert.equal(p.state.settings.value.worldview, '新世界规则');
      assert.equal(p.source.value.settings.worldview, '');
      await p.state.saveSettings();
    }
    assert.equal(p.state.error.value, ''); assert.equal(p.state.settingsDirty.value, false); assert.equal(p.state.dirty.value, false);
    assert.equal(p.source.value.chapters[0].candidate_plan!.content.goal, '未完成的计划');
    assert.equal(p.source.value.chapters[0].working_version!.body, '手写新正文');
    assert.equal(p.source.value.title, '新作品名');
    assert.equal(p.state.pendingDraft.value, null);
  });
}

test('failed independent writes retain every editor and identify the failed area', async () => {
  const p = page(); await tick();
  p.state.projectTitle.value = '未保存名称'; p.state.settings.value.worldview = '未保存设定';
  p.state.draft.value.plan.goal = '未保存计划'; p.state.draft.value.body = '未保存正文';
  const original = clone(p.state.draft.value);
  p.api.update = async () => { throw new Error('内容冲突'); };
  await p.state.saveSettings();
  assert.equal(p.state.operationArea.value, 'settings'); assert.match(p.state.error.value, /内容冲突/);
  p.api.act = async () => { throw new Error('网络中断'); };
  await p.state.savePlan();
  assert.equal(p.state.operationArea.value, 'plan'); assert.match(p.state.error.value, /网络中断/);
  await p.state.saveText(); assert.equal(p.state.operationArea.value, 'text');
  assert.deepEqual(p.state.draft.value, original);
  assert.equal(p.state.projectTitle.value, '未保存名称'); assert.equal(p.state.settings.value.worldview, '未保存设定');
  assert.equal(p.state.project.value!.revision, 1);
});

test('a successful write stays successful when history refresh fails', async () => {
  const p = page(); await tick(); p.state.draft.value.plan.goal = '成功保存';
  p.api.history = async () => { throw new Error('历史暂不可用'); };
  await p.state.savePlan();
  assert.equal(p.state.error.value, ''); assert.equal(p.state.planDirty.value, false);
  assert.match(p.state.notice.value, /已保存.*历史暂未刷新/);
});

test('plan feedback distinguishes saved incomplete drafts from unsaved and adopted plans', async () => {
  const p = page(); await tick(); const feedback = useWorkspaceFeedback(p.state);
  assert.match(feedback.value.planStatus, /尚未保存/);
  p.state.draft.value.plan.goal = '展示丛林'; await p.state.savePlan();
  assert.equal(feedback.value.planStatus, '计划草稿已保存。');
  assert.match(feedback.value.selectPlan, /至少一条完成条件/); assert.equal(feedback.value.savePlan, '');
  p.state.draft.value.plan.requirements.push({ id: 'r', text: '' });
  assert.match(feedback.value.missing.join(''), /第 1 条/);
  p.state.draft.value.plan.requirements[0].text = '发现城市成为丛林'; await p.state.savePlan();
  assert.equal(feedback.value.selectPlan, '');
  p.state.chapter.value!.selected_plan_id = p.state.chapter.value!.candidate_plan_id;
  assert.equal(feedback.value.planStatus, '计划已保存并采用。');
  assert.match(feedback.value.selectPlan, /无需重复采用/);
  p.state.chapter.value!.plan_stale = true;
  assert.match(feedback.value.selectPlan, /重新保存计划/);
});

test('feedback explains conflicting drafts, ongoing tasks, titles and prior chapters', async () => {
  const p = page(); await tick(); const feedback = useWorkspaceFeedback(p.state);
  p.state.pendingDraft.value = { draft: clone(p.state.draft.value), label: '冲突' };
  assert.match(feedback.value.savePlan, /选择.*草稿/); assert.match(feedback.value.saveSettings, /选择.*草稿/);
  p.state.pendingDraft.value = null;
  p.state.draft.value.title = '';
  assert.match(feedback.value.saveText, /章节标题/);
  p.state.draft.value.title = 'a';
  p.state.factDraft.value = [];
  assert.match(feedback.value.savePlan, /事实编辑/); assert.match(feedback.value.saveSettings, /事实编辑/);
  p.state.factDraft.value = null;
  p.state.model.submitting.value = true; assert.match(feedback.value.generate, /正在提交/);
  p.state.model.submitting.value = false;
  await p.state.selectChapter('b');
  assert.match(feedback.value.generate, /采用第 1 章/);
  assert.equal(feedback.value.savePlan, '');
});

test('settings save preserves the chapter draft across reopening without a spurious conflict', async () => {
  const p = page(); await tick();
  p.state.settings.value.worldview = '新规则'; p.state.draft.value.plan.goal = '本机计划'; p.state.draft.value.body = '本机正文';
  await p.state.saveSettings(); p.scope.stop();
  const reopened = page(p.source.value); await tick();
  assert.equal(reopened.state.pendingDraft.value, null);
  assert.equal(reopened.state.draft.value.plan.goal, '本机计划');
  assert.equal(reopened.state.draft.value.body, '本机正文');
  assert.equal(reopened.state.settings.value.worldview, '新规则');
});

test('saved draft feedback explains obsolete settings while still allowing resave', async () => {
  const p = page(); await tick(); const feedback = useWorkspaceFeedback(p.state);
  p.state.draft.value.plan.goal = '目标';
  p.state.draft.value.plan.requirements = [{ id: 'r', text: '条件' }]; await p.state.savePlan();
  p.state.chapter.value!.candidate_plan_stale = true;
  assert.match(feedback.value.planStatus, /已保存.*依据已变化/);
  assert.match(feedback.value.selectPlan, /核对后重新保存计划/);
  assert.equal(feedback.value.savePlan, '');
  p.state.chapter.value!.candidate_plan_stale = false;
  p.state.chapter.value!.selected_plan_id = p.state.chapter.value!.candidate_plan_id;
  p.state.chapter.value!.working_version_stale = true;
  assert.match(feedback.value.textStatus, /已保存.*依据已变化/);
  assert.match(feedback.value.review, /重新保存正文/);
  assert.match(feedback.value.adopt, /重新保存正文/);
  assert.equal(feedback.value.saveText, '');
});

test('chapter guidance follows saved plan, writing, review and explicit adoption without changing data', async () => {
  const server = fixture(); server.chapters[0].working_version = null; server.chapters[0].working_version_id = null;
  const p = page(server); await tick(); const flow = useChapterWorkflow(p.state);
  const original = clone(p.state.draft.value);
  assert.equal(flow.value.stage, 1); assert.equal(flow.value.target, 'plan');
  assert.deepEqual(p.state.draft.value, original);
  p.state.draft.value.plan.goal = '让读者感受震撼';
  p.state.draft.value.plan.requirements = [{ id: 'r', text: '主角发现丛林' }];
  await p.state.savePlan(); assert.match(flow.value.title, /等待采用/);
  await p.state.selectPlan(); assert.equal(flow.value.stage, 2);
  p.state.draft.value.body = '主角发现丛林。'; await p.state.saveText();
  assert.equal(flow.value.stage, 3);
  p.state.model.activity.value.tasks = [{ id: 'review-task', kind: 'review', status: 'succeeded', attempts: 1, error: {}, result: {}, events: [] }];
  p.state.model.activity.value.reviews = [{ id: 'report', version_id: p.state.chapter.value!.working_version_id!, plan_id: p.state.chapter.value!.selected_plan_id!, stale: false, content: { status: 'unavailable', checks: [] } }];
  assert.equal(flow.value.stage, 3); assert.match(flow.value.title, /待处理/);
  p.state.model.activity.value.reviews[0].content.status = 'passed';
  assert.equal(flow.value.stage, 4); assert.match(flow.value.title, /等待作者确认/);
  assert.equal(p.state.chapter.value!.accepted_version_id, null);
  p.state.chapter.value!.accepted_version_id = p.state.chapter.value!.working_version_id;
  assert.match(flow.value.title, /已采用/); assert.match(flow.value.description, /可选辅助/);
  p.state.draft.value.body += '继续修改'; assert.equal(flow.value.stage, 2);
  p.state.draft.value.plan.goal += '新意图'; assert.equal(flow.value.stage, 1);
});

test('guidance prioritizes conflicting drafts, facts, jobs and generated results', async () => {
  const p = page(); await tick(); const flow = useChapterWorkflow(p.state);
  p.state.model.activity.value.tasks = [{ id: 'review-task', kind: 'review', status: 'running', attempts: 1, error: {}, result: {}, events: [] }];
  assert.equal(flow.value.target, 'tasks'); assert.equal(flow.value.stage, 3);
  p.state.factDraft.value = []; assert.equal(flow.value.target, 'facts');
  p.state.pendingDraft.value = { draft: clone(p.state.draft.value), label: '差异' }; assert.equal(flow.value.target, 'draft');
  p.state.pendingDraft.value = null; p.state.factDraft.value = null;
  p.state.model.activity.value.tasks = [{ id: 'new', kind: 'generate', status: 'succeeded', attempts: 1, error: {}, result: { version_id: 'remote-new' }, events: [] }];
  p.state.model.activity.value.working_version_id = 'remote-new';
  const original = clone(p.state.draft.value);
  assert.match(flow.value.title, /尚未载入/); assert.deepEqual(p.state.draft.value, original);
});

test('guidance keeps manual adoption available and does not mistake a new candidate for an adopted plan', async () => {
  const p = page(); await tick(); const flow = useChapterWorkflow(p.state);
  assert.equal(flow.value.target, 'confirm'); assert.match(flow.value.title, /手写正文/);
  p.state.chapter.value!.accepted_version_id = p.state.chapter.value!.working_version_id;
  assert.match(flow.value.title, /已采用/);
  p.state.draft.value.plan.goal = '新计划'; p.state.draft.value.plan.requirements = [{ id: 'r', text: '新条件' }];
  await p.state.savePlan();
  assert.equal(flow.value.stage, 1); assert.match(flow.value.title, /等待采用/);
  await p.state.selectChapter('b');
  p.state.project.value!.chapters[0].dependency_status = 'stale';
  assert.match(flow.value.title, /第 1 章/);
});
