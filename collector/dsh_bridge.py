"""Local JSONL DSH bridge. Receipts acknowledge durable observation commits only."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collector.activity import classify_tool_activity
from collector.adapters import dsh_hook
from collector.outbox import Outbox
from collector.redactor import Redactor, alias

MAX_LINE_BYTES = 1024 * 1024
MAX_RECEIPTS = 8192


def _tables(queue):
    queue.db.execute("CREATE TABLE IF NOT EXISTS dsh_bridge_cursors (session TEXT PRIMARY KEY,seq INTEGER NOT NULL)")
    queue.db.execute(
        "CREATE TABLE IF NOT EXISTS dsh_bridge_receipts (position INTEGER PRIMARY KEY,"
        "session TEXT NOT NULL,seq INTEGER NOT NULL,event_id TEXT,skipped INTEGER NOT NULL,UNIQUE(session,seq))"
    )


class _QueueFull(Exception):
    pass


def accept_record(record, redactor, queue):
    """Atomically commit an observation, bindings and receipt before acknowledging.

    Host sends native zero-based event.seq + 1 and delivers each session in
    sequence order. Receipts retain 8192 entries; expired historical sequences
    fail explicitly instead of recreating observations outside the dedup window.
    """
    try:
        session, seq, _, _ = dsh_hook.validate_record(record)
        session_key = alias("dsh-session", session)
        with queue.transaction():
            _tables(queue)
            row = queue.db.execute(
                "SELECT event_id,skipped FROM dsh_bridge_receipts WHERE session=? AND seq=?",
                (session_key, seq),
            ).fetchone()
            if row:
                result = {"ok": True, "session_id": session, "seq": seq, "event_id": row[0]}
                if row[1]:
                    result["skipped"] = True
                return result
            cursor = queue.db.execute("SELECT seq FROM dsh_bridge_cursors WHERE session=?", (session_key,)).fetchone()
            if cursor and seq <= cursor[0]:
                return {"ok": False, "error": "replay_window_exceeded"}
            event = dsh_hook.observe(record, redactor, queue, activity_classifier=classify_tool_activity)
            skipped = event is None
            source = record["event"]["data"].get("source")
            ignored_message = record["event"]["type"] == "user/message" and (
                not isinstance(source, dict) or source.get("kind") != "user-question-reply")
            if skipped and record["event"]["type"] in dsh_hook.EVENT_TYPES and not ignored_message:
                raise _QueueFull()
            event_id = event["event_id"] if event else None
            queue.db.execute("INSERT INTO dsh_bridge_receipts(session,seq,event_id,skipped) VALUES(?,?,?,?)",
                             (session_key, seq, event_id, int(skipped)))
            queue.db.execute("INSERT INTO dsh_bridge_cursors VALUES(?,?) ON CONFLICT(session) DO UPDATE SET seq=max(seq,excluded.seq)",
                             (session_key, seq))
            queue.db.execute("DELETE FROM dsh_bridge_receipts WHERE position NOT IN "
                             "(SELECT position FROM dsh_bridge_receipts ORDER BY position DESC LIMIT ?)", (MAX_RECEIPTS,))
        result = {"ok": True, "session_id": session, "seq": seq, "event_id": event_id}
        if skipped:
            result["skipped"] = True
        return result
    except _QueueFull:
        return {"ok": False, "error": "queue_full"}
    except ValueError:
        return {"ok": False, "error": "invalid_record"}
    except (sqlite3.Error, OSError):
        return {"ok": False, "error": "storage_unavailable"}
    except Exception:
        return {"ok": False, "error": "observation_failed"}


def _write(output, result):
    line = json.dumps(result, ensure_ascii=True, separators=(",", ":")) + "\n"
    if hasattr(output, "buffer"):
        output.buffer.write(line.encode("utf-8"))
    else:
        output.write(line)
    output.flush()


def serve(input_stream, output, redactor, queue):
    while True:
        line = input_stream.readline(MAX_LINE_BYTES + 1)
        if not line:
            return 0
        if len(line) > MAX_LINE_BYTES:
            while line and not line.endswith(b"\n"):
                line = input_stream.readline(MAX_LINE_BYTES + 1)
            _write(output, {"ok": False, "error": "line_too_large"})
            continue
        try:
            record = json.loads(line)
        except (ValueError, UnicodeError):
            _write(output, {"ok": False, "error": "invalid_json"})
            continue
        _write(output, accept_record(record, redactor, queue))


def main(arguments=None):
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    try:
        if len(arguments) != 4 or set(arguments[::2]) != {"--db", "--mapping"}:
            raise ValueError("Invalid arguments")
        options = dict(zip(arguments[::2], arguments[1::2]))
        redactor = Redactor.load(options["--mapping"])
        with Outbox(options["--db"], redactor.config.get("max_queue_size", 4096)) as queue:
            return serve(sys.stdin.buffer, sys.stdout, redactor, queue)
    except Exception:
        _write(sys.stdout, {"ok": False, "error": "configuration_unavailable"})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
