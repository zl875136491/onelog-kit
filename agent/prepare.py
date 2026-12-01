"""Resolve Docker json-file inputs and the initial history window."""

import argparse
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path


def tail_offset(path, limit):
    """Find the byte offset of the last `limit` physical lines with bounded memory."""
    with path.open("rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        if position == 0:
            return 0
        handle.seek(position - 1)
        remaining = limit + int(handle.read(1) == b"\n")
        while position > 0:
            end = position
            position = max(0, position - 65536)
            handle.seek(position)
            chunk = handle.read(end - position)
            boundary = len(chunk)
            while (boundary := chunk.rfind(b"\n", 0, boundary)) != -1:
                remaining -= 1
                if remaining == 0:
                    return position + boundary + 1
    return 0


def identifier(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", value):
        raise argparse.ArgumentTypeError("use alphanumeric characters, a dot, hyphen or underscore")
    return value


def docker_log_path(name):
    container, = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", "--", name]))
    if container["HostConfig"]["LogConfig"]["Type"] != "json-file" or not container["LogPath"]:
        raise ValueError(f"{name} must use the Docker json-file driver")
    return Path(container["LogPath"])


def history_window(log_path):
    now = datetime.now(timezone.utc)
    return {
        "history_since": (now - timedelta(hours=1)).isoformat(),
        "history_end": now.isoformat(),
        "history_offset": tail_offset(log_path, 10000),
    }
