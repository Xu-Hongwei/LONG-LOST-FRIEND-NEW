import { computed, ref, watch, type Ref } from 'vue';
import { clone, type FactDraft } from './types';
import { editEvidence, evidenceSpans, factReady, prepareFactMerge, replaceMergedFacts } from './facts';

export function useFactEditor(facts: Ref<FactDraft[]>, disabled: Ref<boolean>) {
  const query = ref(''), category = ref(''), selected = ref<number[]>([]);
  const undoStack = ref<FactDraft[][]>([]), notice = ref('');
  let editingGroup = '';
  const mergeDraft = ref<FactDraft | null>(null), mergeIndices = ref<number[]>([]), keepEvidence = ref<boolean[]>([]);
  const visible = computed(() => facts.value.map((fact, index) => ({ fact, index })).filter(({ fact }) =>
    (!category.value || fact.category === category.value) && (!query.value.trim() || `${fact.subject} ${fact.statement}`.includes(query.value.trim()))));
  const proposed = computed(() => mergeDraft.value ? { ...mergeDraft.value, evidence: evidenceSpans(mergeDraft.value).filter((_, i) => keepEvidence.value[i]) } : null);
  const canMerge = computed(() => !!proposed.value && factReady(proposed.value));
  const blocked = () => disabled.value || !!mergeDraft.value;
  const endEdit = () => { editingGroup = ''; };
  watch([query, category], () => { selected.value = []; endEdit(); });
  function commit(next: FactDraft[], message: string, group = '') {
    if (!group || editingGroup !== group) {
      undoStack.value.push(clone(facts.value));
      if (undoStack.value.length > 10) undoStack.value.shift();
    }
    editingGroup = group;
    facts.value = next; selected.value = []; notice.value = message;
  }
  function select(index: number, checked: boolean) {
    if (blocked() || !visible.value.some(row => row.index === index)) return;
    endEdit();
    selected.value = checked ? [...new Set([...selected.value, index])] : selected.value.filter(i => i !== index);
  }
  function selectVisible() { if (!blocked()) selected.value = visible.value.map(row => row.index); }
  function remove(indices = selected.value) {
    if (blocked() || !indices.length) return;
    const chosen = new Set(indices);
    commit(facts.value.filter((_, i) => !chosen.has(i)).map(clone), '已从本次确认列表移除，可撤销；原始记录仍保留。');
  }
  function update(index: number, change: (fact: FactDraft) => void, group = '') {
    if (blocked() || !facts.value[index]) return;
    const next = clone(facts.value); change(next[index]);
    if (JSON.stringify(next) !== JSON.stringify(facts.value)) commit(next, '编辑保存在本次核对中，尚未确认。', group);
  }
  function quote(index: number, span: number, text: string) { update(index, f => editEvidence(f, span, text), `quote:${index}:${span}`); }
  function add() {
    if (blocked() || facts.value.length >= 100) return;
    query.value = ''; category.value = '';
    commit([...clone(facts.value), { category: 'event', subject: '', statement: '', evidence: [{ text: '' }] }], '已添加空白事实，请展开填写并附原文。');
  }
  function undo() {
    if (blocked() || !undoStack.value.length) return;
    endEdit();
    facts.value = undoStack.value.pop()!; selected.value = []; notice.value = '已撤销上一步编辑或整理。';
  }
  function startMerge() {
    if (blocked() || selected.value.length < 2) return;
    endEdit();
    mergeIndices.value = [...selected.value].sort((a, b) => a - b);
    mergeDraft.value = prepareFactMerge(mergeIndices.value.map(i => facts.value[i]));
    keepEvidence.value = evidenceSpans(mergeDraft.value).map(() => true); notice.value = '';
  }
  function cancelMerge() { if (!disabled.value) { mergeDraft.value = null; mergeIndices.value = []; keepEvidence.value = []; } }
  function applyMerge() {
    if (disabled.value || !proposed.value || !canMerge.value) return;
    const next = replaceMergedFacts(facts.value, mergeIndices.value, proposed.value);
    commit(next, '合并已应用到本次核对，可撤销。确认保存后才进入后续章节。'); cancelMerge();
  }
  return { query, category, selected, visible, undoStack, notice, mergeDraft, mergeIndices, keepEvidence, proposed, canMerge,
    select, selectVisible, remove, update, quote, endEdit, add, undo, startMerge, cancelMerge, applyMerge };
}
