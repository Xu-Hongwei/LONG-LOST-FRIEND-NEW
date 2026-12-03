import { test, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { acknowledgeSend, recoverSend, sendWithReceipt } from '../src/features/chat/sendRecovery';

const originalFetch = globalThis.fetch;
let values: Map<string, string>;
const response = { message: { id: 'reply', role: 'assistant', content: 'saved reply' }, diagnostics: {} };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
beforeEach(() => {
  values = new Map();
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
  } });
});
afterEach(() => { globalThis.fetch = originalFetch; });

test('lost send response is recovered by querying the same persisted key without another POST', async () => {
  let posts = 0, key = '';
  globalThis.fetch = async (url, init) => {
    if (init?.method === 'POST') {
      posts++; key = JSON.parse(String(init.body)).request_key;
      assert.ok([...values.values()].some(v => v.includes(key)));
      throw new Error('response lost');
    }
    assert.ok(String(url).includes(key));
    return json({ request_key: key, status: 'succeeded', response });
  };
  assert.deepEqual(await sendWithReceipt('owner', 'session', 'hello'), response);
  assert.equal(posts, 1);
  assert.equal(await recoverSend('owner', 'session'), null);
});

test('processing receipt survives reload and blocks a second POST', async () => {
  let posts = 0;
  globalThis.fetch = async (_url, init) => {
    if (init?.method === 'POST') { posts++; throw new Error('lost'); }
    return json({ status: 'processing', attempt_id: 'a', response: null });
  };
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'));
  assert.equal((await recoverSend('owner', 'session'))?.status, 'processing');
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'), /仍在处理/);
  assert.equal(posts, 1);
  assert.equal(await recoverSend('another-owner', 'session'), null);
});

test('explicit retry after interruption keeps the request key and supplies the failed attempt', async () => {
  const bodies: any[] = [];
  globalThis.fetch = async (_url, init) => {
    if (init?.method === 'POST') {
      bodies.push(JSON.parse(String(init.body)));
      if (bodies.length === 1) throw new Error('lost');
      return json(response);
    }
    return json({ status: 'interrupted', attempt_id: 'old-attempt', response: null });
  };
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'));
  await recoverSend('owner', 'session');
  await sendWithReceipt('owner', 'session', 'hello');
  assert.equal(bodies[0].request_key, bodies[1].request_key);
  assert.equal(bodies[1].retry_attempt, 'old-attempt');
});

test('a missing receipt retries with the original key, and a new successful turn gets a new key', async () => {
  const bodies: any[] = [];
  globalThis.fetch = async (_url, init) => {
    if (init?.method === 'POST') {
      bodies.push(JSON.parse(String(init.body)));
      if (bodies.length === 1) throw new Error('never arrived');
      return json(response);
    }
    return json({ detail: 'not found' }, 404);
  };
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'));
  await sendWithReceipt('owner', 'session', 'hello');
  await sendWithReceipt('owner', 'session', 'hello');
  assert.equal(bodies[0].request_key, bodies[1].request_key);
  assert.notEqual(bodies[1].request_key, bodies[2].request_key);
});

test('unavailable status never falls through to resend, and storage failure prevents dispatch', async () => {
  let calls = 0;
  globalThis.fetch = async () => { calls++; throw new Error('offline'); };
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'));
  const previous = calls;
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'));
  assert.equal(calls, previous + 1); // Status query only.
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: () => null, setItem: () => { throw new Error('quota'); },
  } });
  const before = calls;
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'), /quota/);
  assert.equal(calls, before);
});

test('successful lookup retains recovery until the refreshed conversation is acknowledged', async () => {
  let succeeded = false, key = '';
  globalThis.fetch = async (_url, init) => {
    if (init?.method === 'POST') { key = JSON.parse(String(init.body)).request_key; throw new Error('lost'); }
    return json({ request_key: key, status: succeeded ? 'succeeded' : 'processing', response: succeeded ? response : null });
  };
  await assert.rejects(sendWithReceipt('owner', 'session', 'hello'));
  succeeded = true;
  assert.equal((await recoverSend('owner', 'session'))?.status, 'succeeded');
  assert.equal((await recoverSend('owner', 'session'))?.message, 'hello');
  acknowledgeSend('owner', 'session', key);
  assert.equal(await recoverSend('owner', 'session'), null);
});
