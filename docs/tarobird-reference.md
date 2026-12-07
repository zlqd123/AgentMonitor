# TaroBird design reference

Reviewed on 2026-12-07 at the user-selected commit `745fffe444477f21b939f14e0dd4f478d15eed8c`. This is a bounded design/source comparison, not installation, a complete security audit or device acceptance. No external implementation was copied.

## Verified evidence and selected lessons

| Evidence | Verified scope | Application to this fork |
| --- | --- | --- |
| [Chinese README](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/README.zh-CN.md#L316) | Documents phone/desktop pairing with an eight-digit confirmation code and five-minute lifetime; LAN, Tailscale, VPS and Cloudflare routes are described. These are documentation claims, not a TLS or route-switch audit. | Keep LAN/server choices available. A route or shared display name is not host identity; automatic failover would require separate authenticated identity binding. |
| [Architecture details](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/docs/details.zh-CN.md#L261) | Describes the hub as the data authority, local gateways connecting engines and optional relays forwarding traffic. Separate hub histories are not merged. | Retain the single-authority relay and distinguish source observation from delivery. Do not add a second competing state authority. |
| [Pairing invitation registry](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/src/hub/pairing-invites.ts#L31) | Code hashes invitation tokens, fingerprints device/public-key/request identity, uses wall and monotonic expiry, bounds claims/replays/waiters and serializes each invitation. Approval follows the database commit. Other authorization helpers were not audited. | Useful principles are explicit confirmation, identity binding, expiry, bounded retries and commit-before-success. The fork's existing durable outbox and ACK contract remain its own implementation. |
| [DSH application plugin](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/src/codex/deepseek-app-plugin.ts#L190) | Code subscribes to native session/agent events, but also implements goal pause, cancellation and prompt steering with native identity checks. | Reuse the idea of explicit native identity, validation and lifecycle cleanup, never the control methods. DSH question-wait and subagent-tree support remain unverified in this fork. |

## Product and verification boundaries

TaroBird describes an agent IM/ADE with phone replies, approvals, delegation and multi-host collaboration. It is not a read-only monitoring backend. Its engine list does not establish ZCode/WorkBuddy coverage or compatibility with this fork's existing Antigravity adapter.

AgentMonitor adds no remote dispatch, approval/denial, answers, cancellation, prompt injection, credential forwarding or agent commands. Existing explicit LAN/HTTPS modes remain the delivery scope; automatic multi-route failover, cloud accounts, subscriptions and VPS provisioning are not implemented by this comparison.

The review examined README/LICENSE and the three additional files above. Network/TLS/multipath implementation, all authorization paths, real-engine triggers and physical devices were not audited or tested. Unit, loopback, CI, emulator and real-device results must remain separate evidence levels.

The README identifies AGPL-3.0-only and the reviewed [LICENSE](https://github.com/cloveric/tarobird/blob/745fffe444477f21b939f14e0dd4f478d15eed8c/LICENSE) contains AGPLv3. This note records design analysis without copying implementation.
