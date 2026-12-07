"""Portable LAN deployment controller. No firewall rules, services or agent hooks."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from collector.platform_support import ensure_private_directory, read_private_bytes, write_private_file
from collector.pairing import main as pairing_main
from platform_adapters.locks import ProcessLock
from shared.transport import LAN_POLICY

DEFAULT_STATE = Path(__file__).resolve().parent / ".state"


def read_json(path):
    return json.loads(read_private_bytes(path, max_bytes=16384, label="LAN configuration"))


def save_json(path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    write_private_file(temporary, json.dumps(value, indent=2) + "\n")
    os.replace(temporary, path)


def load_config(state):
    ensure_private_directory(state)
    config = read_json(state / "config.json")
    LAN_POLICY.validate_origin(config["advertise_url"])
    if type(config["port"]) is not int or not 1 <= config["port"] <= 65535:
        raise ValueError("Invalid LAN relay port")
    return config


def init(state, args):
    ensure_private_directory(state)
    if (state / "config.json").exists():
        raise ValueError("LAN configuration already exists; existing credentials were preserved")
    origin = LAN_POLICY.validate_origin(args.advertise_url)
    if not 1 <= args.port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if (state / "collector.secret").exists() or (state / "viewer.secret").exists():
        raise ValueError("Partial LAN initialization exists; inspect the private state directory first")
    write_private_file(state / "collector.secret", "amc_" + secrets.token_urlsafe(32) + "\n")
    write_private_file(state / "viewer.secret", "amv_" + secrets.token_urlsafe(32) + "\n")
    write_private_file(state / "mapping.json", '{"workspaces": {}, "max_queue_size": 4096}\n')
    write_private_file(state / "relay-endpoint", f"http://127.0.0.1:{args.port}/api/v1/events\n")
    save_json(state / "config.json", dict(version=1, mode="lan", bind_host=args.bind_host,
                                         port=args.port, advertise_url=origin, label=args.label))
    print("Initialized LAN configuration with separate private collector and read-only viewer keys.")


def is_running(state):
    try:
        lock = ProcessLock(state / "controller.lock").acquire()
    except RuntimeError as exc:
        if str(exc) != "already locked":
            raise
        return True
    lock.release()
    return False


def child_environment(state):
    env = dict(os.environ)
    for name in ("AGENT_MONITOR_COLLECTOR_TOKEN", "AGENT_MONITOR_VIEWER_TOKENS", "AGENT_MONITOR_WRITE_BEARER"):
        env.pop(name, None)
    env.update(AGENT_MONITOR_COLLECTOR_TOKEN_FILE=str(state / "collector.secret"),
               AGENT_MONITOR_VIEWER_TOKENS_FILE=str(state / "viewer.secret"),
               AGENT_MONITOR_WRITE_BEARER_FILE=str(state / "collector.secret"),
               PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    return env


def _run(state, instance):
    config = load_config(state)
    controller_lock = ProcessLock(state / "controller.lock").acquire()
    children, streams = [], []
    marker = state / ("stop-" + instance)
    try:
        env = child_environment(state)
        commands = [
            [sys.executable, "-m", "relay", "serve", "--host", config["bind_host"],
             "--port", str(config["port"]), "--db", str(state / "relay.sqlite")],
            [sys.executable, "-m", "collector.sender", "--db", str(state / "outbox.sqlite"),
             "--endpoint", f"http://127.0.0.1:{config['port']}/api/v1/events", "--allow-lan-http"],
        ]
        for name, command in zip(("relay", "sender"), commands):
            log = state / (name + ".log")
            if not log.exists():
                write_private_file(log, b"")
            read_private_bytes(log, max_bytes=16 * 1024 * 1024, label="LAN process log")
            stream = log.open("ab")
            streams.append(stream)
            children.append(subprocess.Popen(command, cwd=ROOT, env=env,
                                              stdin=subprocess.DEVNULL, stdout=stream, stderr=stream))
        save_json(state / "run.json", dict(instance=instance, status="running"))
        while not marker.exists():
            if any(child.poll() is not None for child in children):
                raise RuntimeError("LAN child process stopped; run diagnose and inspect the private logs")
            time.sleep(0.25)
        if read_private_bytes(marker, max_bytes=128, label="LAN stop request").decode() != instance:
            raise ValueError("Invalid LAN stop request")
    finally:
        # Popen owns the actual process handles; never terminate an arbitrary saved PID.
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        for stream in streams:
            stream.close()
        save_json(state / "run.json", dict(instance=instance, status="stopped"))
        if marker.exists():
            marker.unlink()
        controller_lock.release()


def start(state):
    load_config(state)
    if is_running(state):
        print("LAN controller is already running.")
        return
    instance = uuid.uuid4().hex
    log = state / "controller.log"
    if not log.exists():
        write_private_file(log, b"")
    read_private_bytes(log, max_bytes=16 * 1024 * 1024, label="LAN controller log")
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with log.open("ab") as stream:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--state-dir", str(state),
                                    "_run", "--instance", instance], cwd=ROOT, env=child_environment(state),
                                   stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                   creationflags=flags, start_new_session=os.name != "nt")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("LAN controller failed to start; run diagnose and inspect private logs")
        if (state / "run.json").exists():
            run = read_json(state / "run.json")
            if run.get("instance") == instance and run.get("status") == "running":
                print("LAN relay and sender started; run diagnose before pairing the phone.")
                return
        time.sleep(0.1)
    raise RuntimeError("LAN startup timed out; run diagnose before retrying")


def stop(state):
    load_config(state)
    if not is_running(state):
        print("LAN controller is already stopped.")
        return
    run = read_json(state / "run.json")
    instance = run.get("instance", "")
    if not isinstance(instance, str) or len(instance) != 32 or any(c not in "0123456789abcdef" for c in instance):
        raise ValueError("Invalid LAN controller identity")
    marker = state / ("stop-" + instance)
    if not marker.exists():
        write_private_file(marker, instance)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not is_running(state):
            print("LAN relay and sender stopped.")
            return
        time.sleep(0.1)
    raise RuntimeError("LAN stop timed out; private logs contain local diagnostics")


def diagnose(state):
    import httpx
    config = load_config(state)
    # Validate both keys without printing either; phone receives only viewer.secret.
    for filename in ("collector.secret", "viewer.secret"):
        read_private_bytes(state / filename, max_bytes=4096, label="LAN credential")
    origin = f"http://127.0.0.1:{config['port']}"
    report = dict(mode="lan", controller_running=is_running(state), relay_reachable=False,
                  private_credentials=True, advertise_url=config["advertise_url"],
                  bind_host=config["bind_host"], port=config["port"], read_only_verified=False)
    try:
        token = read_private_bytes(state / "viewer.secret", max_bytes=4096).decode().strip()
        with httpx.Client(base_url=origin, trust_env=False, follow_redirects=False, timeout=3) as client:
            response = client.get("/healthz")
            LAN_POLICY.reject_redirect(response.status_code)
            report["relay_reachable"] = response.status_code == 200 and response.json().get("read_only") is True
            headers = {"Authorization": "Bearer " + token}
            snapshot = client.get("/api/v1/snapshot", headers=headers)
            command = client.post("/api/v1/commands", headers=headers, json={})
            blocked = client.post("/api/v1/events", headers=headers, json={})
            report["read_only_verified"] = snapshot.status_code == 200 and command.status_code == blocked.status_code == 403
    except (httpx.HTTPError, ValueError):
        report["connection_error"] = "Check local logs, bind address, port and explicit OS firewall policy."
    print(json.dumps(report, indent=2))
    return 0 if report["relay_reachable"] and report["read_only_verified"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    actions = parser.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("init")
    setup.add_argument("--advertise-url", required=True, help="Phone-accessible HTTP or HTTPS origin, including port")
    setup.add_argument("--port", type=int, default=18787)
    setup.add_argument("--bind-host", default="0.0.0.0")
    setup.add_argument("--label", default="Agent Monitor LAN")
    for name in ("start", "stop", "diagnose"):
        actions.add_parser(name)
    pair = actions.add_parser("pair")
    pair.add_argument("--no-qr", action="store_true")
    run = actions.add_parser("_run", help=argparse.SUPPRESS)
    run.add_argument("--instance", required=True)
    args = parser.parse_args(argv)
    state = args.state_dir if args.state_dir.is_absolute() else Path(__file__).resolve().parent / args.state_dir
    state = state.absolute()
    try:
        if args.action == "init":
            init(state, args)
        elif args.action == "start":
            start(state)
        elif args.action == "stop":
            stop(state)
        elif args.action == "diagnose":
            return diagnose(state)
        elif args.action == "pair":
            config = load_config(state)
            options = ["--endpoint", config["advertise_url"], "--token-file", str(state / "viewer.secret"),
                       "--scheme", "agentmonitorlan", "--allow-lan-http", "--label", config["label"]]
            return pairing_main(options + (["--no-qr"] if args.no_qr else []))
        else:
            _run(state, args.instance)
        return 0
    except (OSError, ValueError, RuntimeError):
        print("LAN operation failed; check private state permissions, configuration and local logs.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
