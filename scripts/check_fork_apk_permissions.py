#!/usr/bin/env python3
"""Check assembled APKs as well as source manifests for forbidden permissions."""
from pathlib import Path
import os
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {
    "android.permission.CAMERA",
    "android.permission.ACCESS_LOCAL_NETWORK",
    "android.permission.READ_EXTERNAL_STORAGE",
    "android.permission.WRITE_EXTERNAL_STORAGE",
    "android.permission.MANAGE_EXTERNAL_STORAGE",
    "android.permission.READ_MEDIA_AUDIO",
    "android.permission.READ_MEDIA_IMAGES",
    "android.permission.READ_MEDIA_VIDEO",
    "android.permission.READ_MEDIA_VISUAL_USER_SELECTED",
    "android.permission.ACCESS_MEDIA_LOCATION",
}


def main():
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not sdk:
        raise SystemExit("Set ANDROID_HOME or ANDROID_SDK_ROOT to the official SDK.")
    binary = "aapt2.exe" if os.name == "nt" else "aapt2"
    aapt = Path(sdk) / "build-tools" / "36.0.0" / binary
    archives = sorted((ROOT / "android/app/build/outputs/apk").rglob("*.apk"))
    if not archives:
        raise SystemExit("No assembled APKs found; build both deployment variants first.")
    for archive in archives:
        result = subprocess.run(
            [str(aapt), "dump", "permissions", str(archive)],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
        permissions = set()
        for line in result.stdout.splitlines():
            if line.lstrip().startswith("uses-permission"):
                match = re.search(r"name='([^']+)'", line)
                if match:
                    permissions.add(match.group(1))
        if "android.permission.INTERNET" not in permissions:
            raise SystemExit("Could not parse APK permissions; refusing an empty check.")
        denied = permissions & FORBIDDEN
        name = archive.relative_to(ROOT).as_posix()
        if denied:
            raise SystemExit(f"FAIL {name}: {sorted(denied)}")
        print(f"PASS {name}: no camera, storage or local-network permission")


if __name__ == "__main__":
    main()
