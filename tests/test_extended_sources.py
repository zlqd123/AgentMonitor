"""Real sources stay distinct through validation, reduction and compatibility output."""
from copy import deepcopy
import ast
import json
from pathlib import Path
import sys

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collector.outbox import Outbox
from collector.redactor import Redactor
from collector.sender import Sender
from shared.protocol import (
    SOURCES, Reducer, project_event_for_features, project_snapshot_for_features,
    strip_telemetry_fields_event, validate_event,
)

SOURCES_EXPECTED = ("codex_cli", "codex_desktop", "antigravity", "claude_code",
                    "dsh", "zcode", "workbuddy")
NEW_SOURCES = ("dsh", "zcode", "workbuddy")
NOW = "2026-12-06T08:00:00Z"


def _event(queue, source, **extras):
    identity = Redactor().independent(source, "synthetic-session", None)
    return queue.emit("turn.started", dict(identity, turn_id="turn-1", request_id=None, **extras))


@pytest.mark.parametrize("source", SOURCES_EXPECTED)
def test_every_source_validates_and_reduces_without_identity_loss(source):
    schema = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
    assert SOURCES == SOURCES_EXPECTED == tuple(schema["$defs"]["Source"]["enum"])
    with Outbox(":memory:") as queue:
        event = _event(queue, source)
    validate_event(event)
    Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/MonitorEvent"}).validate(event)
    reducer = Reducer()
    reducer.apply_event(event)
    snapshot = reducer.build_snapshot(NOW)
    assert snapshot["runs"][0]["source"] == source
    assert snapshot["runs"][0]["work_state"] == "running"
    Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/MonitorSnapshot"}).validate(snapshot)


@pytest.mark.parametrize("source", NEW_SOURCES)
@pytest.mark.parametrize("features", [set(), {"display_titles"}, {"live_telemetry"},
                                     {"display_titles", "live_telemetry"}])
def test_new_source_never_impersonates_codex_during_feature_projection(source, features):
    with Outbox(":memory:") as queue:
        event = _event(queue, source, activity="thinking", run_title="Synthetic task")
    reducer = Reducer()
    reducer.apply_event(event)
    snapshot = reducer.build_snapshot(NOW)
    before = deepcopy((event, snapshot))
    projected = project_event_for_features(event, features)
    projected_snapshot = project_snapshot_for_features(snapshot, features)
    assert projected["payload"]["source"] == source
    assert projected_snapshot["runs"][0]["source"] == source
    assert strip_telemetry_fields_event(event)["payload"]["source"] == source
    assert (event, snapshot) == before
    validate_event(projected)


def test_existing_claude_legacy_compatibility_is_preserved():
    with Outbox(":memory:") as queue:
        event = _event(queue, "claude_code")
    assert project_event_for_features(event, set())["payload"]["source"] == "codex_cli"
    assert project_event_for_features(event, {"live_telemetry"})["payload"]["source"] == "claude_code"


@pytest.mark.parametrize("source", NEW_SOURCES)
def test_sender_422_retries_keep_new_source_and_original_outbox_bytes(source):
    calls = []
    statuses = iter([422, 422, 200])
    def post(batch):
        calls.append(deepcopy(batch))
        return next(statuses)
    with Outbox(":memory:") as queue:
        event = _event(queue, source, activity="thinking", run_title="Synthetic title")
        sender = Sender(queue, post)
        assert sender.tick()
    assert len(calls) == 3
    for call in calls:
        observed = call["events"][0]
        assert observed["event_id"] == event["event_id"]
        assert observed["payload"]["source"] == source
    assert calls[0]["events"][0] == event
    assert "activity" not in calls[1]["events"][0]["payload"]
    assert "run_title" not in calls[2]["events"][0]["payload"]


@pytest.mark.parametrize("source", NEW_SOURCES)
def test_new_source_usage_summary_uses_same_closed_validation(source):
    summary = {"captured_at": NOW, "sources": [{"source": source, "today_total_tokens": 5}]}
    with Outbox(":memory:") as queue:
        event = queue.emit("collector.heartbeat", {"status": "alive", "usage_summary": summary})
    validate_event(event)
    bad = deepcopy(event)
    bad["payload"]["usage_summary"]["sources"][0]["source"] = "codebuddy_guessed"
    with pytest.raises(ValueError, match="Invalid V1"):
        validate_event(bad)


def test_unknown_source_is_still_rejected():
    with Outbox(":memory:") as queue:
        event = _event(queue, "codex_cli")
    event["payload"]["source"] = "arbitrary-agent"
    with pytest.raises(ValueError, match="Invalid V1"):
        validate_event(event)


def test_changed_shared_sources_are_python_310_syntax_and_small():
    for relative in ("shared/protocol/__init__.py", "shared/protocol/telemetry.py",
                     "collector/adapters/zcode_hook.py", "collector/adapters/workbuddy_hook.py",
                     "collector/adapters/_hook_state.py", "collector/hook_cli.py",
                     "collector/adapters/dsh_hook.py", "collector/dsh_bridge.py"):
        text = (ROOT / relative).read_text(encoding="utf-8")
        ast.parse(text, feature_version=(3, 10))
        assert len(text.splitlines()) <= 500
