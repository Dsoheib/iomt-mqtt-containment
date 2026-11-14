#!/usr/bin/env python3
"""Start and stop the scratch evaluation broker on 127.0.0.1:19783."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

EVAL = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 19783
LOG_DIR = Path("/tmp/labeltest")
PID_FILE = LOG_DIR / "ab-broker.pid"
CONF_WITH = LOG_DIR / "mosquitto-with.conf"
CONF_WITHOUT = LOG_DIR / "mosquitto-without.conf"


def _prepare_log_dir() -> None:
    """Mosquitto drops to user 'mosquitto' after start; the log dir must stay writable."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(LOG_DIR, 0o1777)
    except PermissionError:
        pass
    for name in ("eval-broker.log", "eval-events.log"):
        p = LOG_DIR / name
        try:
            p.touch(exist_ok=True)
            os.chmod(p, 0o666)
        except PermissionError:
            pass


def _write_conf(
    path: Path,
    with_plugin: bool,
    max_inflight: int = 100,
    no_kick: bool = False,
) -> None:
    _prepare_log_dir()
    plugin = EVAL / "contain.so"
    passwords = EVAL / "passwords"
    lines = [
        "listener 19783 127.0.0.1",
        "allow_anonymous false",
        "use_username_as_clientid true",
        f"password_file {passwords}",
        "persistence false",
        "queue_qos0_messages false",
        "max_queued_messages 100000",
        f"max_inflight_messages {max_inflight}",
        "max_keepalive 65535",
        f"log_dest file {LOG_DIR / 'eval-broker.log'}",
        "log_type all",
    ]
    if with_plugin:
        if not plugin.is_file():
            raise SystemExit(f"missing plugin {plugin}; compile contain.c first")
        lines += [
            f"plugin {plugin}",
            f"plugin_opt_password_file {passwords}",
            "plugin_opt_admin_prefix clinical-",
        ]
        if no_kick:
            lines.append("plugin_opt_no_kick 1")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def port_busy() -> bool:
    try:
        out = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return bool(out.strip())
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def stop() -> None:
    if PID_FILE.is_file():
        try:
            pid = int(PID_FILE.read_text().strip())
            os.kill(pid, signal.SIGTERM)
        except (ValueError, ProcessLookupError, PermissionError):
            pass
        PID_FILE.unlink(missing_ok=True)
    # leftover listener
    try:
        out = subprocess.check_output(
            ["lsof", "-t", f"-iTCP:{PORT}", "-sTCP:LISTEN"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        for pid in out.split():
            try:
                os.kill(int(pid), signal.SIGTERM)
            except (ValueError, ProcessLookupError, PermissionError):
                pass
    except subprocess.CalledProcessError:
        pass
    for _ in range(40):
        if not port_busy():
            return
        time.sleep(0.1)
    raise SystemExit(f"port {PORT} still busy after stop")


def start(
    with_plugin: bool,
    max_inflight: int = 100,
    no_kick: bool = False,
) -> subprocess.Popen:
    stop()
    if with_plugin and no_kick:
        conf = LOG_DIR / "mosquitto-with-nokick.conf"
    elif with_plugin:
        conf = CONF_WITH
    else:
        conf = CONF_WITHOUT
    _write_conf(conf, with_plugin, max_inflight=max_inflight, no_kick=no_kick)
    (LOG_DIR / "eval-events.log").write_text("", encoding="utf-8")
    try:
        os.chmod(LOG_DIR / "eval-events.log", 0o666)
    except PermissionError:
        pass
    err_log = LOG_DIR / "mosquitto-stderr.log"
    err_f = open(err_log, "w", encoding="utf-8")
    try:
        os.chmod(err_log, 0o666)
    except PermissionError:
        pass
    proc = subprocess.Popen(
        ["mosquitto", "-c", str(conf)],
        stdout=subprocess.DEVNULL,
        stderr=err_f,
    )
    err_f.close()
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    for _ in range(50):
        if port_busy():
            return proc
        if proc.poll() is not None:
            detail = ""
            try:
                detail = (LOG_DIR / "mosquitto-stderr.log").read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            raise SystemExit(
                "mosquitto exited before listen"
                + (f":\n{detail.strip()}" if detail.strip() else "")
            )
        time.sleep(0.1)
    raise SystemExit("mosquitto did not listen on 19783")
