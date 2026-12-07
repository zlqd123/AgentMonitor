"""DSH local bridge commits before ACK, stays private, and fails explicitly."""
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collector import dsh_bridge
from collector.outbox import Outbox
from collector.redactor import Redactor

PRIVATE = "/private/DSH_BRIDGE_SYNTHETIC"


def record(seq=1, session=PRIVATE, name="turn/start", **data):
    if not data:
        data = {"turn": 0}
    return {"session_id": session, "seq": seq, "event": {"type": name, "data": data}}


def queued(queue):
    return [json.loads(row[0]) for row in queue.db.execute("SELECT body FROM queue ORDER BY position")]


def test_ack_exists_only_after_event_and_receipt_are_durable(tmp_path):
    path = tmp_path / "queue.sqlite"
    with Outbox(path) as queue:
        receipt = dsh_bridge.accept_record(record(), Redactor(), queue)
        assert receipt["ok"] is True and receipt["seq"] == 1
        with closing(sqlite3.connect(path)) as observer:
            event = json.loads(observer.execute("SELECT body FROM queue").fetchone()[0])
            assert event["event_id"] == receipt["event_id"]
            assert observer.execute("SELECT event_id FROM dsh_bridge_receipts").fetchone()[0] == event["event_id"]
            for table in ("queue", "dsh_bridge_receipts", "dsh_bridge_cursors"):
                assert PRIVATE not in str(observer.execute("SELECT * FROM " + table).fetchall())
        queue.acknowledge(receipt["event_id"])
    with Outbox(path) as queue:
        assert dsh_bridge.accept_record(record(), Redactor(), queue) == receipt
        assert queued(queue) == []


def test_failed_receipt_insert_rolls_back_event_state_and_ack(tmp_path, monkeypatch):
    path = tmp_path / "queue.sqlite"
    from contextlib import contextmanager
    original = Outbox.transaction
    @contextmanager
    def failing_transaction(self):
        with original(self):
            yield
            raise sqlite3.OperationalError("private detail must not escape")
    with Outbox(path) as queue:
        dsh_bridge._tables(queue)
        with monkeypatch.context() as patch:
            patch.setattr(Outbox, "transaction", failing_transaction)
            result = dsh_bridge.accept_record(record(), Redactor(), queue)
        assert result == {"ok": False, "error": "storage_unavailable"}
        assert queued(queue) == []
        assert queue.db.execute("SELECT count(*) FROM dsh_bridge_receipts").fetchone()[0] == 0
        assert queue.db.execute("SELECT count(*) FROM hook_sessions").fetchone()[0] == 0
        receipt = dsh_bridge.accept_record(record(), Redactor(), queue)
        assert receipt["ok"] is True
        assert len(queued(queue)) == 1


def test_storage_lock_returns_safe_error_without_ack(tmp_path):
    path = tmp_path / "queue.sqlite"
    with Outbox(path) as queue, closing(sqlite3.connect(path)) as lock:
        dsh_bridge._tables(queue)
        lock.execute("BEGIN IMMEDIATE")
        assert dsh_bridge.accept_record(record(), Redactor(), queue) == {
            "ok": False, "error": "storage_unavailable"}
        assert queued(queue) == []
        lock.rollback()
        assert dsh_bridge.accept_record(record(), Redactor(), queue)["ok"] is True


def test_outbox_full_is_not_a_success_ack():
    with Outbox(":memory:", max_queue_size=1) as queue:
        first = record(name="approval/asked", id="approval-1")
        assert dsh_bridge.accept_record(first, Redactor(), queue)["ok"] is True
        failed = dsh_bridge.accept_record(record(2, name="turn/end", turn=0), Redactor(), queue)
        assert failed == {"ok": False, "error": "queue_full"}
        assert queue.db.execute("SELECT count(*) FROM dsh_bridge_receipts").fetchone()[0] == 1
        reply = record(2, name="user/message", source={
            "kind": "user-question-reply", "callId": "call-1", "outcome": "answered"})
        assert dsh_bridge.accept_record(reply, Redactor(), queue) == {"ok": False, "error": "queue_full"}
        ignored = record(2, name="user/message", source={"kind": "human"})
        assert dsh_bridge.accept_record(ignored, Redactor(), queue)["skipped"] is True


def test_unknown_metadata_is_explicitly_skipped_and_durable():
    with Outbox(":memory:") as queue:
        body = record(name="subagent/descriptor", parentId=PRIVATE)
        result = dsh_bridge.accept_record(body, Redactor(), queue)
        assert result == {"ok": True, "session_id": PRIVATE, "seq": 1, "event_id": None, "skipped": True}
        assert dsh_bridge.accept_record(body, Redactor(), queue) == result
        assert queued(queue) == []


def test_global_receipt_eviction_is_explicit_and_other_sessions_continue(monkeypatch):
    monkeypatch.setattr(dsh_bridge, "MAX_RECEIPTS", 3)
    with Outbox(":memory:") as queue:
        for index in range(4):
            result = dsh_bridge.accept_record(record(session=f"session-{index}"), Redactor(), queue)
            assert result["ok"] is True
        assert queue.db.execute("SELECT count(*) FROM dsh_bridge_receipts").fetchone()[0] == 3
        before = queued(queue)
        expired = dsh_bridge.accept_record(record(session="session-0"), Redactor(), queue)
        assert expired == {"ok": False, "error": "replay_window_exceeded"}
        assert queued(queue) == before
        assert dsh_bridge.accept_record(record(2, session="session-1", name="turn/end", turn=0), Redactor(), queue)["ok"] is True
        assert dsh_bridge.accept_record(record(session="new-session"), Redactor(), queue)["ok"] is True


@pytest.mark.parametrize("body", [None, [], {}, {"session_id": PRIVATE, "seq": True},
                                    record(seq=0), {**record(), "replay": 1}])
def test_bad_record_never_acknowledges_private_identity(body):
    with Outbox(":memory:") as queue:
        result = dsh_bridge.accept_record(body, Redactor(), queue)
        assert result == {"ok": False, "error": "invalid_record"}
        assert PRIVATE not in json.dumps(result)
        assert queued(queue) == []


def test_jsonl_bounds_drain_one_bad_line_and_continue():
    valid = json.dumps(record()).encode() + b"\n"
    stream = io.BytesIO(b"invalid-json\n" + b"x" * (dsh_bridge.MAX_LINE_BYTES + 3) + b"\n" + valid)
    output = io.StringIO()
    with Outbox(":memory:") as queue:
        assert dsh_bridge.serve(stream, output, Redactor(), queue) == 0
        results = [json.loads(line) for line in output.getvalue().splitlines()]
        assert results[0] == {"ok": False, "error": "invalid_json"}
        assert results[1] == {"ok": False, "error": "line_too_large"}
        assert results[2]["ok"] is True
        assert len(queued(queue)) == 1


def test_cli_jsonl_restarts_deduplicate_and_fixed_configuration_error(tmp_path):
    database = tmp_path / "outbox.sqlite"
    mapping = tmp_path / "mapping.json"
    mapping.write_text("{}", encoding="utf-8")
    command = [sys.executable, "-IB", str(ROOT / "collector/dsh_bridge.py"),
               "--db", str(database), "--mapping", str(mapping)]
    body = json.dumps(record()).encode() + b"\n"
    first = subprocess.run(command, input=body, capture_output=True, timeout=5)
    second = subprocess.run(command, input=body, capture_output=True, timeout=5)
    assert first.returncode == second.returncode == 0
    assert first.stderr == second.stderr == b""
    assert json.loads(first.stdout) == json.loads(second.stdout)
    assert b"\r\n" not in first.stdout
    with Outbox(database) as queue:
        assert len(queued(queue)) == 1
    bad = subprocess.run(command[:-4], input=body, capture_output=True, timeout=5)
    assert bad.returncode == 2 and bad.stderr == b""
    assert json.loads(bad.stdout) == {"ok": False, "error": "configuration_unavailable"}
