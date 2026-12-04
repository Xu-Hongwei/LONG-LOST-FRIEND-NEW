import { afterEach, beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { effectScope, ref } from 'vue';
import { useRelationshipMemory } from '../src/features/relationship/useRelationshipMemory';
import { useCharacterWorkshop } from '../src/features/characters/useCharacterWorkshop';
import { useChatSession } from '../src/features/chat/useChatSession';

const pane = (note = '') => ({ manual_note: note, memories: [], prompt_slots: [] } as any);
function deferred<T = any>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
let scope: ReturnType<typeof effectScope>;
const originalFetch = globalThis.fetch;
beforeEach(() => {
  scope = effectScope();
  const values = new Map<string, string>();
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value)
  } });
});
afterEach(() => { scope.stop(); globalThis.fetch = originalFetch; });
function memory(api: any) {
  const session = ref('s');
  const model = scope.run(() => useRelationshipMemory(session, ref(pane('saved')), ref([]), ref(false), ref(''), api))!;
  return { model, session };
}

test('saving A does not close B or discard continued edits to A', async () => {
  for (const nextId of ['a', 'b']) {
    const pending = deferred();
    const { model } = memory({ updateMemoryItem: () => pending.promise });
    model.startEditMemory({ id: 'a', content: 'submitted' } as any);
    const saving = model.saveMemoryItem('a');
    if (nextId === 'b') model.startEditMemory({ id: 'b', content: 'B' } as any);
    model.memoryDraft.value.content = 'continued typing';
    pending.resolve(pane()); await saving;
    assert.equal(model.editingMemoryId.value, nextId);
    assert.equal(model.memoryDraft.value.content, 'continued typing');
    assert.equal(model.memorySaving.value, false);
  }
});

test('unchanged submitted memory closes on success but failure preserves input', async () => {
  const { model } = memory({ updateMemoryItem: async () => pane() });
  model.startEditMemory({ id: 'a', content: 'A' } as any);
  await model.saveMemoryItem('a'); assert.equal(model.editingMemoryId.value, '');
  const failed = memory({ updateMemoryItem: async () => { throw new Error('offline'); } }).model;
  failed.startEditMemory({ id: 'a', content: 'keep' } as any);
  await failed.saveMemoryItem('a'); assert.equal(failed.memoryDraft.value.content, 'keep');
});

test('profile uses unsaved note, deduplicates retries and retains typing during save', async () => {
  const pending = deferred(); let submitted = '';
  const { model } = memory({ patchMemory: (_: string, payload: any) => { submitted = payload.manual_note; return pending.promise; } });
  model.manualNoteDraft.value = 'unsaved note';
  const saving = model.applyProfileNote('[profile] same result');
  assert.equal(submitted, 'unsaved note\n[profile] same result');
  model.manualNoteDraft.value += '\nnew input';
  pending.resolve(pane(submitted)); assert.equal(await saving, true);
  assert.match(model.manualNoteDraft.value, /new input/);
  await model.applyProfileNote('[profile] same result');
  assert.equal(model.manualNoteDraft.value.split('[profile]').length, 2);
});

test('profile failure retains merged draft and old session completion cannot navigate', async () => {
  const { model } = memory({ patchMemory: async () => { throw new Error('offline'); } });
  model.manualNoteDraft.value = 'unsaved';
  assert.equal(await model.applyProfileNote('profile'), false);
  assert.equal(model.manualNoteDraft.value, 'unsaved\nprofile');
  const pending = deferred();
  const other = memory({ patchMemory: () => pending.promise });
  const saving = other.model.applyProfileNote('profile');
  other.session.value = 'new'; pending.resolve(pane('old'));
  assert.equal(await saving, false);
});

test('character leave guard protects dirty draft and saving only acknowledges submitted fields', async () => {
  const workshop = scope.run(() => useCharacterWorkshop(ref('v'), ref([])))!;
  assert.equal(workshop.canLeave(() => { throw new Error('unexpected prompt'); }), true);
  workshop.draft.name = 'draft';
  assert.equal(workshop.canLeave(() => false), false);
  assert.equal(workshop.draft.name, 'draft');
  assert.equal(workshop.canLeave(() => true), true);
  const pending = deferred<Response>();
  globalThis.fetch = () => pending.promise;
  const saving = workshop.save(); workshop.draft.bio = 'new edit';
  pending.resolve(new Response(JSON.stringify({id:'saved'}))); await saving;
  assert.equal(workshop.isDirty.value, true);
  globalThis.fetch = async () => new Response(JSON.stringify({id:'saved'}));
  await workshop.save(); assert.equal(workshop.isDirty.value, false);
});

function chatSetup(overrides: any = {}) {
  const calls: string[] = [];
  const chat = useChatSession({visitorKey:'v',characterKey:'c'}, {
    resolveVisitor: async (id: string) => ({visitor_id: id}),
    listCharacters: async (id: string) => [{id:`${id}-private`}],
    createSession: async (visitor: string, character: string) => {
      calls.push(`${visitor}/${character}`);
      return {visitor_id:visitor,session_id:`${visitor}-session`,character:{opening_line:'hello'},memory_pane:pane(),messages:[]};
    }, recoverSend: async () => null, ...overrides
  } as any);
  return {chat,calls};
}

test('visitor switch reloads owned cards, selects a valid card and restores visitor chat drafts', async () => {
  const {chat,calls} = chatSetup();
  await chat.switchVisitor('v1'); chat.draft.value = 'v1 draft';
  await chat.switchVisitor(' v2 ');
  assert.equal(chat.characters.value[0].id, 'v2-private');
  assert.equal(chat.sessionId.value, 'v2-session');
  assert.equal(chat.draft.value, ''); assert.equal(chat.canSend.value, true);
  await chat.switchVisitor('v1'); assert.equal(chat.draft.value, 'v1 draft');
  assert.deepEqual(calls, ['v1/v1-private','v2/v2-private','v1/v1-private']);
});

test('late identity resolution cannot replace current visitor or release its busy state', async () => {
  const old = deferred(), newer = deferred();
  const {chat,calls} = chatSetup({resolveVisitor: (id: string) => id === 'old' ? old.promise : newer.promise});
  const a = chat.switchVisitor('old'), b = chat.switchVisitor('new');
  old.resolve({visitor_id:'old'}); await a;
  assert.equal(chat.visitorId.value,'new'); assert.equal(chat.busy.value,true);
  newer.resolve({visitor_id:'new'}); await b;
  assert.deepEqual(calls,['new/new-private']);
});

test('failed visitor card loading clears previous conversation and disables sending', async () => {
  const {chat} = chatSetup({listCharacters: async (id: string) => { if(id==='bad') throw new Error('offline'); return [{id:'card'}]; }});
  await chat.switchVisitor('good'); await chat.switchVisitor('bad');
  assert.deepEqual(chat.characters.value, []); assert.equal(chat.sessionId.value, '');
  assert.equal(chat.canSend.value,false); assert.equal(chat.busy.value,false);
  assert.match(chat.error.value,/offline/);
});
