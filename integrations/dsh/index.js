import { isAbsolute, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { makeDefinition } from './projection.js';
import { BridgeClient } from './bridge-client.js';

export const inject = ['sessions', 'sessionProjections'];
export async function apply(ctx, config = {}) { await createMonitor(ctx, config); }

// The constructor argument is a unit-test seam, never a serialized plugin option.
export async function createMonitor(ctx, config = {}, Bridge = BridgeClient) {
  if (config.enabled !== true) return;
  if (![config.database, config.mapping].every(value => typeof value === 'string' && isAbsolute(value))) {
    throw new Error('AgentMonitor requires absolute database and mapping paths');
  }
  if (config.repositoryRoot !== undefined && (typeof config.repositoryRoot !== 'string'
    || !isAbsolute(config.repositoryRoot))) throw new Error('AgentMonitor repositoryRoot must be absolute');
  const root = config.repositoryRoot ?? fileURLToPath(new URL('../../', import.meta.url));
  const python = typeof config.python === 'string' && config.python.length
    ? config.python : process.platform === 'win32' ? 'python.exe' : 'python3';
  const handle = await ctx.sessionProjections.register(makeDefinition());
  const bridge = new Bridge({ python, script: resolve(root, 'collector/dsh_bridge.py'),
    database: config.database, mapping: config.mapping });
  const sessions = new Map();
  let disposed = false;
  let running = false;
  let retryAt = 0;
  let failures = 0;
  let scheduled = false;
  const warn = () => ctx.logger.warn('AgentMonitor bridge unavailable; retrying in the background');

  const track = session => {
    if (!sessions.has(session.id)) {
      if (sessions.size >= 512) {
        ctx.logger.warn('AgentMonitor session limit reached; monitoring coverage is incomplete');
        return;
      }
      sessions.set(session.id, { session, ack: config.replayHistory === false ? session.seq : 0,
        replayCut: session.seq, disposed: false, dropped: 0, warnedGap: false, blocked: false });
    }
  };
  const wake = () => {
    if (disposed || scheduled) return;
    scheduled = true;
    queueMicrotask(() => { scheduled = false; void pump(); });
  };
  const pump = async () => {
    if (disposed || running || Date.now() < retryAt) return;
    running = true;
    try {
      let progressed;
      do {
        progressed = false;
        for (const [sessionId, entry] of sessions) {
          if (disposed) return;
          if (entry.blocked) {
            if (entry.disposed) sessions.delete(sessionId);
            continue;
          }
          const state = handle.stateOf(entry.session);
          if (state.dropped > entry.dropped) {
            const oldest = state.records[0]?.seq ?? 0;
            if (entry.ack < oldest - 1 && !entry.warnedGap) {
              ctx.logger.warn('AgentMonitor recovery window truncated; older observations may be unavailable');
              entry.warnedGap = true;
            }
            entry.dropped = state.dropped;
          }
          const record = state.records.find(value => value.seq > entry.ack);
          if (!record) {
            if (entry.disposed) sessions.delete(sessionId);
            continue;
          }
          const packet = { session_id: sessionId, ...record, replay: record.seq <= entry.replayCut };
          const cwd = entry.session.header?.cwd;
          if (typeof cwd === 'string' && cwd.length <= 4096) packet.cwd = cwd;
          try { await bridge.send(packet); }
          catch (error) {
            if (error.message !== 'replay_window_exceeded') throw error;
            entry.blocked = true;
            ctx.logger.warn('AgentMonitor replay exceeds retained receipts; one session is paused. '
              + 'Review coverage, or explicitly restart with replayHistory: false for live-only monitoring.');
            continue;
          }
          entry.ack = record.seq;
          failures = 0;
          retryAt = 0;
          progressed = true;
        }
      } while (progressed && !disposed);
    } catch {
      if (disposed) return;
      failures += 1;
      retryAt = Date.now() + Math.min(30000, 1000 * 2 ** Math.min(failures - 1, 5));
      if (failures === 1 || failures % 10 === 0) warn();
    } finally { running = false; }
  };

  ctx.effect(() => {
    const removeCreated = ctx.on('session/created', session => { track(session); wake(); });
    const removeEvent = ctx.on('session/event', session => { track(session); wake(); });
    const removeDisposed = ctx.on('session/disposed', session => {
      const entry = sessions.get(session.id);
      if (entry) { entry.disposed = true; wake(); }
    });
    for (const session of ctx.sessions.list()) track(session);
    const timer = setInterval(wake, 1000);
    timer.unref?.();
    wake();
    return async () => {
      disposed = true;
      clearInterval(timer);
      removeCreated(); removeEvent(); removeDisposed();
      bridge.stop();
      sessions.clear();
      await handle.dispose();
    };
  });
}
