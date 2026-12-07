import { spawn } from 'node:child_process';

const SAFE_ERRORS = new Set(['invalid_record', 'storage_unavailable', 'replay_window_exceeded']);

// One outstanding frame bounds buffering and makes ACK matching unambiguous.
export class BridgeClient {
  constructor({ python, script, database, mapping, timeoutMs = 10000, spawnProcess = spawn }) {
    Object.assign(this, { python, script, database, mapping, timeoutMs, spawnProcess });
    this.child = null;
    this.pending = null;
    this.buffer = '';
    this.closed = false;
  }

  start() {
    if (this.closed) throw new Error('bridge_closed');
    if (this.child) return;
    const child = this.spawnProcess(this.python,
      ['-IB', this.script, '--db', this.database, '--mapping', this.mapping],
      { windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] });
    this.child = child;
    this.buffer = '';
    const fail = code => {
      if (this.child !== child) return;
      this.child = null;
      this.buffer = '';
      const pending = this.pending;
      this.pending = null;
      if (pending) {
        clearTimeout(pending.timer);
        pending.reject(new Error(SAFE_ERRORS.has(code) ? code : 'bridge_unavailable'));
      }
      child.kill();
    };
    child.on('error', fail);
    child.on('exit', fail);
    child.stdin.on('error', fail);
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      if (this.child !== child) return;
      this.buffer += chunk;
      if (Buffer.byteLength(this.buffer, 'utf8') > 65536) return fail();
      let boundary;
      while ((boundary = this.buffer.indexOf('\n')) >= 0) {
        const line = this.buffer.slice(0, boundary);
        this.buffer = this.buffer.slice(boundary + 1);
        let receipt;
        try { receipt = JSON.parse(line); } catch { return fail(); }
        const pending = this.pending;
        if (!pending || receipt === null || typeof receipt !== 'object') return fail();
        if (receipt.ok !== true) return fail(receipt.error);
        if (receipt.session_id !== pending.session || receipt.seq !== pending.seq) return fail();
        this.pending = null;
        clearTimeout(pending.timer);
        pending.resolve(receipt);
      }
    });
    this.fail = fail;
  }

  send(packet) {
    if (this.pending) return Promise.reject(new Error('bridge_busy'));
    try { this.start(); } catch { return Promise.reject(new Error('bridge_unavailable')); }
    const frame = JSON.stringify(packet) + '\n';
    if (Buffer.byteLength(frame, 'utf8') > 65536) return Promise.reject(new Error('frame_too_large'));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => this.fail(), this.timeoutMs);
      this.pending = { session: packet.session_id, seq: packet.seq, resolve, reject, timer };
      try { this.child.stdin.write(frame); } catch { this.fail(); }
    });
  }

  stop() {
    if (this.closed) return;
    this.closed = true;
    if (this.child) this.fail();
  }
}
