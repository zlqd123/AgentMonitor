import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { BridgeClient } from './bridge-client.js';

function fixture(timeoutMs = 1000) {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.kill = () => { child.killed = true; };
  const client = new BridgeClient({ python: 'python', script: 'bridge.py', database: 'events.db',
    mapping: 'mapping.json', timeoutMs, spawnProcess: () => child });
  return { child, client };
}
const packet = { session_id: 'session', seq: 1, event: { type: 'turn/start', data: { turn: 1 } } };

test('only matching post-commit ACK resolves a frame; busy writes are bounded', async () => {
  const { child, client } = fixture();
  const pending = client.send(packet);
  await assert.rejects(client.send(packet), /bridge_busy/);
  child.stdout.write(JSON.stringify({ ok: true, session_id: 'session', seq: 1, event_id: 'safe' }) + '\n');
  assert.equal((await pending).event_id, 'safe');
  client.stop();
});

test('storage failure never becomes an acknowledgement', async () => {
  const { child, client } = fixture();
  const pending = client.send(packet);
  child.stdout.write('{"ok":false,"error":"storage_unavailable"}\n');
  await assert.rejects(pending, /storage_unavailable/);
  assert.equal(child.killed, true);
  client.stop();
});

test('wrong session or sequence is rejected', async () => {
  for (const receipt of [{ ok: true, session_id: 'other', seq: 1 },
    { ok: true, session_id: 'session', seq: 2 }]) {
    const { child, client } = fixture();
    const pending = client.send(packet);
    child.stdout.write(JSON.stringify(receipt) + '\n');
    await assert.rejects(pending, /bridge_unavailable/);
    client.stop();
  }
});

test('timeout, malformed and oversized receipts preserve retry eligibility', async () => {
  const { client } = fixture(10);
  await assert.rejects(client.send(packet), /bridge_unavailable/);
  client.stop();
  for (const response of ['not-json\n', 'x'.repeat(65537)]) {
    const next = fixture();
    const pending = next.client.send(packet);
    next.child.stdout.write(response);
    await assert.rejects(pending, /bridge_unavailable/);
    next.client.stop();
  }
});

test('child errors are contained and dispose rejects pending work', async () => {
  const { child, client } = fixture();
  const pending = client.send(packet);
  child.emit('error', new Error('PRIVATE'));
  await assert.rejects(pending, /bridge_unavailable/);
  const another = fixture();
  const waiting = another.client.send(packet);
  another.client.stop();
  await assert.rejects(waiting, /bridge_unavailable/);
  await assert.rejects(another.client.send(packet), /bridge_unavailable/);
});
