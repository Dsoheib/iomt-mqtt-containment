#!/usr/bin/env python3
"""Apply / clear declared netem. Section 11.21 profiles. Linux only."""

from __future__ import annotations

import os
import platform
import subprocess

PROFILES = {
    "typical": "delay 30ms 10ms distribution normal",
    "light": "delay 10ms 5ms distribution normal",
    "degraded": "delay 80ms 20ms loss 2% distribution normal",
}


def _iface() -> str:
    override = os.environ.get("AB_NETEM_IFACE")
    if override:
        return override
    # Prefer loopback so 127.0.0.1 traffic is delayed on Linux/WSL.
    return "lo"


def available() -> bool:
    return platform.system() == "Linux" and os.geteuid() == 0


def clear() -> None:
    if platform.system() != "Linux":
        return
    iface = _iface()
    subprocess.run(
        ["tc", "qdisc", "del", "dev", iface, "root"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def apply(profile: str) -> None:
    if profile not in PROFILES:
        raise SystemExit(f"unknown profile {profile}")
    if platform.system() != "Linux":
        print(f"netem: skipped on {platform.system()} (use the capture PC / WSL)")
        return
    if os.geteuid() != 0:
        raise SystemExit("netem needs root on Linux: re-run the shell with sudo, or AB_SKIP_NETEM=1")
    clear()
    iface = _iface()
    cmd = ["tc", "qdisc", "replace", "dev", iface, "root", "netem"] + PROFILES[profile].split()
    subprocess.check_call(cmd)
    print(f"netem {profile} on {iface}: {PROFILES[profile]}")
