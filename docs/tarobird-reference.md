# TaroBird design reference

Reviewed on 2026-12-07 against the user-selected commit `745fffe444477f21b939f14e0dd4f478d15eed8c`. This is a design comparison, not an installation or a claim of TaroBird device acceptance.

## Product boundary

TaroBird is a self-hosted conversational development environment. Its README describes running native engine CLIs, continuing conversations from phones, approvals, delegation and multi-host collaboration. AgentMonitor remains a passive observer of existing agents: no dispatch, approval, cancellation or command channel is added.

Source: [pinned Chinese README](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/README.zh-CN.md).

## Useful patterns

| Pattern | Evidence in the reference | Application to this fork |
| --- | --- | --- |
| Separate identity from routes | LAN, Tailscale and relay routes can coexist for one host; changing a route retains the original host identity | Keep LAN and server deployments available. Automatic multi-route failover would need a separately designed identity-binding protocol; a shared display name is insufficient. |
| Distinguish reachability from authentication | A health probe does not prove device authorization; a route becomes current only after the full handshake | Keep origin-bound viewer credentials and reject redirects. Do not label an arbitrary reachable endpoint as a trusted relay. |
| Make engine capabilities explicit | The capability map separates engine differences and protocol tests from actual device acceptance | Report DSH question-wait and subagent-tree coverage as unsupported until their native observation paths are verified. Never infer task completion from a turn boundary. |
| Preserve recovery state | Route changes preserve message IDs, queues and receipts; active work inhibits optional route switching | Retain durable outbox IDs, post-commit ACKs and explicit replay-window failures. A recovery limit is a coverage warning, not a successful delivery. |
| Show host, activity and attention separately | Overview and session workspace distinguish host grouping, active work, pending questions and completed/unread conversations | Preserve existing connection/activity/task/attention distinctions. Source filtering must not reinterpret tool errors or idle sessions as task outcomes. |
| Document evidence boundaries | The project records protocol/browser tests separately from real engines, signed packages and physical devices | Publish local unit, loopback, CI build and physical-device results separately. |

Detailed references:

- [Multi-route selection and recovery](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/docs/client/multipath-selection-2026-10-21.md)
- [Remote access and retained host identity](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/docs/client/remote-access.md)
- [Capability and acceptance map](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/docs/client/capability-map.md)

## Scope and provenance

The selected TaroBird tree carries [AGPL-3.0](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/LICENSE). This comparison records independently applicable design ideas; no TaroBird implementation code has been copied into the fork.

Cloud accounts, subscriptions, VPS provisioning, remote control and multi-agent dispatch are outside this read-only adaptation. Multi-route failover is a possible follow-up, not an implemented feature of this change. Existing explicit LAN/HTTPS modes remain the delivery scope.
