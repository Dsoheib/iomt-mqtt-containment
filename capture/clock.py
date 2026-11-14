"""Shared VM time base.

Durations are measured with time.monotonic. All containers share the WSL
kernel, so those values agree. The wall clock is logged beside it and is
not used for scheduling.
"""

import time
from pathlib import Path


def write_origin(path):
    wall = time.time()
    mono = time.monotonic()
    Path(path).write_text(f"{wall:.6f}\n{mono:.6f}\n", encoding="utf-8")
    return wall, mono


def read_origin(path="/run/run_start"):
    parts = Path(path).read_text(encoding="utf-8").split()
    wall = float(parts[0])
    mono = float(parts[1]) if len(parts) > 1 else None
    return wall, mono


def stamp():
    return {"ts": time.time(), "mono": time.monotonic()}


def sleep_until(deadline):
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return
        time.sleep(left)
