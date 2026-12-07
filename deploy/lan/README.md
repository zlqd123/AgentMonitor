# Windows / LAN deployment

This explicitly enabled LAN deployment runs the same read-only, single-authority relay (`workers=1`) and collector sender on Windows with Python 3.10+. It can coexist with the unchanged Docker / systemd HTTPS server deployment in [the server guide](../relay/README.md). The LAN phone application is the separate `lanDebug` / `lanRelease` build, with the `agentmonitorlan://pair` scheme; upstream Debug and Release use `agentmonitor://pair` as before.

Use a trusted LAN or authenticated overlay network. HTTP/WS send credentials without TLS; HTTPS/WSS remain supported and are preferred when using an untrusted network. Enabling LAN does not restrict destinations to RFC1918, so hostnames, IPv6 and overlay addresses work. The scripts never install a firewall rule, a service, an automatic startup task or another project's agent hooks. Windows may require you to allow the selected Python executable/port on the specific private network using your normal firewall policy; no broad firewall changes are made for you.

## Prepare Python

From the repository root in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[relay,dev]"
```

The controller is a Python script, so execution policy changes are unnecessary. Once invoked, all relative state paths resolve against the script's own directory, and child commands run from the repository root. The default state directory is the ignored `deploy/lan/.state`; keep it outside synchronized/public folders. State directories and files are created with a protected DACL granting only the current Windows token SID; readers verify ownership, DACL, regular-file identity, size bounds, and every path component for reparse points. Plain `chmod(0600)` is not a Windows credential protection method. POSIX hosts retain uid/0600 checks.

## Initialize and start

Choose an address that the phone can actually reach. The examples below use the documentation-only `192.0.2.10`; replace it with this computer's chosen LAN/overlay address or hostname. Include the listening port in the advertised origin:

```powershell
.\.venv\Scripts\python.exe deploy/lan/lan.py init --advertise-url http://192.0.2.10:18787
.\.venv\Scripts\python.exe deploy/lan/lan.py start
.\.venv\Scripts\python.exe deploy/lan/lan.py diagnose
```

Port `18787` is the default. To select a different one, pass `--port 18888` to `init` and use that same port in `--advertise-url`. `--bind-host` defaults to `0.0.0.0`; choose a specific local interface when needed. Binding to IPv6 `::` and using a bracketed IPv6 advertised address also works when the OS accepts IPv4 connections on that listener, because the local sender/diagnostics use loopback IPv4. A TLS reverse proxy can expose `https://...` as the advertised origin while the relay remains plain HTTP on the local port.

Initialization generates separate cryptographically random `amc_*` collector and `amv_*` viewer keys. Existing configurations are preserved and `init` refuses to overwrite them. The phone receives only the viewer key. `mapping.json` starts empty; explicitly map confidential workspaces to reviewed aliases before connecting a collector. The controller starts the relay and sender only; source-specific read-only collection setup is separate and must be explicitly configured. Producers enqueue into the local state's `outbox.sqlite`.

`diagnose` prints no secrets. It verifies private credential access, relay health, viewer snapshot access, and that viewer command/write attempts both receive HTTP 403. The check is local; it cannot prove the phone's route/firewall connectivity. Logs remain inside the private state directory. An authentication error stops the sender with a safe diagnostic and retains the queue. Fix the credential/configuration, then stop and start this LAN instance.

## Pair the phone and stop

```powershell
.\.venv\Scripts\python.exe deploy/lan/lan.py pair --no-qr
.\.venv\Scripts\python.exe deploy/lan/lan.py pair
.\.venv\Scripts\python.exe deploy/lan/lan.py stop
```

`pair` renders an `agentmonitorlan://pair?v=1&url=...&token=...` QR containing the read-only viewer key. Treat the QR as a credential. `--no-qr` prints masked diagnostics only. Verify the advertised host on the phone before saving. The controller's stop command is scoped to its own instance and does not terminate processes by a saved PID. No automatic startup is installed; start again after reboot when wanted.

For several independent instances, select a new private state directory and unused port. Place the global option before the action:

```powershell
.\.venv\Scripts\python.exe deploy/lan/lan.py --state-dir .state-test init --port 18888 --advertise-url http://192.0.2.10:18888
.\.venv\Scripts\python.exe deploy/lan/lan.py --state-dir .state-test start
.\.venv\Scripts\python.exe deploy/lan/lan.py --state-dir .state-test stop
```

Relative `.state-test` belongs under `deploy/lan`, independent of the caller's current directory. Add any alternate state directory to your local ignore rules; never commit its configuration, keys, logs, or SQLite databases.

## Existing tool interfaces

Existing invocations remain valid and reject non-loopback cleartext destinations by default:

```powershell
.\.venv\Scripts\python.exe -m collector.sender --db <private-outbox> --endpoint https://relay.example/api/v1/events
.\.venv\Scripts\python.exe -m collector.pairing --endpoint https://relay.example --token-file <private-viewer-key>
```

Explicit LAN clients add `--allow-lan-http`. Pairing also selects `--scheme agentmonitorlan`; the default remains `agentmonitor`. Relay fixture replay supports the same `--allow-lan-http` opt-in. All credential-bearing clients reject userinfo, query strings, fragments, controls and redirects. The relay itself retains its existing `serve --host/--port` interface; Docker's loopback bind and systemd workflow are unchanged.

The sender retries network errors, HTTP 429 and 5xx without dropping queued events, and preserves older-relay metadata fallback. Permanent format failures (400/413/422) are confirmed per event before moving only rejected events to bounded `quarantined_queue` records in the local outbox; valid neighbors can continue. Inspect that private table or its aggregate `quarantined_permanent` counter for local diagnostics. Unknown errors are retried conservatively, and authentication/endpoint failures retain the queue and emit a diagnostic.
