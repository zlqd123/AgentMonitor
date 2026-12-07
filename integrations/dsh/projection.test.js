import test from 'node:test';
import assert from 'node:assert/strict';
import { makeDefinition, selectEvent } from './projection.js';

const event = (seq, type = 'turn/start', data = { turn: 1 }) => ({ seq, type, data });

test('native seq zero is a stable positive bridge cursor', () => {
  assert.deepEqual(selectEvent(event(0)), { seq: 1, event: { type: 'turn/start', data: { turn: 1 } } });
});

test('tool payload strips arguments, content, error details and identifiers unrelated to binding', () => {
  const call = selectEvent(event(2, 'tool/call', {
    turn: 2, name: 'read_file', callId: 'c1', arguments: { token: 'PRIVATE' }, secret: 'PRIVATE',
  }));
  const result = selectEvent(event(3, 'tool/result', {
    turn: 2, message: { toolCallId: 'c1', isError: true, content: 'PRIVATE', error: { reason: 'PRIVATE' } },
  }));
  assert.equal(call.event.data.name, 'read_file');
  assert.equal(result.event.data.message.isError, true);
  assert.equal(JSON.stringify([call, result]).includes('PRIVATE'), false);
});

test('message bodies and unknown records are never retained', () => {
  const definition = makeDefinition();
  const initial = definition.init({}, 0);
  for (const type of ['user/message', 'assistant/message', 'request/header', 'plugin:unknown/event']) {
    assert.equal(definition.apply(initial, event(1, type, { content: 'PRIVATE' })), initial);
  }
});

test('only own fork events are retained', () => {
  const definition = makeDefinition();
  const initial = definition.init({}, 4);
  assert.equal(definition.apply(initial, event(3)), initial);
  assert.equal(definition.apply(initial, event(4)).records[0].seq, 5);
});

test('recovery window is bounded and reports truncation without mutating earlier values', () => {
  const definition = makeDefinition(2);
  const initial = definition.init({}, 0);
  const first = definition.apply(initial, event(0));
  const second = definition.apply(first, event(1));
  const third = definition.apply(second, event(2));
  assert.deepEqual(third.records.map(value => value.seq), [2, 3]);
  assert.equal(third.dropped, 1);
  assert.equal(first.records.length, 1);
  assert.equal(initial.records.length, 0);
  assert.equal(definition.stateSchema.safeParse(third).success, true);
});

test('approval metadata excludes reason and unknown decisions', () => {
  assert.deepEqual(selectEvent(event(1, 'approval/asked', {
    id: 'a1', toolName: 'write_file', reason: 'PRIVATE', callId: 'c1',
  })).event.data, { id: 'a1', toolName: 'write_file', callId: 'c1' });
  assert.equal(selectEvent(event(2, 'approval/decided', { id: 'a1', outcome: 'PRIVATE' })), null);
  for (const outcome of ['allowed-once', 'rejected', 'cancelled', 'unavailable']) {
    assert.deepEqual(selectEvent(event(2, 'approval/decided', { id: 'a1', outcome })).event.data,
      { id: 'a1', outcome });
  }
});

test('malformed events and invalid checkpoints fail closed', () => {
  for (const value of [null, event(-1), event(0, 'turn/start', { turn: -1 }),
    event(0, 'tool/call', { turn: 1, name: 'read_file', callId: 'x\nPRIVATE' })]) {
    assert.equal(selectEvent(value), null);
  }
  assert.equal(makeDefinition().stateSchema.safeParse({ records: [] }).success, false);
});
