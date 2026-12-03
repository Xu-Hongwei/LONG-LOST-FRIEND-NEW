import { test } from 'node:test';
import assert from 'node:assert/strict';
import { effectScope, nextTick, ref } from 'vue';
import { useLegacyNovelSession } from '../src/features/novel/useLegacyNovelSession';
const tick = async () => { await nextTick(); await nextTick(); };

test('legacy projects load only on entry and navigation back preserves unsaved editor state', async () => {
  const scope = effectScope(), session = ref('a'), active = ref(false);
  let loads = 0, editor = '';
  scope.run(() => useLegacyNovelSession(session, active, () => { editor = ''; }, async () => { loads++; editor = 'saved'; return true; }));
  try {
    await tick(); assert.equal(loads, 0);
    active.value = true; await tick(); assert.equal(loads, 1);
    editor = 'unsaved project and canvas';
    active.value = false; await tick(); active.value = true; await tick();
    assert.equal(loads, 1); assert.equal(editor, 'unsaved project and canvas');
    active.value = false; await tick(); session.value = 'b'; await tick();
    assert.equal(editor, ''); assert.equal(loads, 1);
    active.value = true; await tick(); assert.equal(loads, 2);
  } finally { scope.stop(); }
});

test('late old-session load cannot mark a newer session as loaded', async () => {
  const scope = effectScope(), session = ref('a'), active = ref(true);
  let finish: (value: boolean) => void = () => {}, calls: string[] = [];
  scope.run(() => useLegacyNovelSession(session, active, () => {}, async () => {
    calls.push(session.value);
    return session.value === 'a' ? new Promise<boolean>(resolve => { finish = resolve; }) : false;
  }));
  try {
    session.value = 'b'; await tick(); finish(true); await tick();
    active.value = false; await tick(); active.value = true; await tick();
    assert.deepEqual(calls, ['a', 'b', 'b']);
  } finally { scope.stop(); }
});

test('returning while a project list is in flight does not issue a duplicate load', async () => {
  const scope = effectScope(), session = ref('a'), active = ref(true);
  let finish: (value: boolean) => void = () => {}, calls = 0;
  scope.run(() => useLegacyNovelSession(session, active, () => {}, () => {
    calls++; return new Promise<boolean>(resolve => { finish = resolve; });
  }));
  try {
    active.value = false; await tick(); active.value = true; await tick();
    assert.equal(calls, 1); finish(true); await tick();
  } finally { scope.stop(); }
});
