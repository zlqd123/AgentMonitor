# Fork: LAN, server and read-only source adapters

This fork adds Windows/LAN deployment and DSH, ZCode and WorkBuddy observation while retaining the upstream server deployment, Antigravity adapter, Codex and Claude paths. All components remain strictly read-only. No remote approval, answering, cancellation or Agent command channel is introduced.

## Branch policy

`main` mirrors upstream and must contain no fork-specific commits. Custom code, documentation and CI live on `feat/lan-dsh-zcode-workbuddy`. Fork releases, when made, point to that feature branch rather than merging it into `main`.

Before each development batch and delivery, fetch upstream, fast-forward the mirror, and merge upstream into the published feature branch. Begin with a clean working tree. Do not force-push either branch or rebase published work:

```sh
git fetch upstream main
git switch main
git merge --ff-only upstream/main
git push origin main
git switch feat/lan-dsh-zcode-workbuddy
git merge upstream/main
```

Stop and inspect unexpected divergence instead of overwriting it. Review upstream changes to source contracts, pairing, security and Android build configuration together with the fork regression suite. No background sync task is installed; `main` synchronization occurs at these development checkpoints. The fork-only workflow stays off the mirrored `main`.

## Deployment profiles

The feature branch integrates upstream `v0.11.0` (`3550651`), including its native desktop/LAN TLS, pinned connections and V2 pairing. The separate script-based LAN mode below remains available for configured LAN or overlay networks. `main` retains upstream files unchanged.

Fork Android builds follow this repository's six-permission constraint: no in-app camera scanner is enabled. Pair by pasting the connection information in the manual entry. Upstream screenshots, official downloads and their device-verification claims describe upstream builds, not these fork builds.

- **Server:** existing [Docker/systemd/reverse-proxy deployment](../deploy/relay/README.md), HTTPS/WSS, unchanged role separation and single-authority relay.
- **LAN:** [Windows/local deployment](../deploy/lan/README.md), explicitly enabled HTTP/WS or HTTPS/WSS, no cloud host required. Existing LAN/overlay routing is owned by the operator.

Server `debug` / `release` Android variants retain their normal pairing scheme and transport policy. The additional `lanDebug` / `lanRelease` variants use a separate application ID and `agentmonitorlan` scheme. LAN builds may also connect to HTTPS servers. Pairing always carries a viewer key, never a collector key; cleartext is an explicit trusted-network choice, not a relaxation of server defaults.

New source identifiers require the fork relay and Android source-aware build together. Do not relabel a rejected new source as Codex to satisfy an old server. Permanent schema failures are retained in the local quarantine for diagnosis.

## Adapter capabilities

| Source | Input | Conservative semantics |
| --- | --- | --- |
| Antigravity | Existing upstream hook adapter | Original event mapping, identity, privacy and sender interfaces are retained; invocation completion is not task success. |
| DSH | [Host-only bundle and Python stdio bridge](../integrations/dsh/README.md) | Turn/tool/approval metadata; native sequence-based deduplication, bounded recovery; no blocking-question or subagent-tree claim. |
| ZCode | [Read-only hooks](../integrations/zcode/README.md) | Prompt/tool/permission observations; `Stop` is only an end candidate. |
| WorkBuddy desktop | [Read-only hook plugin](../integrations/workbuddy/README.md) | Explicit completion/permission/session events; desktop version and runtime trigger coverage must be validated. |

A running process is not proof of a running task. A tool error is not necessarily a failed task. A replyable question is not necessarily blocking. Unsupported observations remain unknown. No adapter scans transcript bodies for question marks or uploads prompts/tool arguments. Hook scripts return neutral responses even when monitoring fails.

New adapters install alongside existing notification hooks. They do not modify another project's notification paths, credentials or channels. Source installation is separate from starting the relay; no product configuration is silently replaced. Follow each integration's manual setup: the new sources are not automatic entries in the upstream desktop onboarding UI, and no live DSH profile is activated by this change.

The [TaroBird design comparison](tarobird-reference.md) and [Persona design comparison](persona-reference.md) record fixed reference revisions, verified source boundaries and selected lessons. They do not add external backends, automatic route failover or remote-control implementations.

## Verification and build limits

The fork workflow tests portable Python on Linux and Windows, the existing full collector suite on macOS, DSH JavaScript projection/ACK behavior, and server plus LAN Android builds on the official JDK/SDK setup. The upstream workflow is retained, with its APK expectation adapted to the fork: six explicitly declared main-manifest permissions and nine merged APK permissions including existing library additions.

```sh
python -m pytest tests/ -q
python scripts/android_test_harness.py --self-check
python scripts/check_public_export.py
node --test integrations/dsh/*.test.js
```

Use JDK 21 and Android SDK 37.2 / Build-Tools 36.0.0 for Android. Existing server tasks remain valid; LAN tasks include `:app:testLanDebugUnitTest`, `:app:assembleLanDebug` and `:app:assembleLanRelease`. Unsigned release APKs are not installable as signed releases. Debug APKs, when built, are installable test artifacts and do not establish physical-device compatibility.

Local tests, CI, emulator, actual source-product triggers, live DSH profile activation and physical-phone tests are distinct evidence levels. Consult the delivery report for what actually ran. No real credentials, private paths, local databases or signing keys belong in commits or artifacts.
