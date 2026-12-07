"""Single outbound POST worker with bounded FIFO retry and safe failure isolation."""
import argparse
import http.client
import json
import os
from pathlib import Path
import ssl
import time

from shared.protocol import (
    DISPLAY_FIELDS, TELEMETRY_FIELDS, strip_display_fields_event, strip_telemetry_fields_event,
)
from shared.transport import TransportPolicy
from .platform_support import read_private_bytes
from .outbox import Outbox
from .telemetry_loop import TelemetryLoop

_MAX_ENDPOINT_OVERRIDE_BYTES = 1024
_MAX_SECRET_FILE_BYTES = 4096


class SenderConfigurationError(RuntimeError):
    """A safe diagnostic that never contains a URL, response body or bearer."""


def read_private_secret_file(path: Path | str) -> str:
    raw = read_private_bytes(path, max_bytes=_MAX_SECRET_FILE_BYTES, label="write credential file")
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ValueError("Invalid UTF-8 in write credential file") from None
    if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("Write credential must be one non-empty visible ASCII token")
    return token


def validate_endpoint(endpoint, *, allow_lan_http=False):
    return TransportPolicy(allow_lan_http).validate_endpoint(endpoint)


def resolve_endpoint(cli_endpoint, db_path, *, allow_lan_http=False):
    """Allow an optional owner-only relay-endpoint file beside the outbox."""
    validate_endpoint(cli_endpoint, allow_lan_http=allow_lan_http)
    if not db_path or str(db_path) == ":memory:":
        return cli_endpoint
    override = Path(db_path).parent / "relay-endpoint"
    try:
        os.lstat(override)
    except FileNotFoundError:
        return cli_endpoint
    except (OSError, ValueError) as exc:
        raise ValueError("Cannot inspect relay-endpoint override") from exc
    raw = read_private_bytes(override, max_bytes=_MAX_ENDPOINT_OVERRIDE_BYTES,
                             label="relay-endpoint override", require_private_parent=True)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Invalid UTF-8 in relay-endpoint override") from None
    raw_lines = [line.rstrip("\r") for line in text.split("\n")]
    lines = [line.strip(" \t") for line in raw_lines if line.strip(" \t")]
    if len(lines) != 1:
        raise ValueError("Expected single endpoint URL in relay-endpoint override")
    validate_endpoint(lines[0], allow_lan_http=allow_lan_http)
    return lines[0]


def http_transport(endpoint, bearer=None, *, allow_lan_http=False):
    url = validate_endpoint(endpoint, allow_lan_http=allow_lan_http)
    hostname, port, path = url.hostname, url.port, url.path or "/"
    is_https = url.scheme == "https"
    timeout = 10 if is_https else 5
    ssl_context = ssl.create_default_context() if is_https else None
    headers = {"Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer

    def post(event):
        if is_https:
            conn = http.client.HTTPSConnection(hostname, port, timeout=timeout, context=ssl_context)
        else:
            conn = http.client.HTTPConnection(hostname, port, timeout=timeout)
        try:
            conn.request("POST", path, json.dumps(event).encode(), headers)
            # http.client never follows a Location header or sends the bearer elsewhere.
            return conn.getresponse().status
        finally:
            conn.close()
    return post


def _has_telemetry_extensions(batch):
    return any(
        any(k in event["payload"] for k in (*TELEMETRY_FIELDS, "usage_summary"))
        or event["payload"].get("source") == "claude_code"
        for event in batch
    )


def _check_configuration_status(status):
    if status in (401, 403):
        raise SenderConfigurationError(
            f"Collector authentication rejected (HTTP {status}); check the collector write credential, not the viewer key. Queue retained."
        )
    if 300 <= status < 400:
        raise SenderConfigurationError("Relay redirect rejected; configure the final endpoint explicitly. Queue retained.")
    if status in (404, 405, 410):
        raise SenderConfigurationError(f"Relay event endpoint rejected (HTTP {status}); check endpoint configuration. Queue retained.")


class _BatchResult(int):
    """HTTP status with per-event outcomes; no SQLite state crosses the worker thread."""
    def __new__(cls, status, outcomes):
        result = int.__new__(cls, status)
        result.outcomes = tuple(outcomes)
        return result


class Sender:
    def __init__(self, outbox, post, heartbeat_interval=30, *, batch_size=64,
                 clock=time.time, monotonic=time.monotonic,
                 enable_telemetry=False, usage_probe=None, usage_interval=60.0,
                 liveness_probe=None, liveness_interval=30.0,
                 stale_grace_seconds=45.0, codex_dir=None):
        if heartbeat_interval <= 0:
            raise ValueError("Invalid heartbeat interval")
        if type(batch_size) is not int or not 1 <= batch_size <= 256:
            raise ValueError("Invalid batch size (expected 1..256)")
        self.batch_size = batch_size
        self.outbox, self.post = outbox, post
        self.clock, self.monotonic = clock, monotonic
        self.interval, self.next_heartbeat = heartbeat_interval, monotonic()
        self.last_status = None
        self.telemetry = TelemetryLoop(
            enable_default_probes=enable_telemetry, usage_probe=usage_probe,
            usage_interval=usage_interval, liveness_probe=liveness_probe,
            liveness_interval=liveness_interval, stale_grace_seconds=stale_grace_seconds,
            codex_dir=codex_dir, clock=clock,
        )

    def _post_batch(self, batch, has_more, *, keep_sending):
        if not keep_sending():
            return 0
        try:
            status = self.post({"events": batch, "drain_more": has_more})
            if status == 422:
                candidate = batch
                if keep_sending() and _has_telemetry_extensions(candidate):
                    candidate = [strip_telemetry_fields_event(event) for event in candidate]
                    status = self.post({"events": candidate, "drain_more": has_more})
                if status == 422 and keep_sending() and any(k in e["payload"] for e in candidate for k in DISPLAY_FIELDS):
                    legacy = [strip_display_fields_event(event) for event in candidate]
                    status = self.post({"events": legacy, "drain_more": has_more})
        except (OSError, http.client.HTTPException):
            status = 0
        return status if keep_sending() else 0

    def _defer(self, failures):
        delay = min(300, 2 ** min(failures, 9))
        self.outbox.defer(self.clock() + delay, failures + 1)
        return False

    def tick(self):
        """Send a FIFO batch with legacy metadata fallback and transient retries."""
        pending = self.prepare_batch()
        if pending is None:
            return False
        batch, has_more, failures = pending
        return self.complete_batch(batch, failures, self.post_batch(batch, has_more))

    def prepare_batch(self):
        """Prepare telemetry and a bounded FIFO batch on the SQLite owner thread."""
        tick = self.monotonic()
        self.telemetry.sweep_stale_codex(self.outbox, tick)
        if tick >= self.next_heartbeat:
            hb_payload = self.telemetry.heartbeat_payload(tick)
            try:
                self.outbox.emit("collector.heartbeat", hb_payload)
            except ValueError:
                self.telemetry.invalidate_usage_cache()
                self.outbox.emit("collector.heartbeat", {"status": "alive"})
            self.next_heartbeat = tick + self.interval
        failures, deadline = self.outbox.retry_state()
        if self.clock() < deadline:
            return None
        batch, has_more = self.outbox.peek_batch(self.batch_size)
        return (batch, has_more, failures) if batch else None

    def post_batch(self, batch, has_more, *, keep_sending=lambda: True):
        """Network-only phase; honor the profile fence before every request."""
        status = self._post_batch(batch, has_more, keep_sending=keep_sending)
        if status not in (400, 413, 422) or len(batch) == 1:
            return status
        # Atomic batch rejection does not prove which member is bad. Confirm
        # each event here, leaving all acknowledgements for the owner thread.
        outcomes = []
        for index, event in enumerate(batch):
            if not keep_sending():
                break
            single_status = self._post_batch(
                [event], has_more or index < len(batch) - 1, keep_sending=keep_sending,
            )
            outcomes.append((event["event_id"], single_status))
            if not (200 <= single_status < 300 or single_status in (400, 413, 422)):
                break
        return _BatchResult(status, outcomes)

    def complete_batch(self, batch, failures, status):
        """Apply confirmed network outcomes only on the SQLite owner thread."""
        self.last_status = int(status)
        if isinstance(status, _BatchResult):
            for event_id, single_status in status.outcomes:
                self.last_status = single_status
                _check_configuration_status(single_status)
                if 200 <= single_status < 300:
                    self.outbox.acknowledge(event_id)
                elif single_status in (400, 413, 422):
                    self.outbox.quarantine_many([event_id], status=single_status)
                else:
                    return self._defer(failures)
            return True if len(status.outcomes) == len(batch) else self._defer(failures)
        _check_configuration_status(status)
        if 200 <= status < 300:
            self.outbox.acknowledge_many(event["event_id"] for event in batch)
            return True
        if status in (400, 413, 422) and len(batch) == 1:
            self.outbox.quarantine_many([batch[0]["event_id"]], status=status)
            return True
        return self._defer(failures)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--install-id", help="Installation identifier reported in launchd arguments")
    parser.add_argument("--db", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--allow-lan-http", action="store_true", help="Explicitly allow non-loopback HTTP for a trusted LAN")
    parser.add_argument("--heartbeat-interval", type=float, default=30)
    parser.add_argument("--max-queue-size", type=int, default=4096)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--usage-interval", type=float, default=60.0)
    parser.add_argument("--liveness-interval", type=float, default=30.0)
    parser.add_argument("--stale-grace-seconds", type=float, default=45.0)
    parser.add_argument("--disable-telemetry", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    credential = os.environ.get("AGENT_MONITOR_WRITE_BEARER_FILE")
    bearer = read_private_secret_file(credential) if credential else os.environ.get("AGENT_MONITOR_WRITE_BEARER")
    endpoint = resolve_endpoint(args.endpoint, args.db, allow_lan_http=args.allow_lan_http)
    post = http_transport(endpoint, bearer, allow_lan_http=args.allow_lan_http)
    with Outbox(args.db, args.max_queue_size, timeout=2) as queue:
        sender = Sender(
            queue, post, args.heartbeat_interval, batch_size=args.batch_size,
            enable_telemetry=not args.disable_telemetry, usage_interval=args.usage_interval,
            liveness_interval=args.liveness_interval, stale_grace_seconds=args.stale_grace_seconds,
        )
        while True:
            if not sender.tick():
                time.sleep(min(0.25, args.heartbeat_interval))


if __name__ == "__main__":
    try:
        main()
    except SenderConfigurationError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit("Collector sender stopped; check the local database, credential permissions and endpoint configuration.") from None
