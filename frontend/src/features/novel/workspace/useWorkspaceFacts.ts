import { ref, type Ref } from "vue";
import { evidenceSpans, factReady, editEvidence, factExport } from "./facts";
import { clone, type Chapter, type FactDraft, type FactSnapshot } from "./types";
import type { ChapterActionPayloads } from './commands';

type Correction = ChapterActionPayloads['facts-correction'];
export function useWorkspaceFacts(options: {
  chapter: Ref<Chapter | null>; currentFacts: Ref<FactSnapshot | undefined>;
  blocked: () => boolean; error: Ref<string>;
  save: (payload: Correction) => Promise<boolean | undefined> | undefined;
  refresh: () => Promise<void>; download: (name: string, content: string, mime: string) => void;
}) {
  const { chapter, currentFacts, error, download } = options;
  const factDraft = ref<FactDraft[] | null>(null);
  let factEditBase: { acceptance_id: string; expected_fact_id: string | null } | null = null;
  const message = (e: unknown) => e instanceof Error ? e.message : String(e);
  function editFacts() {
    if (!chapter.value?.acceptance_id || chapter.value.dependency_status === 'stale' || options.blocked()) return;
    factEditBase = { acceptance_id: chapter.value.acceptance_id, expected_fact_id: currentFacts.value?.id || null };
    factDraft.value = clone(currentFacts.value?.content.facts || []);
  }
  function exportFacts() {
    if (!chapter.value || !currentFacts.value) return;
    try { download('章节事实与证据.json', JSON.stringify(factExport(chapter.value, currentFacts.value), null, 2), 'application/json'); }
    catch (e) { error.value = message(e); }
  }
  function addFact() {
    if (factDraft.value && factDraft.value.length < 100) factDraft.value.push({ category: 'event', subject: '', statement: '', evidence: '' });
  }
  function updateFactEvidence(index: number, span: number, text: string) {
    const fact = factDraft.value?.[index];
    if (fact) editEvidence(fact, span, text);
  }
  function addFactEvidence(index: number) {
    const fact = factDraft.value?.[index];
    if (fact && evidenceSpans(fact).length < 3) fact.evidence = [...evidenceSpans(fact), { text: '' }];
  }
  function removeFactEvidence(index: number, span: number) {
    const fact = factDraft.value?.[index];
    if (fact && evidenceSpans(fact).length > 1) fact.evidence = evidenceSpans(fact).filter((_, i) => i !== span);
  }
  async function saveFacts() {
    if (!factDraft.value || !chapter.value || !factEditBase || options.blocked()) return;
    if (!factDraft.value.every(factReady)) {
      error.value = '请填写每条事实及对应的正文原文；人物认知或打算需注明人物。'; return;
    }
    const editing = factDraft.value;
    const saved = await options.save({ ...factEditBase, content: { facts: clone(editing) } });
    // The coordinator reports success only for the still-current owner/view.
    if (saved && factDraft.value === editing) { resetFacts(); await options.refresh(); }
  }
  function resetFacts() { factDraft.value = null; factEditBase = null; }
  return { factDraft, editFacts, addFact, saveFacts, updateFactEvidence, addFactEvidence, removeFactEvidence, exportFacts, resetFacts };
}
