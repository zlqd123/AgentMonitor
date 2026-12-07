"""Fail-open local hook. Invoke the absolute script with a fixed interpreter (-IB)."""
import json
import os
from pathlib import Path
import sys


def _parse_arguments(arguments):
    if len(arguments) == 3 and not any(str(a).startswith("-") for a in arguments):
        return arguments[0], arguments[1], arguments[2]
    source = database = mapping = None
    positional = []
    i = 0
    while i < len(arguments):
        arg = arguments[i]
        if arg == "--source" and i + 1 < len(arguments):
            source = arguments[i + 1]
            i += 2
        elif arg.startswith("--source="):
            source = arg.split("=", 1)[1]
            i += 1
        elif arg == "--db" and i + 1 < len(arguments):
            database = arguments[i + 1]
            i += 2
        elif arg.startswith("--db="):
            database = arg.split("=", 1)[1]
            i += 1
        elif arg == "--mapping" and i + 1 < len(arguments):
            mapping = arguments[i + 1]
            i += 2
        elif arg.startswith("--mapping="):
            mapping = arg.split("=", 1)[1]
            i += 1
        elif not arg.startswith("-"):
            positional.append(arg)
            i += 1
        else:
            raise ValueError("Unsupported CLI flag")
    for item in positional:
        if source is None:
            source = item
        elif database is None:
            database = item
        elif mapping is None:
            mapping = item
        else:
            raise ValueError("Unexpected extra argument")
    if not (source and database and mapping):
        raise ValueError("Missing required hook_cli arguments")
    return source, database, mapping


def main(arguments):
    try:
        # Keep even import/configuration failures inside the neutral response boundary.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from collector.activity import classify_tool_activity
        from collector.adapters import antigravity_hook, claude_hook, codex_hook
        from collector.local_titles import lookup_antigravity_title, lookup_codex_metadata
        from collector.outbox import Outbox
        from collector.redactor import Redactor

        source, database, mapping = _parse_arguments(list(arguments))
        os.umask(0o077)
        body = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(body) <= 1024 * 1024:
            record = json.loads(body)
            redactor = Redactor.load(mapping)
            with Outbox(database, redactor.config.get("max_queue_size", 4096)) as queue:
                if source == "antigravity":
                    antigravity_hook.observe(
                        record, redactor, queue,
                        title_lookup=lookup_antigravity_title,
                        activity_classifier=classify_tool_activity,
                    )
                elif source in ("claude", "claude_code"):
                    claude_hook.observe(
                        record, redactor, queue,
                        activity_classifier=classify_tool_activity,
                        title_lookup=None,
                    )
                elif source in ("zcode", "workbuddy", "dsh"):
                    # Import only the selected adapter so an absent optional bridge
                    # cannot break existing source hooks.
                    from importlib import import_module
                    adapter = import_module("collector.adapters." + source + "_hook")
                    adapter.observe(record, redactor, queue, activity_classifier=classify_tool_activity)
                elif source in ("codex", "codex_cli", "codex_desktop"):
                    if source == "codex" and not redactor.codex_source(record.get("session_id")):
                        source = os.environ.get("AGENT_MONITOR_CODEX_SOURCE") or "codex"
                    codex_hook.observe(
                        record, source, redactor, queue,
                        metadata_lookup=lookup_codex_metadata,
                        activity_classifier=classify_tool_activity,
                    )
    except Exception:
        pass  # Raw exceptions can contain paths, prompts or tool output.
    output = getattr(sys.stdout, "buffer", None)
    if output is not None:
        output.write(b"{}\n")
    else:
        sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
