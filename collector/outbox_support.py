"""Small durable outbox helpers; never derive observation identity from event bodies."""
from contextlib import nullcontext
import hashlib
import json


def observe_once(queue, identity, kind, observation_id, kwargs):
    if not isinstance(observation_id, str) or not observation_id or len(observation_id) > 512:
        raise ValueError("Invalid observation identifier")
    scoped = [identity.get("source"), identity.get("run_id"), kind, observation_id]
    key = hashlib.sha256(json.dumps(scoped, ensure_ascii=True).encode()).hexdigest()
    with nullcontext() if queue.db.in_transaction else queue.transaction():
        queue.db.execute("CREATE TABLE IF NOT EXISTS observation_receipts "
                         "(position INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, body TEXT NOT NULL)")
        row = queue.db.execute("SELECT body FROM observation_receipts WHERE id=?", (key,)).fetchone()
        if row:
            return json.loads(row[0])
        event = queue._observe_hook(identity, kind, _inside_transaction=True, **kwargs)
        if event is not None:
            queue.db.execute("INSERT INTO observation_receipts(id,body) VALUES(?,?)",
                             (key, json.dumps(event, separators=(",", ":"), sort_keys=True)))
            capacity = max(128, min(8192, queue.capacity * 2))
            queue.db.execute("DELETE FROM observation_receipts WHERE position NOT IN "
                             "(SELECT position FROM observation_receipts ORDER BY position DESC LIMIT ?)",
                             (capacity,))
        return event


def quarantine_many(queue, event_ids, *, status):
    """Move only individually rejected safe events aside, retaining a bounded audit."""
    if status not in (400, 413, 422):
        raise ValueError("Only permanent format rejections may be quarantined")
    with queue.transaction():
        for event_id in event_ids:
            row = queue.db.execute("SELECT position,id,body FROM queue WHERE id=?", (event_id,)).fetchone()
            if row:
                queue.db.execute("INSERT INTO quarantined_queue VALUES(?,?,?,?)",
                                 (*row, f"Relay permanently rejected event (HTTP {status})"))
                queue.db.execute("DELETE FROM queue WHERE id=?", (event_id,))
                queue._count("quarantined_permanent")
        queue.db.execute("DELETE FROM quarantined_queue WHERE rowid NOT IN "
                         "(SELECT rowid FROM quarantined_queue ORDER BY rowid DESC LIMIT ?)",
                         (queue.capacity,))
        queue._refresh_flight()
        queue.defer(0, 0)
