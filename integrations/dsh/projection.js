// Pure host-only projection. No raw message content or tool arguments are retained.
export const WINDOW_SIZE = 4096;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const id = value => typeof value === 'string' && value.length > 0 && value.length <= 512
  && !/[\x00-\x1f\x7f]/.test(value) ? value : undefined;
const number = value => Number.isSafeInteger(value) && value >= 0 ? value : undefined;

export function selectEvent(event) {
  if (!object(event) || number(event.seq) === undefined || !object(event.data)) return null;
  const data = event.data;
  const turn = number(data.turn);
  let selected;
  switch (event.type) {
    case 'turn/start':
    case 'turn/end':
      if (turn === undefined) return null;
      selected = { turn };
      break;
    case 'tool/call':
      if (turn === undefined || !id(data.callId) || !id(data.name)) return null;
      selected = { turn, callId: data.callId, name: data.name };
      break;
    case 'tool/result': {
      const message = data.message;
      if (turn === undefined || !object(message) || !id(message.toolCallId)) return null;
      selected = { turn, message: {
        toolCallId: message.toolCallId, isError: message.isError === true,
      } };
      break;
    }
    case 'approval/asked':
      if (!id(data.id)) return null;
      selected = { id: data.id };
      if (id(data.toolName)) selected.toolName = data.toolName;
      if (id(data.callId)) selected.callId = data.callId;
      break;
    case 'approval/decided':
      if (!id(data.id)) return null;
      selected = { id: data.id };
      if (!['allowed-once', 'rejected', 'cancelled', 'unavailable'].includes(data.outcome)) return null;
      selected.outcome = data.outcome;
      break;
    default:
      return null;
  }
  // Native SessionSeq is zero based; the bridge wire uses a one-based stable cursor.
  if (!Number.isSafeInteger(event.seq + 1)) return null;
  return { seq: event.seq + 1, event: { type: event.type, data: selected } };
}

export function makeDefinition(limit = WINDOW_SIZE) {
  if (!Number.isSafeInteger(limit) || limit < 1 || limit > WINDOW_SIZE) throw new Error('invalid_window');
  const parse = value => {
    if (!object(value) || !Array.isArray(value.records) || value.records.length > limit
      || number(value.inherited) === undefined || number(value.dropped) === undefined
      || value.records.some(record => !object(record) || !Number.isSafeInteger(record.seq)
        || record.seq <= 0 || !selectEvent({ ...record.event, seq: record.seq - 1 }))) {
      throw new Error('invalid_monitor_checkpoint');
    }
    let previous = 0;
    const records = value.records.map(record => {
      if (record.seq <= previous) throw new Error('invalid_monitor_checkpoint');
      previous = record.seq;
      return selectEvent({ ...record.event, seq: record.seq - 1 });
    });
    return { inherited: value.inherited, dropped: value.dropped, records };
  };
  return {
    key: 'agentMonitor.observations.v1',
    stateVersion: 1,
    // The registry's runtime contract is parse(); no runtime dependency or install script.
    stateSchema: { parse, safeParse(value) {
      try { return { success: true, data: parse(value) }; }
      catch (error) { return { success: false, error }; }
    } },
    init(_header, inheritedEventCount) {
      return { inherited: number(inheritedEventCount) ?? 0, records: [], dropped: 0 };
    },
    apply(state, event) {
      if (event.seq < state.inherited) return state;
      const selected = selectEvent(event);
      if (!selected) return state;
      const excess = Math.max(0, state.records.length + 1 - limit);
      return { inherited: state.inherited,
        records: [...state.records.slice(excess), selected], dropped: state.dropped + excess };
    },
  };
}
