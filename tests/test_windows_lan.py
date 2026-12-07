"""Explicit LAN policy, Windows ACL, durable dedupe and bounded sender failure tests."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector.outbox import Outbox
from collector.pairing import (build_lan_pairing_uri, build_pairing_uri, parse_pairing_uri,
                               parse_pairing_uri_any, main as pairing_main)
from collector.platform_support import (IS_WINDOWS, ensure_private_directory, read_private_bytes,
                                        write_private_file)
from collector.redactor import Redactor
from collector.sender import (Sender, SenderConfigurationError, http_transport,
                               read_private_secret_file, resolve_endpoint)
from relay.cli import build_write_client
from relay.store import EventStore
from shared.transport import LAN_POLICY, SERVER_POLICY


def load_lan():
    spec = importlib.util.spec_from_file_location("agent_monitor_lan", ROOT / "deploy/lan/lan.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("origin", ["http://192.168.10.2:18787", "http://100.64.0.8:18787",
                                    "http://relay.mesh:18787", "http://[fd00::12]:18787",
                                    "http://203.0.113.2:18787"])
def test_lan_is_explicit_without_private_ip_heuristic(origin):
    with pytest.raises(ValueError):
        SERVER_POLICY.validate_origin(origin)
    assert LAN_POLICY.validate_origin(origin) == origin
    assert LAN_POLICY.validate_endpoint(origin.replace("http:", "ws:"), websocket=True)
    assert SERVER_POLICY.validate_origin(origin.replace("http:", "https:"))
    uri = build_pairing_uri(origin, "amv_readonly_test_123", scheme="agentmonitorlan", allow_lan_http=True)
    assert uri.startswith("agentmonitorlan://pair?v=1&")
    assert parse_pairing_uri(uri, scheme="agentmonitorlan", allow_lan_http=True)["relay_url"] == origin
    with pytest.raises(ValueError):
        parse_pairing_uri(uri)
    with pytest.raises(ValueError):
        parse_pairing_uri(uri, scheme="agentmonitorlan")
    assert build_pairing_uri("https://relay.example", "amv_readonly_test_123").startswith("agentmonitor://")


@pytest.mark.parametrize("bad", ["http://user:pass@relay.mesh:18787", "http://relay.mesh/?x=1",
                                  "http://relay.mesh/#x", "http://relay.mesh\n", "http://relay.mesh\x85",
                                  "http://relay.mesh\\evil", "http://relay.mesh/%0aevil",
                                  "http://relay.mesh:", "http://relay.mesh:65536", "http://relay.mesh:0",
                                  "http://%72elay.mesh", "http://relay.mesh/extra"])
def test_lan_does_not_relax_url_hygiene(bad):
    with pytest.raises(ValueError):
        LAN_POLICY.validate_origin(bad)
    with pytest.raises(ValueError):
        build_pairing_uri(bad, "amv_readonly_test_123", scheme="agentmonitorlan", allow_lan_http=True)


def test_bearer_clients_do_not_follow_redirects(monkeypatch):
    observed = []
    with build_write_client("http://relay.mesh:18787", "test", allow_lan_http=True) as client:
        assert client.follow_redirects is False
    class Connection:
        def __init__(self, host, port, **kwargs):
            observed.append(host)
        def request(self, *args):
            pass
        def getresponse(self):
            return type("Response", (), {"status": 307})()
        def close(self):
            pass
    monkeypatch.setattr("http.client.HTTPConnection", Connection)
    post = http_transport("http://relay.mesh:18787/api/v1/events", "test", allow_lan_http=True)
    with Outbox(":memory:") as queue:
        event = queue.emit("collector.heartbeat", {"status": "alive"})
        sender = Sender(queue, post)
        sender.next_heartbeat = float("inf")
        with pytest.raises(SenderConfigurationError, match="redirect"):
            sender.tick()
        assert queue.peek() == event
    assert observed == ["relay.mesh"]


def test_real_private_files_endpoint_pairing_and_limits(tmp_path, capsys):
    state = ensure_private_directory(tmp_path / "private")
    write_private_file(state / "viewer.secret", "amv_readonly_test_123\n")
    write_private_file(state / "collector.secret", "amc_write_test_123\n")
    write_private_file(state / "relay-endpoint", "http://relay.mesh:18787/api/v1/events\n")
    assert read_private_secret_file(state / "collector.secret") == "amc_write_test_123"
    with pytest.raises(ValueError):
        resolve_endpoint("https://relay.example/api/v1/events", state / "outbox.sqlite")
    assert resolve_endpoint("https://relay.example/api/v1/events", state / "outbox.sqlite",
                            allow_lan_http=True) == "http://relay.mesh:18787/api/v1/events"
    args = ["--endpoint", "http://relay.mesh:18787", "--token-file", str(state / "viewer.secret"),
            "--scheme", "agentmonitorlan", "--allow-lan-http", "--no-qr"]
    assert pairing_main(args) == 0
    assert "amv_readonly_test_123" not in capsys.readouterr().out
    write_private_file(state / "oversize", b"a" * 4097)
    with pytest.raises(ValueError):
        read_private_secret_file(state / "oversize")
    unprotected = tmp_path / "unprotected"
    unprotected.write_text("amv_readonly_test_123\n")
    unprotected.chmod(0o644)
    with pytest.raises(ValueError):
        read_private_bytes(unprotected, max_bytes=4096)


@pytest.mark.skipif(not IS_WINDOWS, reason="Real Windows ACL/reparse check")
def test_windows_rejects_acl_identity_and_reparse_bypass(tmp_path):
    state = ensure_private_directory(tmp_path / "private")
    secret = state / "viewer.secret"
    write_private_file(secret, "amv_readonly_test_123\n")
    assert read_private_bytes(secret, max_bytes=128).startswith(b"amv_")
    assert subprocess.run(["icacls", str(secret), "/grant", "*S-1-1-0:(R)"],
                          capture_output=True).returncode == 0
    with pytest.raises(ValueError):
        read_private_bytes(secret, max_bytes=128)
    # A directory junction requires no Developer Mode/symlink privilege.
    junction = tmp_path / "junction"
    result = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction), str(state)], capture_output=True)
    assert result.returncode == 0
    try:
        with pytest.raises(ValueError):
            read_private_bytes(junction / "viewer.secret", max_bytes=128)
    finally:
        os.rmdir(junction)


def test_durable_dedupe_is_transactional_bounded_and_does_not_advance_turn(tmp_path):
    path = tmp_path / "queue.sqlite"
    ident = Redactor().independent("codex_cli", "safe-session", None)
    with Outbox(path, max_queue_size=1) as queue:
        original = queue.observe_hook(ident, "approval.requested", request="request-a", observation_id="native-a")
        seq = queue.seq
        assert queue.observe_hook(ident, "approval.requested", request="changed", new_turn=True,
                                  observation_id="native-a") == original
        assert queue.seq == seq
        assert queue.observe_hook(ident, "approval.requested", request="request-b", observation_id="native-b") is None
        queue.acknowledge(original["event_id"])
        assert queue.observe_hook(ident, "approval.requested", request="request-b", observation_id="native-b")
    with Outbox(path, max_queue_size=1) as queue:
        queue.acknowledge_many(e[0] for e in queue.db.execute("SELECT id FROM queue").fetchall())
        assert queue.observe_hook(ident, "approval.requested", observation_id="native-a") == original
        assert queue.seq == 0 and queue.peek() is None
        for number in range(150):
            event = queue.observe_hook(ident, "run.observed", observation_id=f"native-{number}")
            queue.acknowledge(event["event_id"])
        assert queue.db.execute("SELECT count(*) FROM observation_receipts").fetchone()[0] <= 128
        bodies = queue.db.execute("SELECT id FROM observation_receipts").fetchall()
        assert all(len(key) == 64 and "native" not in key for key, in bodies)


def test_dedupe_competing_writers_share_first_result(tmp_path):
    path = tmp_path / "queue.sqlite"
    ident = Redactor().independent("codex_cli", "safe-session", None)
    with Outbox(path):
        pass
    def observe(_):
        with Outbox(path, timeout=2) as queue:
            return queue.observe_hook(ident, "turn.started", new_turn=True, observation_id="native-start")
    with ThreadPoolExecutor(4) as pool:
        events = list(pool.map(observe, range(8)))
    assert all(event == events[0] for event in events)
    with Outbox(path) as queue:
        assert queue.db.execute("SELECT count(*) FROM queue").fetchone() == (1,)


@pytest.mark.parametrize("status", [401, 403, 404, 405, 410])
def test_sender_configuration_errors_retain_queue(status):
    with Outbox(":memory:") as queue:
        event = queue.emit("collector.heartbeat", {"status": "alive"})
        sender = Sender(queue, lambda body: status)
        sender.next_heartbeat = float("inf")
        with pytest.raises(SenderConfigurationError):
            sender.tick()
        assert queue.peek() == event


@pytest.mark.parametrize("status", [429, 500, 503])
def test_sender_transient_status_retries_identical_event(status):
    with Outbox(":memory:") as queue:
        event = queue.emit("collector.heartbeat", {"status": "alive"})
        sender = Sender(queue, lambda body: status, clock=lambda: 100)
        sender.next_heartbeat = float("inf")
        assert sender.tick() is False
        assert queue.peek() == event and queue.retry_state() == (1, 101)
        assert queue.db.execute("SELECT count(*) FROM quarantined_queue").fetchone() == (0,)


def test_sender_quarantines_only_individually_bad_events_and_keeps_audit_bounded():
    with Outbox(":memory:", max_queue_size=3) as queue:
        events = [queue.emit("collector.heartbeat", {"status": "alive"}) for _ in range(3)]
        bad_id = events[1]["event_id"]
        delivered = []
        def post(body):
            if any(event["event_id"] == bad_id for event in body["events"]):
                return 422
            delivered.extend(event["event_id"] for event in body["events"])
            return 200
        sender = Sender(queue, post)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and queue.peek() is None
        assert delivered == [events[0]["event_id"], events[2]["event_id"]]
        assert queue.db.execute("SELECT event_id FROM quarantined_queue").fetchall() == [(bad_id,)]
        for _ in range(8):
            event = queue.emit("collector.heartbeat", {"status": "alive"})
            queue.quarantine_many([event["event_id"]], status=400)
        assert queue.db.execute("SELECT count(*) FROM quarantined_queue").fetchone()[0] <= queue.capacity


@pytest.mark.parametrize("rejection", [400, 413, 422])
def test_sender_profile_network_phase_isolates_without_touching_sqlite(rejection):
    with Outbox(":memory:") as queue:
        events = [queue.emit("collector.heartbeat", {"status": "alive"}) for _ in range(2)]
        attempts = []
        def post(body):
            attempts.append([event["event_id"] for event in body["events"]])
            return rejection if events[0]["event_id"] in attempts[-1] else 200
        sender = Sender(queue, post)
        sender.next_heartbeat = float("inf")
        batch, has_more, failures = sender.prepare_batch()
        with ThreadPoolExecutor(1) as worker:
            status = worker.submit(sender.post_batch, batch, has_more).result(timeout=5)
        assert sender.last_status is None
        assert queue.db.execute("SELECT count(*) FROM queue").fetchone() == (2,)
        assert queue.db.execute("SELECT count(*) FROM quarantined_queue").fetchone() == (0,)
        assert attempts == [[event["event_id"] for event in events],
                            [events[0]["event_id"]], [events[1]["event_id"]]]
        assert sender.complete_batch(batch, failures, status)
        assert queue.peek() is None
        assert queue.db.execute("SELECT event_id FROM quarantined_queue").fetchall() == [(events[0]["event_id"],)]


@pytest.mark.parametrize("phase", ["legacy", "isolation"])
def test_sender_profile_fence_stops_fallback_and_individual_requests(phase):
    with Outbox(":memory:") as queue:
        allowed, attempts = [True], []
        if phase == "legacy":
            identity = Redactor().independent("codex_cli", "profile-session", None)
            queue.observe_hook({**identity, "run_title": "Safe title"}, "run.started")
        else:
            for _ in range(3):
                queue.emit("collector.heartbeat", {"status": "alive"})
        def post(body):
            attempts.append(body)
            if phase == "legacy" or len(attempts) == 2:
                allowed[0] = False
            return 422 if phase == "legacy" else 400
        sender = Sender(queue, post, clock=lambda: 100)
        sender.next_heartbeat = float("inf")
        batch, has_more, failures = sender.prepare_batch()
        with ThreadPoolExecutor(1) as worker:
            status = worker.submit(sender.post_batch, batch, has_more,
                                   keep_sending=lambda: allowed[0]).result(timeout=5)
        assert len(attempts) == (1 if phase == "legacy" else 2)
        assert not sender.complete_batch(batch, failures, status)
        assert queue.db.execute("SELECT count(*) FROM queue").fetchone() == (len(batch),)
        assert queue.db.execute("SELECT count(*) FROM quarantined_queue").fetchone() == (0,)


@pytest.mark.parametrize("failure", [401, 429, 503])
def test_sender_profile_partial_confirmation_keeps_unsent_tail(failure):
    with Outbox(":memory:") as queue:
        events = [queue.emit("collector.heartbeat", {"status": "alive"}) for _ in range(3)]
        responses, attempts = iter([400, 200, failure]), []
        def post(body):
            attempts.append(body)
            return next(responses)
        sender = Sender(queue, post, clock=lambda: 100)
        sender.next_heartbeat = float("inf")
        batch, has_more, failures = sender.prepare_batch()
        with ThreadPoolExecutor(1) as worker:
            status = worker.submit(sender.post_batch, batch, has_more).result(timeout=5)
        if failure == 401:
            with pytest.raises(SenderConfigurationError, match="authentication"):
                sender.complete_batch(batch, failures, status)
        else:
            assert not sender.complete_batch(batch, failures, status)
            assert queue.retry_state() == (1, 101)
        assert len(attempts) == 3
        assert queue.peek_batch(3)[0] == events[1:]
        assert queue.db.execute("SELECT count(*) FROM quarantined_queue").fetchone() == (0,)


def test_upstream_v2_pairing_coexists_with_explicit_v1_lan_policy():
    now = 1000
    uri = build_lan_pairing_uri("00000000-0000-4000-8000-000000000001", "Desktop",
                                "192.168.1.20", 8765, "sha256:" + "A" * 43,
                                "B" * 42 + "A", now + 300, now=now)
    assert parse_pairing_uri_any(uri, now=now)["version"] == 2
    with pytest.raises(ValueError):
        parse_pairing_uri(uri)
    with pytest.raises(ValueError):
        parse_pairing_uri_any(uri.replace("agentmonitor:", "agentmonitorlan:"), now=now,
                              scheme="agentmonitorlan", allow_lan_http=True)
    v1 = build_pairing_uri("http://relay.mesh:18787", "amv_readonly_test_123",
                           scheme="agentmonitorlan", allow_lan_http=True)
    assert parse_pairing_uri_any(v1, scheme="agentmonitorlan", allow_lan_http=True)["version"] == 1
    with pytest.raises(ValueError):
        parse_pairing_uri_any(v1)
    with pytest.raises(ValueError):
        parse_pairing_uri_any(v1, scheme="agentmonitorlan")


def test_exclusive_relay_lock_cross_process_releases_after_close(tmp_path):
    path = tmp_path / "relay.sqlite"
    first = EventStore(path)
    try:
        with pytest.raises(RuntimeError, match="already locked"):
            EventStore(path)
        result = subprocess.run([sys.executable, "-c", "from relay.store import EventStore; import sys; EventStore(sys.argv[1])",
                                 str(path)], cwd=ROOT, capture_output=True, text=True)
        assert result.returncode != 0 and "already locked" in result.stderr
    finally:
        first.close()
    reopened = EventStore(path)
    reopened.close()


def test_lan_init_has_private_separate_keys_and_does_not_overwrite(tmp_path, capsys):
    lan = load_lan()
    state = tmp_path / "lan-state"
    argv = ["--state-dir", str(state), "init", "--advertise-url", "http://relay.mesh:18787"]
    assert lan.main(argv) == 0
    collector = read_private_bytes(state / "collector.secret", max_bytes=128).decode().strip()
    viewer = read_private_bytes(state / "viewer.secret", max_bytes=128).decode().strip()
    assert collector.startswith("amc_") and viewer.startswith("amv_") and collector != viewer
    config = lan.load_config(state)
    assert config["port"] == 18787 and config["mode"] == "lan"
    assert lan.main(["--state-dir", str(state), "pair", "--no-qr"]) == 0
    output = capsys.readouterr().out
    assert collector not in output and viewer not in output
    assert lan.main(argv) == 2
    assert read_private_bytes(state / "collector.secret", max_bytes=128).decode().strip() == collector


def test_lan_controller_loopback_lifecycle_from_another_directory(tmp_path, monkeypatch, capsys):
    import socket
    lan = load_lan()
    state = tmp_path / "lan-lifecycle"
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    monkeypatch.chdir(tmp_path)
    base = ["--state-dir", str(state)]
    assert lan.main(base + ["init", "--bind-host", "127.0.0.1", "--port", str(port),
                            "--advertise-url", f"http://127.0.0.1:{port}"]) == 0
    try:
        assert lan.main(base + ["start"]) == 0
        deadline = time.monotonic() + 10
        healthy = False
        while time.monotonic() < deadline:
            if lan.main(base + ["diagnose"]) == 0:
                healthy = True
                break
            time.sleep(0.1)
        assert healthy
        assert lan.main(base + ["pair", "--no-qr"]) == 0
    finally:
        assert lan.main(base + ["stop"]) == 0
    assert not lan.is_running(state)
    output = capsys.readouterr().out
    assert '"read_only_verified": true' in output
    assert read_private_bytes(state / "viewer.secret", max_bytes=128).decode().strip() not in output
    assert read_private_bytes(state / "collector.secret", max_bytes=128).decode().strip() not in output
