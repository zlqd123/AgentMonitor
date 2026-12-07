import test from 'node:test';
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { createMonitor } from './index.js';
import { BridgeClient } from './bridge-client.js';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';

const tick = () => new Promise(done => setImmediate(done));
const options = { enabled: true, database: resolve('test-outbox.sqlite'), mapping: resolve('test-mapping.json') };
const session = id => ({ id, seq: 0, header: { cwd: '/workspace/demo' }, events: [], inheritedEventCount: 0 });
function context(sessions) {
  const listeners = new Map();
  const effects = [];
  const warnings = [];
  let definition;
  let released = false;
  const ctx = {
    logger: { warn: value => warnings.push(value) }, warnings,
    sessions: { list: () => sessions },
    sessionProjections: { async register(value) {
      definition = value;
      return { stateOf(item) {
        let state = definition.init(item.header, item.inheritedEventCount);
        for (const event of item.events) state = definition.apply(state, event);
        return definition.stateSchema.parse(state);
      }, async dispose() { released = true; } };
    } },
    on(name, listener) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(listener);
      return () => listeners.get(name).delete(listener);
    },
    effect(effect) { effects.push(effect()); },
    emit(name, ...args) { return [...(listeners.get(name) ?? [])].map(listener => listener(...args)); },
    async dispose() { for (const effect of effects.reverse()) await effect(); },
    count() { return [...listeners.values()].reduce((count, set) => count + set.size, 0); },
    released: () => released,
  };
  return ctx;
}
function append(ctx, item, type = 'turn/start', data = { turn: 1 }) {
  const event = { seq: item.seq++, type, data };
  item.events.push(event);
  return ctx.emit('session/event', item, event);
}
function bridgeClass(handler = () => {}) {
  const frames = [];
  class FakeBridge {
    constructor() { this.stopped = false; }
    async send(packet) { frames.push(packet); await handler(packet); return { ok: true, session_id: packet.session_id, seq: packet.seq }; }
    stop() { this.stopped = true; }
  }
  return { FakeBridge, frames };
}

test('disabled plugin does not register observers or start a collector', async () => {
  const ctx = context([]);
  await createMonitor(ctx, {}, bridgeClass().FakeBridge);
  assert.equal(ctx.count(), 0);
});

test('session observers are non-awaiting and all resources release on disposal', async () => {
  const item = session('live');
  const ctx = context([item]);
  const { FakeBridge, frames } = bridgeClass();
  await createMonitor(ctx, options, FakeBridge);
  assert.deepEqual(append(ctx, item), [undefined]);
  await tick();
  assert.equal(frames.length, 1);
  assert.equal(frames[0].seq, 1);
  assert.equal(frames[0].replay, false);
  await ctx.dispose();
  assert.equal(ctx.count(), 0);
  assert.equal(ctx.released(), true);
});

test('restored observations are replay; explicitly live-only mode starts after the baseline', async () => {
  for (const replayHistory of [true, false]) {
    const item = session('restored');
    item.events = [{ seq: 0, type: 'approval/asked', data: { id: 'a1', reason: 'PRIVATE' } }];
    item.seq = 1;
    const ctx = context([item]);
    const { FakeBridge, frames } = bridgeClass();
    await createMonitor(ctx, { ...options, replayHistory }, FakeBridge);
    await tick();
    assert.equal(frames.length, replayHistory ? 1 : 0);
    if (replayHistory) {
      assert.equal(frames[0].replay, true);
      assert.equal(JSON.stringify(frames[0]).includes('PRIVATE'), false);
    }
    append(ctx, item);
    await tick();
    assert.equal(frames.at(-1).seq, 2);
    assert.equal(frames.at(-1).replay, false);
    await ctx.dispose();
  }
});

test('unverifiable replay pauses one session without blocking another or falsely ACKing', async () => {
  const first = session('first');
  const second = session('second');
  const ctx = context([first, second]);
  const { FakeBridge, frames } = bridgeClass(packet => {
    if (packet.session_id === 'first') throw new Error('replay_window_exceeded');
  });
  await createMonitor(ctx, options, FakeBridge);
  append(ctx, first); append(ctx, second);
  await tick();
  assert.equal(frames.filter(value => value.session_id === 'second').length, 1);
  assert.equal(ctx.warnings.some(value => value.includes('one session is paused')), true);
  append(ctx, first); append(ctx, second, 'turn/end');
  await tick();
  assert.equal(frames.filter(value => value.session_id === 'first').length, 1);
  assert.equal(frames.filter(value => value.session_id === 'second').length, 2);
  await ctx.dispose();
});

test('only allowlisted bridge errors cross the child boundary', async () => {
  for (const [error, expected] of [['replay_window_exceeded', 'replay_window_exceeded'],
    ['PRIVATE', 'bridge_unavailable']]) {
    const child = new EventEmitter();
    child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.kill = () => {};
    const bridge = new BridgeClient({ python: 'python', script: 'bridge.py', database: 'queue', mapping: 'map',
      spawnProcess: () => child });
    const pending = bridge.send({ session_id: 'test', seq: 1 });
    child.stdout.write(JSON.stringify({ ok: false, error }) + '\n');
    await assert.rejects(pending, new RegExp(expected));
    bridge.stop();
  }
});
