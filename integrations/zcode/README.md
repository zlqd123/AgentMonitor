# ZCode read-only hook template

This integration follows the [official ZCode Hooks documentation](https://zcode.z.ai/cn/docs/hooks). It reads only the stdin JSON object. It never opens `transcript_path`, sends raw prompts/tool arguments/results, or returns approval decisions, replacement arguments, blocking instructions or context. The hook always exits 0 with `{}`; relay delivery runs separately through the normal collector sender.

## Manual installation

1. Keep this checkout in a stable local location. Create a local mapping JSON (`{}` is valid), and an existing parent directory for the Outbox SQLite file. Map confidential workspace names to neutral project names before enabling the sender.
2. In [the configuration template](hooks.example.json), replace `@PYTHON_ABSOLUTE@` with an absolute Python 3.10+ executable, `@OBSERVER_ABSOLUTE@` with the absolute path of [observe.py](observe.py) in this checkout, and the Outbox/mapping placeholders with your local paths. Use separate argument entries; do not concatenate a shell command. Do not put relay credentials in hook arguments.
3. Back up the target configuration locally, then merge the template's event groups into `hooks.events` in your user or workspace ZCode configuration. Preserve existing hooks and `hooks.enabled: true`. Workspace hooks require ZCode's trust review. New sessions or `/reload` load changed hooks.
4. Verify a synthetic session locally, then enable the separate sender. The template has a 1500 ms host timeout and `onError: allow`; SQLite lock waits are short and failures remain neutral.
5. To uninstall, remove only these observer groups or restore the local backup. This repository does not modify an installed ZCode configuration automatically.

## Evidence and limits

| Hook | V1 event |
| --- | --- |
| SessionStart / UserPromptSubmit | run.started / turn.started |
| PreToolUse | tool.started; explicit AskUserQuestion becomes reply.requested |
| PermissionRequest | approval.requested |
| PostToolUse / PostToolUseFailure | tool.finished / tool.failed with a coarse error category |
| Stop | run.observed; this is an end candidate and may be followed by continuation |

A matching successful AskUserQuestion result can emit `reply.received`. A matching executed tool result can emit `approval.resolved`; this observes local execution and grants no permission. Exact hashed call/request/turn bindings are required. Missing or reused identifiers preserve uncertainty. A bounded hashed-only local binding cache keeps late tool results attached to their original turn.

Explicit event IDs/sequences and unique tool-use IDs provide deduplication keys. Hooks lacking a stable upstream identifier retain normal Outbox retry semantics; body text is never hashed to guess identity. No ZCode hook proves whole-task completion, so this integration never emits `run.completed`. These are unit-tested mappings, not physical-device or installed-version verification.
