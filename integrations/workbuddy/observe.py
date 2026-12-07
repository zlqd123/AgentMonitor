"""Run the WorkBuddy observer from this checkout with neutral fail-open output."""
from pathlib import Path
import sys

try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from collector.hook_cli import main
except Exception:
    sys.stdout.buffer.write(b"{}\n")
    raise SystemExit(0)

if __name__ == "__main__":
    raise SystemExit(main(["workbuddy", *sys.argv[1:]]))
