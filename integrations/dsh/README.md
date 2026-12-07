# DSH read-only bridge

Host-only bundle for DSH `0.2.2-rc.5`, with no dependencies or install scripts. Install the local `integrations/dsh` directory using DSH Plugin Manager. Keep the AgentMonitor checkout available: the bundle invokes its adjacent `collector/dsh_bridge.py`. A packed installation must configure `repositoryRoot` to the absolute AgentMonitor checkout path.

The plugin is disabled by default. Configure its row with `enabled: true`, absolute `database` and `mapping` paths from your collector setup, and the intended `python` executable. Do not place tokens in this plugin configuration. Use the same outbox and mapping as the normal collector sender. Installation and activation are separate steps; restart may be necessary when replacing an installed JavaScript package.

```yaml
config:
  enabled: true
  python: /absolute/path/to/python
  repositoryRoot: /absolute/path/to/AgentMonitor
  database: /absolute/path/to/collector.sqlite3
  mapping: /absolute/path/to/mapping.json
```

Windows paths may use forward slashes. A local linked bundle can omit `repositoryRoot`. Use a fixed interpreter path for predictable execution. The LAN controller in `deploy/lan` initializes a collector mapping and outbox; its sender and relay can run locally. Existing HTTPS server deployments work with the same bridge.

## Observations and privacy

The host-only session projection retains only allowlisted metadata from `turn/start`, `turn/end`, `tool/call`, `tool/result`, `approval/asked` and `approval/decided`. It retains no messages, prompts, tool arguments, result contents or approval reasons. Native sequence zero maps to bridge cursor one; the conversion is stable across replay. The Python adapter aliases identities before events leave the computer.

The plugin does not subscribe to decision waterfalls, expose tools, append session events, approve requests, answer questions or execute Agent commands. It owns only its collector child process. A session listener merely wakes the background worker; it never waits for IPC, SQLite or network. Plugin disposal removes listeners, timers and the child process.

A replyable timed question can coexist with a running Agent. This first version does not claim blocking-question or subagent-tree coverage; these require a separately verified capability mapping. A turn ending is not task success. Replayed approval requests are not presented as newly actionable, because historical promises cannot be restored.

## Recovery and limits

A pure versioned `ctx.sessionProjections` fold reconstructs the last 4096 relevant observations per live/restored Session, excluding inherited fork events. No production calls use deprecated synchronous log readers. At most one JSONL frame is in flight; a matching ACK advances the in-memory cursor only after Python commits to its SQLite outbox. Failures retry with bounded backoff, and stable observation IDs deduplicate committed replay after plugin or bridge restarts.

The Python bridge retains a bounded receipt window. If it cannot verify an older cursor, that Session is explicitly paused and other Sessions continue. After reviewing the coverage gap, an operator may restart the plugin with `replayHistory: false` to intentionally start from the current live boundary instead of replaying history; this never fabricates an ACK for old records.

The 4096-record recovery window and 512 tracked-session limit are intentional bounds, not zero-loss guarantees. Exceeding either emits a generic coverage warning without raw session IDs. The plugin can recover only Sessions DSH has loaded; it does not scan private history directories. The normal outbox also remains bounded. An unacknowledged frame is retried; a timeout is never treated as successful storage. No raw child stderr is logged.

## Verification

Run `node --test integrations/dsh/*.test.js` from the repository root, plus `python -m pytest tests/test_dsh_adapter.py tests/test_dsh_bridge.py -q`. Host API mapping is based on the installed DSH package sources. Unit or local bridge tests do not establish live profile activation or rendered Plugin Manager metadata; those require explicit installation checks. The icon is original SVG artwork under the repository MIT license.
