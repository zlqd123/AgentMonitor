"""Bounded, hashed-only hints linking hook calls to exact V1 wait bindings."""
from __future__ import annotations

MAX_BINDINGS = 4096


def _database(queue):
    db = getattr(queue, "db", None)
    if db is None:
        return None
    db.execute(
        "CREATE TABLE IF NOT EXISTS source_hook_waits ("
        "run TEXT NOT NULL, correlation TEXT NOT NULL, kind TEXT NOT NULL, "
        "request TEXT NOT NULL, turn TEXT NOT NULL, ambiguous INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY(run,correlation,kind))"
    )
    db.execute(
        "CREATE TRIGGER IF NOT EXISTS bound_source_hook_waits AFTER INSERT ON source_hook_waits "
        f"WHEN (SELECT count(*) FROM source_hook_waits)>{MAX_BINDINGS} BEGIN "
        "DELETE FROM source_hook_waits WHERE (run,correlation) IN "
        "(SELECT run,correlation FROM source_hook_waits ORDER BY rowid LIMIT 1); END"
    )
    return db


def lookup_waits(queue, run, correlation, request=None, turn=None):
    if not correlation:
        return []
    db = _database(queue)
    if db is None:
        return []
    rows = db.execute(
        "SELECT request,turn,kind,ambiguous FROM source_hook_waits WHERE run=? AND correlation=?",
        (run, correlation),
    ).fetchall()
    if request:
        rows = [row for row in rows if row[0] == request]
    if turn:
        rows = [row for row in rows if row[1] == turn]
    if any(row[3] for row in rows) or len({row[1] for row in rows}) != 1:
        return []
    return [row[:3] for row in rows]


def remember_wait(queue, event, correlation):
    """Store only after event commit; missing hints leave waits open after a crash.

    One atomic UPSERT marks reused call bindings ambiguous permanently while
    retained. No read-modify-write race or nested Outbox transaction is needed.
    Old entries are evicted as whole correlation groups, never as partial waits.
    """
    if not event or not correlation:
        return
    payload = event["payload"]
    if not payload["request_id"]:
        return
    db = _database(queue)
    if db is None:
        return
    db.execute(
        "INSERT INTO source_hook_waits(run,correlation,kind,request,turn) VALUES(?,?,?,?,?) "
        "ON CONFLICT(run,correlation,kind) DO UPDATE SET ambiguous="
        "(source_hook_waits.ambiguous OR source_hook_waits.request!=excluded.request "
        "OR source_hook_waits.turn!=excluded.turn)",
        (payload["run_id"], correlation, event["event_type"],
         payload["request_id"], payload["turn_id"]),
    )
