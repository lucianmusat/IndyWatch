#!/usr/bin/env python3
"""Print a compact, read-only hardware and camera capability report."""

from __future__ import annotations

import glob
import os
import platform
import shutil
import subprocess
from pathlib import Path


def run(*args: str) -> str:
    executable = shutil.which(args[0])
    if not executable:
        return "unavailable"
    try:
        result = subprocess.run(
            [executable, *args[1:]],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return (result.stdout or result.stderr).strip() or f"exit {result.returncode}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"unavailable ({exc})"


def main() -> None:
    model_path = Path("/proc/device-tree/model")
    model = (
        model_path.read_bytes().rstrip(b"\0").decode(errors="replace")
        if model_path.exists()
        else "unavailable"
    )
    print(f"Board: {model}")
    print(f"Architecture: {platform.machine()}")
    print(f"Platform: {platform.platform()}")
    print(f"Python: {platform.python_version()}")
    print("CPU:")
    print(run("lscpu"))
    print("Memory:")
    print(run("free", "-h"))
    print("Storage:")
    print(run("lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT"))
    print("Filesystem space:")
    print(run("df", "-h", "/"))
    print("Camera paths:")
    for path in sorted(glob.glob("/dev/v4l/by-id/*")):
        print(f"  {path} -> {os.path.realpath(path)}")
    if not glob.glob("/dev/v4l/by-id/*"):
        print("  no stable /dev/v4l/by-id paths found")
    print("Camera formats:")
    camera = next(iter(sorted(glob.glob("/dev/v4l/by-id/*video-index0"))), "/dev/video0")
    print(run("v4l2-ctl", "-d", camera, "--list-formats-ext"))
    print("Software:")
    print(run("docker", "--version"))
    print(run("ffmpeg", "-version").splitlines()[0])


if __name__ == "__main__":
    main()
