# Persona design reference

Reviewed on 2026-12-07 at commit [`dfa87140dfed2dd7ae8b2179270ccd5cb488050d`](https://github.com/nwverse/persona/tree/dfa87140dfed2dd7ae8b2179270ccd5cb488050d). This is a bounded source review, not a runtime, dependency or security audit. No external project was installed or executed and no implementation was copied.

## Evidence and selected lessons

| Evidence | Verified scope | Relevance to this fork |
| --- | --- | --- |
| [README](https://github.com/nwverse/persona/blob/dfa87140dfed2dd7ae8b2179270ccd5cb488050d/README.md#L41) | Product claims include multi-client agent operation, replies, approvals and extensions; engine/runtime capabilities vary. Its screenshots use fictional data. These are documentation claims, not integration-test evidence. | Show source-specific coverage and unsupported capabilities. Keep demo screenshots separate from real-device evidence. |
| [Server architecture](https://github.com/nwverse/persona/blob/dfa87140dfed2dd7ae8b2179270ccd5cb488050d/docs/server/architecture.md#L14) | Documents a hub, machine nodes, managers, session indexes and event distribution. Structured transcripts and live screens are distinct channels. | Keep collector normalization, authoritative state and network delivery separate. Do not add transcript/screen collection or copy its process hierarchy. |
| [Fleet-state projection](https://github.com/nwverse/persona/blob/dfa87140dfed2dd7ae8b2179270ccd5cb488050d/server/internal/assistant/fleetstate/projection.go#L17) | Code prioritizes interaction/blocked states, maps activity and completion into display states, preserves offline/unknown, and accounts for background work. Seen timestamps distinguish completed unread work. Dependent background-runtime helpers were not followed. | Separate source observations from presentation; prioritize attention and retain unknown. Do not copy its runtime-specific completion inference, grace interval or unread semantics into the wire contract. |
| [HTTP/WS boundary](https://github.com/nwverse/persona/blob/dfa87140dfed2dd7ae8b2179270ccd5cb488050d/server/internal/hub/http.go#L182) | Code includes authentication, unavailable-store failures, credential roles, a separate read-only authorization call, no-store headers and WS credential-expiry checks. Authorization helpers and every endpoint were not audited. | Enforce authorization on the server, fail closed, and maintain roles and streaming credential lifetimes. A read-only UI alone does not establish a read-only protocol. |

The HTTP file also accepts a query-token fallback. Its WebSocket setup uses `InsecureSkipVerify: true` at the WebSocket library boundary ([source](https://github.com/nwverse/persona/blob/dfa87140dfed2dd7ae8b2179270ccd5cb488050d/server/internal/hub/http.go#L2338)); this disables that library's Origin verification, not TLS verification. The route is authenticated, so this line alone does not establish anonymous access. Neither URL-token fallback nor relaxed Origin checks are adopted here. TLS, proxy trust, browser Origin handling and complete WS authorization were not verified in this review.

## Scope retained

AgentMonitor remains an observation-only monitor: no start/stop, prompt injection, answering, approval/denial, credential forwarding, skills/MCP execution or device-tool control is introduced. Existing LAN/server modes, the single-authority relay, source identities and privacy allowlists remain authoritative.

Persona's source names do not prove compatibility with this fork's Antigravity integration, DSH host version, ZCode or WorkBuddy. Its SSH/Unix-socket/zsh architecture is not a Windows adapter. New source support still requires the fork's own fixtures, native-event checks and runtime evidence. Reference-only lessons do not imply automatic route failover or a Persona backend integration.

The reviewed [LICENSE](https://github.com/nwverse/persona/blob/dfa87140dfed2dd7ae8b2179270ccd5cb488050d/LICENSE) is MIT. That observation does not cover every third-party component. This note records design analysis only.
