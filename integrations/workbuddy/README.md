# WorkBuddy desktop read-only hook template

The local desktop plugin template provides evidence for `TaskCompleted`, `PermissionRequest`, `Stop` and `SessionEnd`. Hook coverage and stdin schemas can vary by WorkBuddy version. Capability values remain `unknown` until that installed version is tested. This template is not a claim of verified desktop delivery.

The observer reads only stdin JSON, never transcript bodies or process lists. It discards prompts, tool arguments, answers, errors and assistant prose before enqueueing. It always exits 0 with `{}` and cannot approve, deny, modify tool parameters or control a task. A separate collector sender delivers the safe Outbox events.

## Manual installation

1. Keep this checkout in a stable location. Create a local mapping JSON (`{}` is valid), and an existing parent directory for the Outbox SQLite file. Use neutral project aliases for confidential workspace names.
2. Replace all placeholders in [the template](hooks.example.json): absolute Python 3.10+ executable, [observe.py](observe.py) in this checkout, Outbox file and mapping file. The supplied command quotes each path. Test quoting with the shell used by your WorkBuddy desktop installation; no credentials belong in this command.
3. Back up the installed plugin's configuration locally and merge only the four observer groups into its hook configuration, preserving all existing groups. Use WorkBuddy's supported local-plugin import/reload mechanism for your version. No external plugin is changed automatically by this repository.
4. Verify with synthetic, nonprivate sessions that the installed version actually emits each event and a stable session ID. Missing or unsupported events remain unknown; do not infer them from notification prose, question marks, output or a running process. The host template uses a 2-second timeout and the observer uses short SQLite waits.
5. To uninstall, remove only the Agent Monitor observer groups or restore the local backup.

## Evidence and limits

| Explicit Hook | V1 event |
| --- | --- |
| TaskCompleted | run.completed, only because the source explicitly names task completion |
| PermissionRequest | approval.requested |
| Stop | run.observed; an end candidate that may be followed by continuation |
| SessionEnd | turn.ended, without claiming task success |

The adapter also accepts SessionStart, UserPromptSubmit, PreToolUse, PostToolUse and PostToolUseFailure if that installed version really emits them. They are omitted from the default template because the local template does not establish their availability. AskUserQuestion is recognized only as an explicit tool call; a successful matching tool result is needed to close its exact wait. Generic `Notification` text is ignored.

Deduplication uses explicit native event IDs/sequences or unique tool-use IDs, scoped to source/session/phase. Missing IDs do not justify hashing private bodies or guessing a result. Late results use bounded hashed-only local wait bindings; ambiguous bindings remain unresolved. Unit tests exercise these mappings and neutral output; installed WorkBuddy desktop and phone behavior require separate local validation.
