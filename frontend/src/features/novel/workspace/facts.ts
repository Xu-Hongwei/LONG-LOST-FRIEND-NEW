import { clone, type Chapter, type Fact, type FactDraft, type FactEvidence, type FactSnapshot } from "./types";

export function evidenceSpans(fact: FactDraft): FactEvidence[] {
  return typeof fact.evidence === "string" ? [{ text: fact.evidence }] : fact.evidence;
}

export function factReady(fact: FactDraft): fact is Fact {
  const spans = evidenceSpans(fact);
  return ['event', 'knowledge', 'open_thread'].includes(fact.category) && !!fact.statement.trim() && (fact.category !== "knowledge" || !!fact.subject.trim()) &&
    spans.length > 0 && spans.length <= 3 && spans.every(s => !!s.text.trim());
}

export function prepareFactMerge(facts: FactDraft[]): FactDraft {
  if (facts.length < 2) throw new Error('请至少选择两条事实。');
  const same = (key: 'category' | 'subject' | 'statement') => facts.every(f => f[key] === facts[0][key]) ? facts[0][key] : '';
  const seen = new Set<string>();
  const evidence: FactEvidence[] = [];
  for (const fact of facts) for (const span of evidenceSpans(fact)) {
    // Equal wording at different positions may describe different occurrences.
    const key = JSON.stringify([span.text, span.start ?? null, span.end ?? null]);
    if (!seen.has(key)) { seen.add(key); evidence.push(clone(span)); }
  }
  return { category: same('category'), subject: same('subject'), statement: same('statement'), evidence };
}

export function replaceMergedFacts(facts: FactDraft[], indices: number[], merged: FactDraft): FactDraft[] {
  const selected = [...new Set(indices)].sort((a, b) => a - b);
  if (selected.length < 2 || selected.some(i => !Number.isInteger(i) || i < 0 || i >= facts.length)) throw new Error('所选事实已变化，请重新选择。');
  if (!factReady(merged)) throw new Error('请核对合并表述、类别、人物和一至三段证据。');
  const chosen = new Set(selected);
  return facts.flatMap((fact, i) => i === selected[0] ? [clone(merged)] : chosen.has(i) ? [] : [clone(fact)]);
}

export function editEvidence(fact: FactDraft, index: number, text: string) {
  const spans = evidenceSpans(fact);
  // Changed quotes must be located again by the server, never reuse stale offsets.
  if (spans[index]?.text !== text) spans[index] = { text };
  fact.evidence = spans;
}

export function factExport(chapter: Chapter, snapshot: FactSnapshot) {
  if (snapshot.stale || snapshot.acceptance_id !== chapter.acceptance_id || snapshot.version_id !== chapter.accepted_version?.id) {
    throw new Error('事实与当前采用正文不一致，请刷新后再导出。');
  }
  return { format: 'novel-facts-v1', chapter_id: chapter.id,
    source: { version_id: snapshot.version_id, acceptance_id: snapshot.acceptance_id,
      title: chapter.accepted_version.title, body: chapter.accepted_version.body },
    snapshot: clone({ ...snapshot, confirmation_status: snapshot.confirmation_status || 'candidate' }) };
}
