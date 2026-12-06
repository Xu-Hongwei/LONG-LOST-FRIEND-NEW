import { test } from 'node:test';
import assert from 'node:assert/strict';
import { effectScope, ref } from 'vue';
import { useRelationshipMemory } from '../src/features/relationship/useRelationshipMemory';

function setup(api: any = {}) {
  const scope = effectScope();
  const session = ref('s');
  const pane = ref<any>({session_id:'s',manual_note:'',memories:[],last_recall:[]});
  const error = ref('');
  const model = scope.run(() => useRelationshipMemory(session, pane, ref([]), ref(false), error, api))!;
  return {scope, session, pane, error, model};
}

test('relationship diagnostics distinguish accepted context from scored events', () => {
  const {scope, pane, model} = setup();
  try {
    pane.value.diagnostics = {stages: {bond: {status: 'succeeded', policy_version: 2,
      extracted_events_count: 2, accepted_events_count: 2, scored_events_count: 0}}};
    assert.equal(model.postprocessStages.value.find(s => s.key === 'bond')?.detail, '2/2 events / 0 scored');
    delete pane.value.diagnostics.stages.bond.policy_version;
    assert.equal(model.postprocessStages.value.find(s => s.key === 'bond')?.detail, '2/2 events');
  } finally { scope.stop(); }
});

test('active and archived memories have separate filters and counts', () => {
  const {scope, model, pane} = setup();
  try {
    pane.value.memories = [
      {id:'legacy',memory_scope:'global'},
      {id:'active',memory_scope:'character',status:'active'},
      {id:'old',memory_scope:'session',status:'expired'},
      {id:'done',memory_scope:'session',status:'completed'},
      {id:'removed',memory_scope:'global',status:'retracted'}
    ];
    assert.deepEqual(model.filteredMemories.value.map(m => m.id), ['legacy','active']);
    assert.equal(model.memoryCounts.value.all,2);
    assert.equal(model.memoryCounts.value.history,3);
    model.memoryFilter.value = 'history';
    assert.deepEqual(model.filteredMemories.value.map(m => m.id), ['old','done','removed']);
    model.memoryFilter.value = 'global';
    assert.deepEqual(model.filteredMemories.value.map(m => m.id), ['legacy']);
  } finally { scope.stop(); }
});

test('edit sends revision and lifecycle status; conflicts keep the draft', async () => {
  let sent: any;
  const {scope, model, error} = setup({updateMemoryItem: async (_: string, __: string, payload: any) => {
    sent = payload;
    throw new Error('记忆已发生变化');
  }});
  try {
    model.startEditMemory({id:'a',content:'old',memory_type:'open_thread',memory_scope:'session',status:'active',revision:3} as any);
    model.memoryDraft.value.status = 'completed';
    model.memoryDraft.value.content = 'my edit';
    await model.saveMemoryItem('a');
    assert.equal(sent.expected_revision,3);
    assert.equal(sent.status,'completed');
    assert.equal(model.editingMemoryId.value,'a');
    assert.equal(model.memoryDraft.value.content,'my edit');
    assert.match(error.value,/发生变化/);
  } finally { scope.stop(); }
});

test('late history response cannot cross a session switch', async () => {
  let finish!: (value: any) => void;
  const {scope, model, session} = setup({getMemoryHistory: () => new Promise(resolve => {finish = resolve;})});
  try {
    const loading = model.toggleMemoryDetails('a');
    session.value = 'other';
    finish([{action:'replace',snapshot:{content:'private old text'}}]);
    await loading;
    assert.deepEqual(model.memoryHistory.value,[]);
    assert.equal(model.memoryHistoryLoading.value,false);
  } finally { scope.stop(); }
});

test('expanded history refreshes when the current memory revision changes', async () => {
  let calls = 0;
  const {scope, model, pane} = setup({getMemoryHistory: async () => {
    calls++;
    return [{action:'replace',snapshot:{content:`revision ${calls}`}}];
  }});
  try {
    pane.value.memories = [{id:'a',revision:1}];
    await model.toggleMemoryDetails('a');
    pane.value = {...pane.value,memories:[{id:'a',revision:2}]};
    await Promise.resolve();
    assert.equal(calls,2);
    assert.equal(model.memoryHistory.value[0].snapshot.content,'revision 2');
  } finally { scope.stop(); }
});
