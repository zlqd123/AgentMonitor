"""Whitelisted DSH durable observations; no prompts, transcripts or control paths."""
from __future__ import annotations

from collector.activity import ACTIVITY_KINDS
from collector.adapters._hook_state import lookup_waits, remember_wait
from collector.redactor import alias

DSH_SOURCE = "dsh"
APPROVAL_OUTCOMES = ("allowed-once", "rejected", "cancelled", "unavailable")
EVENT_TYPES = ("turn/start", "turn/end", "tool/call", "tool/result",
               "approval/asked", "approval/decided", "user/message")


def _text(value):
    return value if isinstance(value, str) and 0 < len(value) <= 512 else None


def validate_record(record):
    if not isinstance(record, dict) or not _text(record.get("session_id")):
        raise ValueError("invalid_record")
    seq = record.get("seq")
    if type(seq) is not int or not 1 <= seq <= 9007199254740991:
        raise ValueError("invalid_record")
    event = record.get("event")
    if not isinstance(event, dict) or not _text(event.get("type")) or not isinstance(event.get("data"), dict):
        raise ValueError("invalid_record")
    if "replay" in record and type(record["replay"]) is not bool:
        raise ValueError("invalid_record")
    return record["session_id"], seq, event["type"], event["data"]


def _turn(session, data):
    turn = data.get("turn")
    if type(turn) is not int or not 0 <= turn <= 9007199254740991:
        raise ValueError("invalid_record")
    return alias("turn", DSH_SOURCE, session, str(turn))


def observe(record, redactor, queue, *, activity_classifier=None):
    """Observe bridge JSONL metadata. Sequence is native zero-based seq plus one.

    No user-question waits are inferred from tool names. Their public projection
    must be integrated explicitly before input-wait coverage can be advertised.
    Parent/subagent relationships are unsupported until verified separately.
    """
    session, seq, name, data = validate_record(record)
    if name not in EVENT_TYPES:
        return None
    identity, project_name = redactor.independent_with_project_name(DSH_SOURCE, session, record.get("cwd"))
    identity["capabilities"] = {"approval_wait": "supported", "parent_relation": "unsupported"}
    if project_name:
        identity["project_name"] = project_name
    observation = alias("dsh", session, str(seq))
    turn = request = correlation = error = None
    kind = "run.observed"
    if name in ("turn/start", "turn/end", "tool/call", "tool/result"):
        turn = _turn(session, data)
        if name == "turn/start":
            kind = "turn.started"
            identity["activity"] = "thinking"
        elif name == "turn/end":
            kind = "turn.ended"
        elif name == "tool/call":
            if not _text(data.get("callId")) or not _text(data.get("name")):
                raise ValueError("invalid_record")
            kind = "tool.started"
            if activity_classifier is not None:
                classified = activity_classifier(data["name"], {})
                if isinstance(classified, (list, tuple)) and len(classified) == 2 and classified[0] in ACTIVITY_KINDS:
                    identity["activity"] = classified[0]
        else:
            message = data.get("message")
            if not isinstance(message, dict) or not _text(message.get("toolCallId")):
                raise ValueError("invalid_record")
            if "isError" in message and type(message["isError"]) is not bool:
                raise ValueError("invalid_record")
            kind = "tool.failed" if message.get("isError") is True else "tool.finished"
            error = "other" if kind == "tool.failed" else None
    elif name.startswith("approval/"):
        native_id = _text(data.get("id"))
        if not native_id:
            raise ValueError("invalid_record")
        request = alias("request", DSH_SOURCE, session, native_id)
        correlation = alias("approval", DSH_SOURCE, session, native_id)
        if name == "approval/asked":
            # Reconstructing a historic promise must not manufacture live waits.
            kind = "run.observed" if record.get("replay", False) else "approval.requested"
        else:
            if data.get("outcome") not in APPROVAL_OUTCOMES:
                raise ValueError("invalid_record")
            rows = lookup_waits(queue, identity["run_id"], correlation, request)
            if rows:
                turn = rows[0][1]
                kind = "approval.resolved"
    else:
        # The native source tag proves a reply, but input waits require the
        # userQuestions projection. Do not invent a waiting request to resolve.
        source = data.get("source")
        if not isinstance(source, dict) or source.get("kind") != "user-question-reply":
            return None
        if source.get("outcome") != "answered" or not _text(source.get("callId")):
            raise ValueError("invalid_record")

    event = queue.observe_hook(identity, kind, turn=turn, request=request, error=error,
                               new_turn=name == "turn/start", observation_id=observation,
                               is_replay=record.get("replay", False))
    if kind == "approval.requested":
        remember_wait(queue, event, correlation)
    return event
