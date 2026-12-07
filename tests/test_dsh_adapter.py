"""DSH durable metadata maps to real sources without inventing wait/completion."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collector.adapters import dsh_hook
from collector.outbox import Outbox
from collector.redactor import Redactor
from shared.protocol import Reducer, validate_event

PRIVATE = "/private/DSH_SYNTHETIC_DO_NOT_EXPORT"
SECRET = "Bearer synthetic-not-a-credential"
NOW = "2026-12-06T12:00:00Z"


def record(seq, event_type, **data):
    return {"session_id": PRIVATE, "seq": seq, "cwd": PRIVATE,
            "event": {"type": event_type, "data": data}}


def events(queue):
    return [json.loads(row[0]) for row in queue.db.execute("SELECT body FROM queue ORDER BY position")]


def snapshot(queue):
    reducer = Reducer()
    for event in events(queue):
        validate_event(event)
        reducer.apply_event(event)
    return reducer.build_snapshot(NOW)


@pytest.mark.parametrize(("name", "data", "kind"), [
    ("turn/start", {"turn": 0}, "turn.started"),
    ("turn/end", {"turn": 0, "reason": "completed"}, "turn.ended"),
    ("tool/call", {"turn": 0, "callId": "call-1", "name": "ops_bash", "arguments": SECRET}, "tool.started"),
    ("tool/result", {"turn": 0, "message": {"toolCallId": "call-1", "isError": False, "content": SECRET}}, "tool.finished"),
    ("tool/result", {"turn": 0, "message": {"toolCallId": "call-1", "isError": True, "content": SECRET}}, "tool.failed"),
    ("approval/asked", {"id": "approval-1", "toolName": "ops_bash", "reason": SECRET}, "approval.requested"),
])
def test_verified_durable_events_are_redacted_and_real_source(name, data, kind):
    body = record(1, name, **data)
    body["transcript_path"] = PRIVATE
    before = deepcopy(body)
    with Outbox(":memory:") as queue:
        event = dsh_hook.observe(body, Redactor(), queue)
        validate_event(event)
        assert event["event_type"] == kind
        assert event["payload"]["source"] == "dsh"
        assert event["payload"]["capabilities"] == {"approval_wait": "supported", "parent_relation": "unsupported"}
        assert event["payload"]["task_id"] is None
        wire = json.dumps(events(queue))
        for forbidden in (PRIVATE, SECRET, "arguments", "content", "transcript_path", "reason"):
            assert forbidden not in wire
        assert body == before


def test_turn_end_never_task_success_and_tool_error_never_fails_turn():
    with Outbox(":memory:") as queue:
        dsh_hook.observe(record(1, "turn/start", turn=0), Redactor(), queue)
        dsh_hook.observe(record(2, "tool/result", turn=0,
                               message={"toolCallId": "call", "isError": True}), Redactor(), queue)
        assert snapshot(queue)["runs"][0]["work_state"] == "running"
        dsh_hook.observe(record(3, "turn/end", turn=0, reason="completed"), Redactor(), queue)
        assert snapshot(queue)["runs"][0]["work_state"] == "turn_ended"
        assert not any(event["event_type"] == "run.completed" for event in events(queue))


@pytest.mark.parametrize("outcome", dsh_hook.APPROVAL_OUTCOMES)
def test_approval_id_resolves_only_original_turn_after_restart(outcome, tmp_path):
    path = tmp_path / "outbox.sqlite"
    with Outbox(path) as queue:
        dsh_hook.observe(record(1, "turn/start", turn=0), Redactor(), queue)
        wait = dsh_hook.observe(record(2, "approval/asked", id="approval-1"), Redactor(), queue)
        dsh_hook.observe(record(3, "approval/decided", id="other", outcome=outcome), Redactor(), queue)
        assert len(snapshot(queue)["pending_items"]) == 1
    with Outbox(path) as queue:
        newer = dsh_hook.observe(record(4, "turn/start", turn=1), Redactor(), queue)
        resolved = dsh_hook.observe(record(5, "approval/decided", id="approval-1", outcome=outcome), Redactor(), queue)
        assert resolved["event_type"] == "approval.resolved"
        assert resolved["payload"]["turn_id"] == wait["payload"]["turn_id"]
        assert resolved["payload"]["request_id"] == wait["payload"]["request_id"]
        snap = snapshot(queue)
        assert snap["pending_items"] == []
        assert snap["runs"][0]["turn_id"] == newer["payload"]["turn_id"]


def test_replayed_approval_request_never_recreates_pending():
    with Outbox(":memory:") as queue:
        event = dsh_hook.observe({**record(1, "approval/asked", id="historic"), "replay": True}, Redactor(), queue)
        assert event["event_type"] == "run.observed"
        assert snapshot(queue)["pending_items"] == []
        decided = dsh_hook.observe(record(2, "approval/decided", id="historic", outcome="allowed-once"), Redactor(), queue)
        assert decided["event_type"] == "run.observed"
        assert snapshot(queue)["pending_items"] == []


def test_tool_name_and_question_mark_do_not_prove_user_wait_or_subagent_relation():
    with Outbox(":memory:") as queue:
        call = dsh_hook.observe(record(1, "tool/call", turn=0, callId="call-1",
                                      name="ask_user_question", arguments="Question?"), Redactor(), queue)
        assert call["event_type"] == "tool.started"
        reply = dsh_hook.observe(record(2, "user/message", source={
            "kind": "user-question-reply", "callId": "call-1", "outcome": "answered"},
            content=SECRET), Redactor(), queue)
        assert reply["event_type"] == "run.observed"
        assert snapshot(queue)["pending_items"] == []
        assert dsh_hook.observe(record(3, "subagent/descriptor", parentId="x"), Redactor(), queue) is None
        assert call["payload"]["parent_run_id"] is None


@pytest.mark.parametrize("change", [
    {"seq": 0}, {"seq": -1}, {"seq": True}, {"seq": "1"}, {"session_id": ""},
    {"session_id": 1}, {"replay": "true"}, {"event": []},
    {"event": {"type": "turn/start", "data": {"turn": True}}},
    {"event": {"type": "approval/decided", "data": {"id": "a", "outcome": "allow"}}},
])
def test_malformed_metadata_is_not_accepted(change):
    with Outbox(":memory:") as queue:
        with pytest.raises(ValueError, match="invalid_record"):
            dsh_hook.observe({**record(1, "turn/start", turn=0), **change}, Redactor(), queue)
        assert events(queue) == []


def test_replay_terminal_events_are_silent_and_duplicate_preserves_first_flag():
    with Outbox(":memory:") as queue:
        start = dsh_hook.observe({**record(1, "turn/start", turn=0), "replay": True}, Redactor(), queue)
        end_body = {**record(2, "turn/end", turn=0, reason="completed"), "replay": True}
        end = dsh_hook.observe(end_body, Redactor(), queue)
        assert start["is_replay"] is end["is_replay"] is True
        reducer = Reducer()
        for event in events(queue):
            assert reducer.apply_event(event).should_alert is False
        assert dsh_hook.observe({**end_body, "replay": False}, Redactor(), queue) == end
        live = dsh_hook.observe(record(3, "turn/start", turn=1), Redactor(), queue)
        assert "is_replay" not in live
        assert dsh_hook.observe({**record(3, "turn/start", turn=1), "replay": True}, Redactor(), queue) == live


def test_native_observation_id_is_session_scoped_and_survives_ack(tmp_path):
    path = tmp_path / "outbox.sqlite"
    body = record(1, "turn/start", turn=0)
    with Outbox(path) as queue:
        first = dsh_hook.observe(body, Redactor(), queue)
        assert dsh_hook.observe(body, Redactor(), queue) == first
        queue.acknowledge(first["event_id"])
    with Outbox(path) as queue:
        assert dsh_hook.observe(body, Redactor(), queue) == first
        assert events(queue) == []
        other = dsh_hook.observe({**body, "session_id": "other-session"}, Redactor(), queue)
        assert other["event_id"] != first["event_id"]
