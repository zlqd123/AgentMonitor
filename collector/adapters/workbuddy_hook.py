"""Conservative WorkBuddy desktop hook observations; capability coverage is unverified."""
from __future__ import annotations

from collector.adapters.zcode_hook import _observe

WORKBUDDY_SOURCE = "workbuddy"
HOOK_EVENTS = {
    "SessionStart": "run.started", "UserPromptSubmit": "turn.started",
    "PreToolUse": "tool.started", "PermissionRequest": "approval.requested",
    "PostToolUse": "tool.finished", "PostToolUseFailure": "tool.failed",
    # A Stop hook can still be followed by continuation; it is not task success.
    "Stop": "run.observed", "SessionEnd": "turn.ended",
    "TaskCompleted": "run.completed",
}


def observe(record, redactor, queue, *, activity_classifier=None):
    """Trust explicit hook names only; no transcript, text, or process heuristics.

    TaskCompleted, PermissionRequest, Stop and SessionEnd have local template
    evidence. Additional lifecycle names are accepted only if that installed
    version actually emits them; advertised coverage stays unknown pending tests.
    Notification bodies are deliberately ignored because their meaning varies.
    """
    return _observe(record, redactor, queue, source=WORKBUDDY_SOURCE, events=HOOK_EVENTS,
                    approval_wait="unknown", activity_classifier=activity_classifier)
