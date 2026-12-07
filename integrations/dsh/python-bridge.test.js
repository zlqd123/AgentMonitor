import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { selectEvent } from './projection.js';
import { BridgeClient } from './bridge-client.js';

test('Host whitelist and real Python bridge agree on approvals, replay and durable duplicate ACKs',
  { timeout: 20000 }, async t => {
    const directory = mkdtempSync(join(tmpdir(), 'agentmonitor-dsh-'));
    const database = join(directory, 'outbox.sqlite');
    const mapping = join(directory, 'mapping.json');
    writeFileSync(mapping, '{}', { mode: 0o600 });
    const root = fileURLToPath(new URL('../../', import.meta.url));
    const python = process.env.AGENTMONITOR_TEST_PYTHON || (process.platform === 'win32' ? 'python.exe' : 'python3');
    let child;
    const bridge = new BridgeClient({ python, script: resolve(root, 'collector/dsh_bridge.py'), database, mapping,
      spawnProcess: (...args) => { child = spawn(...args); return child; } });
    t.after(async () => {
      const exited = child && child.exitCode === null && child.signalCode === null
        ? once(child, 'exit').catch(() => {}) : Promise.resolve();
      bridge.stop();
      await exited;
      rmSync(directory, { recursive: true, force: true, maxRetries: 10, retryDelay: 50 });
    });
    const inputs = [
      { type: 'turn/start', data: { turn: 0 } },
      { type: 'approval/asked', data: { id: 'approval-1', toolName: 'read_file', reason: 'PRIVATE' } },
      { type: 'approval/decided', data: { id: 'approval-1', outcome: 'allowed-once' } },
      { type: 'turn/end', data: { turn: 0 } },
    ];
    const receipts = [];
    for (const [seq, event] of inputs.entries()) {
      const selected = selectEvent({ seq, ...event });
      assert.ok(selected, `native ${event.type} must survive the host whitelist`);
      receipts.push(await bridge.send({ session_id: 'live-session', ...selected, replay: false }));
    }
    for (const [seq, event] of inputs.entries()) {
      const receipt = await bridge.send({ session_id: 'live-session', ...selectEvent({ seq, ...event }), replay: true });
      assert.equal(receipt.event_id, receipts[seq].event_id);
    }
    for (const [seq, event] of inputs.entries()) {
      await bridge.send({ session_id: 'historic-session', ...selectEvent({ seq, ...event }), replay: true });
    }
    const result = spawnSync(python, ['-c',
      'import json,sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(json.dumps([json.loads(r[0]) for r in c.execute("SELECT body FROM queue ORDER BY position")]))',
      database], { encoding: 'utf8', windowsHide: true });
    assert.equal(result.status, 0, 'inspect only the synthetic local test outbox');
    const stored = JSON.parse(result.stdout);
    assert.equal(stored.length, 8);
    assert.deepEqual(stored.slice(0, 4).map(value => value.event_type),
      ['turn.started', 'approval.requested', 'approval.resolved', 'turn.ended']);
    assert.equal(stored.slice(0, 4).some(value => value.is_replay === true), false);
    assert.equal(stored.slice(4).every(value => value.is_replay === true), true);
    assert.equal(stored.slice(4).some(value => value.event_type === 'approval.requested'), false);
    assert.equal(stored.every(value => value.payload.source === 'dsh'), true);
    assert.equal(JSON.stringify(stored).includes('PRIVATE'), false);
  });
