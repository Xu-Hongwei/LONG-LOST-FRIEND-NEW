import { test } from "node:test";
import assert from "node:assert/strict";
import { evidenceSpans, editEvidence, factReady, factExport, prepareFactMerge, replaceMergedFacts } from "../src/features/novel/workspace/facts";
import { effectScope, ref, nextTick } from 'vue';
import { useFactEditor } from '../src/features/novel/workspace/useFactEditor';
import type { Chapter, Fact, FactSnapshot } from "../src/features/novel/workspace/types";

test("legacy single quotes remain readable while edits invalidate only changed offsets", () => {
  const fact: Fact = { category: "event", subject: "", statement: "修补完成", evidence: "裂缝修好了。" };
  assert.equal(evidenceSpans(fact)[0].text, "裂缝修好了。");
  fact.evidence = [{ text: "编号M-42。", start: 0, end: 7 }, { text: "裂缝修好了。", start: 12, end: 19 }];
  editEvidence(fact, 0, "编号M-42。");
  assert.equal(evidenceSpans(fact)[0].start, 0);
  editEvidence(fact, 1, "裂缝已补好。");
  assert.deepEqual(evidenceSpans(fact)[1], { text: "裂缝已补好。" });
  assert.equal(evidenceSpans(fact)[0].start, 0);
});

const event = (statement: string, quote: string, start = 0): Fact => ({ category: 'event', subject: '林岚', statement,
  evidence: [{ text: quote, start, end: start + quote.length }] });

test('merge retains source spans without truncation, combines only exact duplicate references and does not invent a statement', () => {
  const a = event('填写登记', '填写了登记表。'), b = event('完成登记', '盖章完成。', 30);
  b.evidence = [...evidenceSpans(a), ...evidenceSpans(b), { text: '填写了登记表。', start: 70, end: 77 }, { text: '领到阅览证。', start: 90, end: 97 }];
  const before = JSON.stringify([a, b]);
  const draft = prepareFactMerge([a, b]);
  assert.equal(draft.statement, ''); assert.equal(evidenceSpans(draft).length, 4);
  draft.statement = '林岚完成登记并领取阅览证。';
  assert.equal(factReady(draft), false);
  assert.throws(() => replaceMergedFacts([a, b], [0, 1], draft), /一至三段/);
  assert.equal(JSON.stringify([a, b]), before);
  draft.evidence = evidenceSpans(draft).filter((_, i) => i !== 2);
  const tail = event('未相关事件', '原文。');
  const result = replaceMergedFacts([a, tail, b], [2, 0], draft);
  assert.deepEqual(result.map(f => f.statement), [draft.statement, tail.statement]);
  assert.deepEqual(evidenceSpans(result[0]).map(s => s.start), [0, 30, 90]);
  editEvidence(result[0], 0, '填写登记表。');
  assert.equal(evidenceSpans(result[0])[0].start, undefined);
  assert.equal(JSON.stringify([a, b]), before);
});

test('mixed knowledge and action or different characters require explicit attribution, rather than promoting intent to fact', () => {
  const a = event('打算申请', '打算申请。'); a.category = 'knowledge';
  const b = event('已递交申请', '已递交。'); b.subject = '周衡';
  const draft = prepareFactMerge([a, b]);
  assert.equal(draft.category, ''); assert.equal(draft.subject, ''); assert.equal(factReady(draft), false);
  draft.category = 'knowledge'; draft.statement = '打算申请';
  assert.equal(factReady(draft), false);
  draft.subject = '林岚'; assert.equal(factReady(draft), true);
});

test('continuous quote input updates the saved draft immediately while undo restores the entire field edit', () => {
  const scope = effectScope();
  try {
    const original = event('登记完成', '原始原文。', 8);
    const facts = ref([structuredClone(original)]);
    const e = scope.run(() => useFactEditor(facts, ref(false)))!;
    for (const text of ['改', '修改', '修改引文']) e.quote(0, 0, text);
    assert.deepEqual(facts.value[0].evidence, [{ text: '修改引文' }]);
    assert.equal(e.undoStack.value.length, 1);
    e.endEdit(); e.update(0, f => f.subject = '周衡', 'subject:0');
    e.undo(); assert.equal(facts.value[0].subject, '林岚');
    assert.equal(evidenceSpans(facts.value[0])[0].text, '修改引文');
    e.undo(); assert.deepEqual(facts.value[0], original);
  } finally { scope.stop(); }
});

test('editing session supports cancelling merge, undoing merge/removal, hidden-row isolation and disabled writes', async () => {
  const scope = effectScope();
  try {
    const original = [event('登记填写', '登记表。'), event('登记完成', '登记完成。', 10), event('申请', '申请。', 20)];
    const facts = ref(structuredClone(original)), disabled = ref(false);
    const e = scope.run(() => useFactEditor(facts, disabled))!;
    e.select(0, true); e.select(1, true); e.startMerge(); e.mergeDraft.value!.statement = '完成登记';
    e.cancelMerge(); assert.deepEqual(facts.value, original);
    e.startMerge(); e.mergeDraft.value!.statement = '完成登记'; e.applyMerge();
    assert.equal(facts.value.length, 2); assert.equal(e.selected.value.length, 0);
    e.undo(); assert.deepEqual(facts.value, original);
    e.select(2, true); e.query.value = '登记'; await nextTick();
    assert.deepEqual(e.selected.value, []);
    e.selectVisible(); e.remove(); assert.deepEqual(facts.value, [original[2]]);
    e.undo(); assert.deepEqual(facts.value, original);
    disabled.value = true; e.remove([0]); e.update(0, f => f.statement = 'changed'); e.undo();
    assert.deepEqual(facts.value, original);
    disabled.value = false; e.quote(0, 0, '修改的引文。'); assert.equal(evidenceSpans(facts.value[0])[0].start, undefined);
    e.undo(); assert.deepEqual(facts.value, original);
  } finally { scope.stop(); }
});

test("every fact quote must be filled and knowledge must remain attributed", () => {
  const fact: Fact = { category: "knowledge", subject: "秦禾", statement: "怀疑运输损坏", evidence: [{ text: "她怀疑运输损坏。" }] };
  assert.equal(factReady(fact), true);
  fact.evidence.push({ text: " " }); assert.equal(factReady(fact), false);
  fact.evidence.pop(); fact.subject = ""; assert.equal(factReady(fact), false);
  fact.subject = "秦禾"; fact.evidence = []; assert.equal(factReady(fact), false);
});

test("fact export preserves separate source spans and candidate status with adopted body", () => {
  const chapter = { id: "c", acceptance_id: "a", accepted_version: { id: "v", title: "修复", body: "采用正文" }, working_version: { body: "未采用草稿" } } as Chapter;
  const snapshot: FactSnapshot = { id: "f", acceptance_id: "a", version_id: "v", stale: false,
    content: { facts: [{ category: "event", subject: "", statement: "完成", evidence: [{ text: "第一段", start: 0, end: 3 }, { text: "第三段", start: 8, end: 11 }] }] } };
  const exported = factExport(chapter, snapshot);
  assert.equal(exported.source.body, "采用正文");
  assert.equal(exported.snapshot.confirmation_status, "candidate");
  assert.deepEqual(exported.snapshot.content.facts[0].evidence, snapshot.content.facts[0].evidence);
  snapshot.confirmation_status = "confirmed";
  assert.equal(factExport(chapter, snapshot).snapshot.confirmation_status, "confirmed");
  assert.equal(exported.snapshot.confirmation_status, "candidate");
  for (const mismatch of [{ stale: true }, { version_id: "old" }, { acceptance_id: "old" }]) {
    assert.throws(() => factExport(chapter, { ...snapshot, ...mismatch }), /不一致/);
  }
});
