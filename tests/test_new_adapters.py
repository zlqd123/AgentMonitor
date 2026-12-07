"""Source hooks use exact local evidence, bounded bindings and fail-open output."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import perf_counter

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collector.adapters import workbuddy_hook, zcode_hook
from collector.adapters._hook_state import MAX_BINDINGS, lookup_waits, remember_wait
from collector.outbox import Outbox
from collector.redactor import Redactor, alias
from shared.protocol import Reducer, validate_event

PRIVATE = "/private/SYNTHETIC_DO_NOT_EXPORT"
SECRET = "Bearer synthetic-never-export-value"
NOW = "2026-12-06T08:00:00Z"
ADAPTERS = (zcode_hook, workbuddy_hook)


def record(name, **extras):
    return dict(session_id=PRIVATE, hook_event_name=name, turn_id="synthetic-turn", cwd=PRIVATE,
                prompt=SECRET, transcript_path=PRIVATE + "/transcript.jsonl",
                last_assistant_message="Done? " + SECRET, tool_input={"command": SECRET}, **extras)


def redactor():
    return Redactor({"workspaces": {PRIVATE: {"project_id": "synthetic-project", "project_name": "Demo"}}})


def events(queue):
    return [json.loads(row[0]) for row in queue.db.execute("SELECT body FROM queue ORDER BY position")]


def snapshot(queue):
    reducer = Reducer()
    for event in events(queue):
        reducer.apply_event(event)
    return reducer.build_snapshot(NOW)


@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize(("name", "extra", "kind"), [
    ("SessionStart", {}, "run.started"), ("UserPromptSubmit", {}, "turn.started"),
    ("PreToolUse", {"tool_name": "Read"}, "tool.started"),
    ("PreToolUse", {"tool_name": "AskUserQuestion", "tool_use_id": "ask-1"}, "reply.requested"),
    ("PermissionRequest", {"tool_use_id": "call-1"}, "approval.requested"),
    ("PostToolUse", {}, "tool.finished"), ("PostToolUseFailure", {}, "tool.failed"),
    ("Stop", {}, "run.observed"),
])
def test_explicit_hooks_redact_raw_fields(adapter, name, extra, kind):
    with Outbox(":memory:") as queue:
        event = adapter.observe(record(name, **extra), redactor(), queue)
        validate_event(event)
        assert event["event_type"] == kind
        expected_source = "zcode" if adapter is zcode_hook else "workbuddy"
        assert event["payload"]["source"] == expected_source
        assert event["payload"]["capabilities"]["approval_wait"] == ("supported" if adapter is zcode_hook else "unknown")
        assert event["payload"]["project_name"] == "Demo"
        wire = json.dumps(events(queue))
        for forbidden in (PRIVATE, SECRET, "synthetic-turn", "tool_input", "transcript_path", "prompt"):
            assert forbidden not in wire
        assert event["payload"]["task_id"] is None


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_camelcase_fields_and_observer_does_not_read_transcript(adapter, monkeypatch):
    def forbidden_read(*args, **kwargs):
        raise AssertionError("transcript content must never be read")
    with Outbox(":memory:") as queue:
        monkeypatch.setattr(Path, "read_text", forbidden_read)
        event = adapter.observe({"sessionId": PRIVATE, "hookEventName": "PreToolUse",
                                 "turnId": "camel-turn", "toolName": "AskUserQuestion",
                                 "toolUseId": "camel-call", "transcriptPath": PRIVATE}, Redactor(), queue)
        assert event["event_type"] == "reply.requested"
        assert PRIVATE not in json.dumps(event)


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_dedup_ids_persist_after_ack_and_process_reopen(adapter, tmp_path):
    path = tmp_path / "outbox.sqlite"
    first_record = record("PreToolUse", tool_name="Read", tool_use_id="stable-call")
    with Outbox(path) as queue:
        first = adapter.observe(first_record, redactor(), queue)
        assert adapter.observe({**first_record, "prompt": "different private body"}, redactor(), queue) == first
        assert len(events(queue)) == 1
        queue.acknowledge(first["event_id"])
    with Outbox(path) as queue:
        assert adapter.observe(first_record, redactor(), queue) == first
        assert events(queue) == []
        phase = adapter.observe({**first_record, "hook_event_name": "PostToolUse"}, redactor(), queue)
        other = adapter.observe({**first_record, "session_id": "another-session"}, redactor(), queue)
        assert len({first["event_id"], phase["event_id"], other["event_id"]}) == 3


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_stable_observation_ids_never_depend_on_raw_content(adapter):
    source = "zcode" if adapter is zcode_hook else "workbuddy"
    first = record("Stop", event_id="native-observation")
    assert zcode_hook.observation_id(first, source, PRIVATE, "Stop") == zcode_hook.observation_id(
        {**first, "prompt": "changed", "tool_input": {}}, source, PRIVATE, "Stop")
    assert zcode_hook.observation_id(record("Stop"), source, PRIVATE, "Stop") is None


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_approval_result_resolves_only_bound_call_and_original_turn(adapter, tmp_path):
    path = tmp_path / "queue.sqlite"
    with Outbox(path) as queue:
        wait = adapter.observe(record("PermissionRequest", tool_use_id="call-1", request_id="approval-1"), redactor(), queue)
        adapter.observe(record("PostToolUse", tool_use_id="different-call"), redactor(), queue)
        assert len(snapshot(queue)["pending_items"]) == 1
    with Outbox(path) as queue:
        adapter.observe({**record("UserPromptSubmit"), "turn_id": "new-turn"}, redactor(), queue)
        adapter.observe({**record("PostToolUse", tool_use_id="call-1"), "turn_id": None}, redactor(), queue)
        resolved = [event for event in events(queue) if event["event_type"] == "approval.resolved"]
        assert len(resolved) == 1
        assert resolved[0]["payload"]["turn_id"] == wait["payload"]["turn_id"]
        assert resolved[0]["payload"]["request_id"] == wait["payload"]["request_id"]
        snap = snapshot(queue)
        assert snap["pending_items"] == []
        assert snap["runs"][0]["turn_id"] != wait["payload"]["turn_id"]


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_question_needs_explicit_ask_tool_and_successful_result(adapter):
    with Outbox(":memory:") as queue:
        adapter.observe(record("PreToolUse", tool_name="Read", tool_use_id="read-1"), redactor(), queue)
        adapter.observe(record("Stop"), redactor(), queue)
        assert snapshot(queue)["pending_items"] == []
        wait = adapter.observe(record("PreToolUse", tool_name="AskUserQuestion", tool_use_id="ask-1"), redactor(), queue)
        adapter.observe(record("PostToolUseFailure", tool_name="AskUserQuestion", tool_use_id="ask-1"), redactor(), queue)
        adapter.observe(record("PostToolUse", tool_name="Other", tool_use_id="ask-1", tool_response={}), redactor(), queue)
        adapter.observe(record("Stop"), redactor(), queue)
        assert len(snapshot(queue)["pending_items"]) == 1
        adapter.observe(record("PostToolUse", event_id="actual-answer", tool_name="AskUserQuestion",
                               tool_use_id="ask-1", tool_response={"answer": SECRET}), redactor(), queue)
        resolved = [event for event in events(queue) if event["event_type"] == "reply.received"]
        assert len(resolved) == 1
        assert resolved[0]["payload"]["request_id"] == wait["payload"]["request_id"]
        assert snapshot(queue)["pending_items"] == []
        assert SECRET not in json.dumps(events(queue))


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_missing_or_reused_call_identity_preserves_uncertainty(adapter):
    with Outbox(":memory:") as queue:
        adapter.observe(record("PermissionRequest"), redactor(), queue)
        adapter.observe(record("PostToolUse"), redactor(), queue)
        assert len(snapshot(queue)["pending_items"]) == 1
    with Outbox(":memory:") as queue:
        adapter.observe(record("PermissionRequest", tool_use_id="reused"), redactor(), queue)
        adapter.observe({**record("UserPromptSubmit"), "turn_id": "turn-2"}, redactor(), queue)
        adapter.observe({**record("PermissionRequest", tool_use_id="reused"), "turn_id": "turn-2"}, redactor(), queue)
        adapter.observe({**record("PostToolUse", tool_use_id="reused"), "turn_id": None}, redactor(), queue)
        assert len(snapshot(queue)["pending_items"]) == 2
        assert not any(event["event_type"] == "approval.resolved" for event in events(queue))


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_stop_is_not_completion_and_does_not_close_a_wait(adapter):
    with Outbox(":memory:") as queue:
        adapter.observe(record("PermissionRequest", tool_use_id="call-1"), redactor(), queue)
        event = adapter.observe(record("Stop"), redactor(), queue)
        assert event["event_type"] == "run.observed"
        snap = snapshot(queue)
        assert snap["runs"][0]["work_state"] == "approval_requested"
        assert len(snap["pending_items"]) == 1


def test_workbuddy_task_completed_and_session_end_have_distinct_evidence():
    with Outbox(":memory:") as queue:
        stop = workbuddy_hook.observe(record("Stop"), redactor(), queue)
        assert snapshot(queue)["runs"][0]["work_state"] == "unknown"
        ended = workbuddy_hook.observe(record("SessionEnd"), redactor(), queue)
        assert ended["event_type"] == "turn.ended"
        assert snapshot(queue)["runs"][0]["work_state"] == "turn_ended"
        completed = workbuddy_hook.observe(record("TaskCompleted"), redactor(), queue)
        assert completed["event_type"] == "run.completed"
        assert snapshot(queue)["runs"][0]["work_state"] == "completed"
        assert stop["payload"]["capabilities"] == {"approval_wait": "unknown", "parent_relation": "unknown"}
        assert zcode_hook.observe(record("TaskCompleted"), redactor(), queue) is None


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_unknown_notifications_malformed_input_and_question_marks_are_ignored(adapter):
    with Outbox(":memory:") as queue:
        for body in (None, [], "raw", {}, {"hook_event_name": "Stop"},
                     record("Notification", message="Needs approval? " + SECRET),
                     record("UnknownEvent"), {**record("Stop"), "session_id": 1}):
            assert adapter.observe(body, redactor(), queue) is None
        assert events(queue) == []


@pytest.mark.parametrize(("result", "expected"), [
    ({"timed_out": True}, "timeout"), ({"exitCode": 1}, "nonzero_exit"),
    ({"error_code": "denied"}, "denied"), ({"error": SECRET}, "other"),
])
def test_tool_failure_remains_coarse_and_does_not_fail_task(result, expected):
    with Outbox(":memory:") as queue:
        event = zcode_hook.observe(record("PostToolUseFailure", tool_response=result), redactor(), queue)
        assert event["payload"]["error_code"] == expected
        assert snapshot(queue)["runs"][0]["work_state"] == "running"
        assert SECRET not in json.dumps(events(queue))


def test_wait_hints_are_hashed_bounded_and_reused_binding_is_ambiguous():
    with Outbox(":memory:") as queue:
        for number in range(MAX_BINDINGS + 3):
            event = {"event_type": "approval.requested", "payload": {
                "run_id": alias("run", PRIVATE), "request_id": alias("request", str(number)),
                "turn_id": alias("turn", str(number))}}
            remember_wait(queue, event, alias("call", str(number)))
        assert queue.db.execute("SELECT count(*) FROM source_hook_waits").fetchone()[0] <= MAX_BINDINGS
        assert lookup_waits(queue, alias("run", PRIVATE), alias("call", "0")) == []
        stored = str(queue.db.execute("SELECT * FROM source_hook_waits").fetchall())
        assert PRIVATE not in stored


@pytest.mark.parametrize("source", ("zcode", "workbuddy", "dsh", "unrecognized"))
def test_hook_cli_is_neutral_on_invalid_and_locked_input(source, tmp_path):
    path = tmp_path / "queue.sqlite"
    config = tmp_path / "mapping.json"
    config.write_text("{}", encoding="utf-8")
    def invoke(body):
        start = perf_counter()
        process = subprocess.run([sys.executable, "-IB", str(ROOT / "collector/hook_cli.py"),
                                  source, str(path), str(config)], input=body, capture_output=True, timeout=3)
        assert (process.returncode, process.stdout, process.stderr) == (0, b"{}\n", b"")
        assert perf_counter() - start < 2
    invoke(b"invalid-json")
    invoke(json.dumps(record("Stop")).encode())
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        invoke(json.dumps(record("PermissionRequest", tool_use_id="locked")).encode())
    invoke(b"x" * (1024 * 1024 + 1))


def test_install_templates_are_fast_observation_only_and_use_expected_events():
    zcode = json.loads((ROOT / "integrations/zcode/hooks.example.json").read_text(encoding="utf-8"))
    workbuddy = json.loads((ROOT / "integrations/workbuddy/hooks.example.json").read_text(encoding="utf-8"))
    assert zcode["hooks"]["enabled"] is True
    assert set(zcode["hooks"]["events"]) == set(zcode_hook.HOOK_EVENTS)
    assert set(workbuddy["hooks"]) == {"TaskCompleted", "PermissionRequest", "Stop", "SessionEnd"}
    for groups in zcode["hooks"]["events"].values():
        handler = groups[0]["hooks"][0]
        assert handler["onError"] == "allow" and handler["timeoutMs"] <= 2000
    for source in ("zcode", "workbuddy"):
        wrapper = ROOT / "integrations" / source / "observe.py"
        result = subprocess.run([sys.executable, "-IB", str(wrapper)], input=b"{}", capture_output=True, timeout=3)
        assert (result.returncode, result.stdout, result.stderr) == (0, b"{}\n", b"")


def test_shared_dispatch_ignores_unknown_source_without_codex_fallback(monkeypatch):
    from collector.adapters import codex_hook
    from collector.hook_cli import observe_record

    def forbidden_fallback(*args, **kwargs):
        raise AssertionError("Unknown sources must never enter the Codex adapter")

    monkeypatch.setattr(codex_hook, "observe", forbidden_fallback)
    with Outbox(":memory:") as queue:
        observe_record(record("SessionStart"), "unrecognized", redactor(), queue)
        assert events(queue) == []


@pytest.mark.parametrize("condition", ["disabled", "dead", "missing", "corrupt", "stale", "active"])
@pytest.mark.parametrize("source", ["codex_cli", "dsh", "zcode", "workbuddy"])
def test_hook_helper_neutral_while_stopped_and_routed_when_active(tmp_path, monkeypatch, capsys, condition, source):
    # Keep this local hook unit independent of optional TLS/mDNS integration dependencies.
    from contextlib import nullcontext
    from dataclasses import asdict
    from io import BytesIO
    import os
    from types import SimpleNamespace
    from uuid import uuid4
    from collector.outbox import profile_outbox_path
    from desktop_runtime import hook_entry
    from desktop_runtime.profiles import RuntimeState, core_lease_path
    from platform_adapters.locks import ProcessLock

    data = tmp_path / "中文 空格"
    data.mkdir()
    profile = str(uuid4())
    mapping, state = data / "映射.json", data / "runtime-state.json"
    mapping.write_text("{}")
    outbox = profile_outbox_path(data / "profiles", profile)
    runtime = RuntimeState(1, condition != "disabled", profile, 1, str(uuid4()), os.getpid(),
                           str(mapping), str(data / "profiles"))
    if condition != "missing":
        state.write_text(json.dumps(asdict(runtime)) if condition != "corrupt" else "{beta", encoding="utf-8")
    if condition == "dead":
        monkeypatch.setattr(hook_entry, "is_pid_alive", lambda pid: False)
    record = {"hook_event_name": "SessionStart", "session_id": "test-session", "cwd": str(data)}
    if source == "dsh":
        record = {"session_id": "test-session", "seq": 1, "cwd": str(data),
                  "event": {"type": "turn/start", "data": {"turn": 0}}}
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=BytesIO(json.dumps(record).encode())))
    lease = ProcessLock(core_lease_path(state, runtime)) if condition != "stale" else nullcontext()
    with lease:
        assert hook_entry.run_hook_helper(["--source", source, "--state", str(state)]) == 0
    assert capsys.readouterr().out == "{}\n"
    assert outbox.is_file() == (condition == "active")
    if condition == "active":
        with Outbox(outbox) as queue:
            event = queue.peek()
            assert event["event_type"] == ("turn.started" if source == "dsh" else "run.started")
            assert event["payload"]["source"] == source
            assert event["producer_id"] == "desktop-collector"


@pytest.mark.parametrize(("source", "agent"), [
    ("codex_cli", "codex"), ("codex_desktop", "codex"), ("claude_code", "claude"),
    ("antigravity", "antigravity"), ("dsh", "dsh"), ("zcode", "zcode"), ("workbuddy", "workbuddy"),
])
def test_status_keeps_exact_source_activity_and_delivered_session_signal(tmp_path, source, agent):
    from desktop_runtime._core_status import inspect_activity

    path = tmp_path / "outbox.sqlite"
    with Outbox(path) as queue:
        identity = Redactor().independent(source, "synthetic-status-session", None)
        event = queue.observe_hook(identity, "run.started")
    signals, recent = inspect_activity(path, None, True)
    assert set(signals) == {agent}
    assert signals[agent][1] is True
    assert recent == [{"source": source, "kind": "run.started", "observed_at": event["observed_at"]}]
    with Outbox(path) as queue:
        queue.acknowledge(event["event_id"])
    # Once delivered, the exact source must still come from the persisted session query.
    assert inspect_activity(path, None, False) == ({agent: (signals[agent][0], False)}, [])


@pytest.mark.parametrize("source", ["dsh", "zcode", "workbuddy"])
def test_status_reads_new_source_recent_activity_from_relay(tmp_path, source):
    from desktop_runtime._core_status import inspect_activity

    with Outbox(":memory:") as queue:
        identity = Redactor().independent(source, "synthetic-relay-session", None)
        event = queue.observe_hook(identity, "run.started")
    path = tmp_path / "relay.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE events (cursor_seq INTEGER PRIMARY KEY, event_json TEXT NOT NULL)")
        db.execute("INSERT INTO events VALUES(?,?)", (1, json.dumps(event)))
        db.commit()
    signals, recent = inspect_activity(None, path, True)
    assert set(signals) == {source}
    assert signals[source][1] is True
    assert recent == [{"source": source, "kind": "run.started", "observed_at": event["observed_at"]}]


def test_status_excludes_unknown_sources_from_sessions_and_recent_activity(tmp_path):
    from desktop_runtime._core_status import inspect_activity

    path = tmp_path / "outbox.sqlite"
    with Outbox(path) as queue:
        identity = Redactor().independent("dsh", "synthetic-unknown-session", None)
        event = queue.observe_hook(identity, "run.started")
        identity["source"] = event["payload"]["source"] = "dsh') OR 1=1 --"
        with queue.transaction():
            queue.db.execute("UPDATE hook_sessions SET identity=?", (json.dumps(identity),))
            queue.db.execute("UPDATE queue SET body=?", (json.dumps(event),))
    assert inspect_activity(path, None, True) == ({}, [])
