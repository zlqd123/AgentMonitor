"""ZCode stdin hooks: observe only; never return control decisions or raw content."""
from __future__ import annotations

from collector.activity import ACTIVITY_KINDS, sanitize_activity_detail
from collector.adapters._hook_state import lookup_waits, remember_wait
from collector.redactor import alias

ZCODE_SOURCE = "zcode"
HOOK_EVENTS = {
    "SessionStart": "run.started", "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started", "PermissionRequest": "approval.requested",
    "PostToolUse": "tool.finished", "PostToolUseFailure": "tool.failed",
    # ZCode invokes Stop before other hooks can request continuation.
    "Stop": "run.observed",
}
ERROR_CODES = ("timeout", "nonzero_exit", "denied", "unavailable", "other")


def _field(record, snake, camel=None):
    return record.get(snake, record.get(camel)) if camel else record.get(snake)


def _text(value):
    return value if isinstance(value, str) and value else None


def _tool_error(record):
    result = _field(record, "tool_response", "toolResponse")
    for fields in (result if isinstance(result, dict) else {}, record):
        code = _field(fields, "error_code", "errorCode")
        if code in ERROR_CODES:
            return code
        if _field(fields, "timed_out", "timedOut") is True:
            return "timeout"
        exit_code = _field(fields, "exit_code", "exitCode")
        if type(exit_code) is int and exit_code != 0:
            return "nonzero_exit"
        if (fields.get("isError") is True or fields.get("is_error") is True
                or fields.get("success") is False or fields.get("error")):
            return "other"
    return None


def observation_id(record, source, session, name):
    """Only explicit observation/call IDs deduplicate; never hash prompt/tool bodies."""
    event_id = _text(_field(record, "event_id", "eventId"))
    if event_id:
        return alias("hook", source, session, name, event_id)
    seq = _field(record, "event_seq", "eventSeq")
    if type(seq) is int and seq >= 0:
        return alias("hook", source, session, name, str(seq))
    call = _text(_field(record, "tool_use_id", "toolUseId"))
    if not call and name == "PermissionRequest":
        call = _text(_field(record, "request_id", "requestId"))
    if call and name in ("PreToolUse", "PermissionRequest", "PostToolUse", "PostToolUseFailure"):
        turn = _text(_field(record, "turn_id", "turnId")) or "no-explicit-turn"
        return alias("hook", source, session, name, turn, call)
    return None


def _apply_activity(identity, name, kind, tool, activity_classifier):
    if activity_classifier is None:
        return
    if name == "PreToolUse" and kind == "tool.started":
        # Classification is intentionally limited to the tool name. Raw arguments
        # are not required for useful coarse telemetry and never reach the queue.
        result = activity_classifier(tool, {})
        if isinstance(result, (tuple, list)) and len(result) == 2:
            activity, detail = result
            if activity in ACTIVITY_KINDS:
                identity["activity"] = activity
                clean = sanitize_activity_detail(detail)
                if clean:
                    identity["activity_detail"] = clean
    elif kind in ("turn.started", "tool.finished"):
        identity["activity"] = "thinking"


def _observe(record, redactor, queue, *, source, events, approval_wait, activity_classifier=None):
    if not isinstance(record, dict):
        return None
    session = _text(_field(record, "session_id", "sessionId"))
    name = _text(_field(record, "hook_event_name", "hookEventName"))
    kind = events.get(name)
    if not session or not kind:
        return None
    identity, project_name = redactor.independent_with_project_name(source, session, record.get("cwd"))
    identity["capabilities"] = {"approval_wait": approval_wait, "parent_relation": "unknown"}
    if project_name:
        identity["project_name"] = project_name

    raw_turn = _text(_field(record, "turn_id", "turnId"))
    turn = alias("turn", source, session, raw_turn) if raw_turn else None
    raw_request = _text(_field(record, "request_id", "requestId"))
    call = _text(_field(record, "tool_use_id", "toolUseId"))
    raw_correlation = call or raw_request
    correlation = alias("call", source, session, raw_correlation) if raw_correlation else None
    request = alias("request", source, session, raw_request or call) if (raw_request or call) else None
    tool = _text(_field(record, "tool_name", "toolName"))
    if name == "PreToolUse" and tool == "AskUserQuestion":
        kind = "reply.requested"

    error = _tool_error(record) if name in ("PostToolUse", "PostToolUseFailure") else None
    if name == "PostToolUseFailure":
        error = error or "other"
    if error:
        kind = "tool.failed"
    _apply_activity(identity, name, kind, tool, activity_classifier)

    rows = []
    is_result = name in ("PostToolUse", "PostToolUseFailure")
    if is_result:
        rows = lookup_waits(queue, identity["run_id"], correlation,
                             request if raw_request else None, turn)
        if rows and turn is None:
            turn = rows[0][1]
    stable_id = observation_id(record, source, session, name)
    extra = {"observation_id": stable_id} if stable_id else {}
    event = queue.observe_hook(identity, kind, turn=turn, request=request, error=error,
                               new_turn=name == "UserPromptSubmit", **extra)
    if kind in ("approval.requested", "reply.requested"):
        remember_wait(queue, event, correlation)

    # A matching tool result is execution evidence, not an approval decision.
    # Close only previously observed exact bindings. Failed question calls do not
    # prove a user answered; ordinary text and question marks are never examined.
    has_result = "tool_response" in record or "toolResponse" in record
    for bound_request, bound_turn, wait_kind in rows if event else ():
        if wait_kind == "reply.requested":
            if tool != "AskUserQuestion" or error or not has_result:
                continue
            resolved_kind = "reply.received"
        else:
            resolved_kind = "approval.resolved"
        resolution_id = alias("hook", stable_id, resolved_kind) if stable_id else None
        resolution_extra = {"observation_id": resolution_id} if resolution_id else {}
        queue.observe_hook(identity, resolved_kind, turn=bound_turn, request=bound_request,
                           **resolution_extra)
    return event


def observe(record, redactor, queue, *, activity_classifier=None):
    """Map official ZCode hook stdin without reading transcript or returning actions."""
    return _observe(record, redactor, queue, source=ZCODE_SOURCE, events=HOOK_EVENTS,
                    approval_wait="supported", activity_classifier=activity_classifier)
