#!/usr/bin/env python3
"""Containment delay. Plan sections 11.24, 11.32, 11.33.

cardiac-28 is the receiver (persistent session). clinical-typical publishes
commands. Every PUBACK/PUBREC reason code is checked; a refusal is a harness
error. On restriction the plugin kicks a live session (P3kick) unless --no-kick.

Cases (N=20 commands before t0, except pubrel which uses one QoS 2):
  connected  Receive Maximum 1, withhold acks; t0 = escalation (vital flood)
  offline    subscribe, disconnect, queue builds; t0 = admin/restrict while
             offline; then reconnect (tests the read check, not the trigger)
  pubrel     subscriber up; clinical holds PUBREL until after escalation

  .venv/bin/python containment_delay.py --profile typical --control
  .venv/bin/python containment_delay.py --profile typical --case connected
  .venv/bin/python containment_delay.py --profile typical --case connected --no-kick
  sudo .venv/bin/python containment_delay.py --profile typical
  CD_REPEATS=2 CD_SKIP_LOAD=1 .venv/bin/python containment_delay.py --profile typical --skip-netem
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import threading
import time
from pathlib import Path

import broker_ctl
import netem_ctl
from ab_latency import KINDS, device_worker, enc_len, publish, read_pkt

EVAL = Path(__file__).resolve().parent
OUT = EVAL / "cd-out"
HOST, PORT = broker_ctl.HOST, broker_ctl.PORT
EVENTS = Path("/tmp/labeltest/eval-events.log")

RECEIVER = "cardiac-28"
CLINICAL = "clinical-typical"
CMD_TOPIC = "device-commands/28/control"
VITALS = (
    "patient-vitals/cardiac/28/ecg",
    "patient-vitals/cardiac/28/heart-rate",
    "device-status/monitor/28/health",
)
N_COMMANDS = 20


def clear_receiver():
    subprocess.run(
        [
            "mosquitto_pub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5",
            "-u", CLINICAL, "-P", f"pw-{CLINICAL}",
            "-t", "admin/clear", "-m", RECEIVER,
        ],
        check=False,
        capture_output=True,
    )


def log_size():
    return EVENTS.stat().st_size if EVENTS.exists() else 0


def log_since(pos):
    if not EVENTS.exists():
        return ""
    with EVENTS.open(encoding="utf-8", errors="replace") as handle:
        handle.seek(pos)
        return handle.read()


def wait_escalate(pos, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for line in log_since(pos).splitlines():
            if f"ESCALATE id={RECEIVER} " in line:
                # Plugin note() uses wall time; pair with monotonic at detection.
                return time.monotonic(), line
        time.sleep(0.02)
    raise TimeoutError("no ESCALATE")


def wait_kick(pos, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for line in log_since(pos).splitlines():
            if f"KICK id={RECEIVER} " in line and "why=restrict" in line:
                return line
        time.sleep(0.02)
    raise TimeoutError("no KICK after restrict")


def wait_restrict(pos, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for line in log_since(pos).splitlines():
            if f"RESTRICT id={RECEIVER} " in line:
                return time.monotonic(), line
        time.sleep(0.02)
    raise TimeoutError("no RESTRICT")


def broker_log_has_will() -> bool:
    """True if mosquitto logged a Last-Will publish for the receiver.

    Broker presence on the will topic is the plugin's PRESENCE line, not an
    MQTT will. Kick uses with_will=false, so this must stay false.
    """
    path = Path("/tmp/labeltest/eval-broker.log")
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    needles = (
        f"Sending Will Message to {RECEIVER}",
        f"Sending will for {RECEIVER}",
        f"will for client {RECEIVER}",
    )
    return any(n in text for n in needles)


def connect_mqtt(username, password, *, clean_start, session_expiry=3600, receive_maximum=None):
    props = bytearray()
    props += bytes([0x11]) + int(session_expiry).to_bytes(4, "big")
    if receive_maximum is not None:
        props += bytes([0x21]) + int(receive_maximum).to_bytes(2, "big")
    flags = 0x80 | 0x40  # username + password
    if clean_start:
        flags |= 0x02
    user = username.encode()
    pw = password.encode()
    # client_id = username (broker use_username_as_clientid still wants a client id field)
    cid = username.encode()
    tail = bytearray()
    tail += len(cid).to_bytes(2, "big") + cid
    tail += len(user).to_bytes(2, "big") + user
    tail += len(pw).to_bytes(2, "big") + pw
    body = b"\x00\x04MQTT\x05" + bytes([flags]) + (600).to_bytes(2, "big")
    body += enc_len(len(props)) + props + tail
    sock = socket_create()
    sock.sendall(bytes([0x10]) + enc_len(len(body)) + body)
    header, data = read_pkt(sock)
    # MQTT 5 CONNACK: flags, reason, properties
    if header != 0x20 or len(data) < 2:
        sock.close()
        raise RuntimeError(f"CONNECT {username} bad CONNACK")
    reason = data[1]
    if reason != 0:
        sock.close()
        raise RuntimeError(f"CONNECT {username} reason={reason}")
    return sock


def socket_create():
    sock = socket.create_connection((HOST, PORT), timeout=5)
    sock.settimeout(2.0)
    return sock


def subscribe(sock, topic, qos=1, packet_id=1, on_publish=None):
    raw = topic.encode()
    body = packet_id.to_bytes(2, "big") + bytes([0]) + len(raw).to_bytes(2, "big") + raw + bytes([qos])
    sock.sendall(bytes([0x82]) + enc_len(len(body)) + body)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        kind, data = read_pkt(sock)
        if kind & 0xF0 == 0x90:
            # SUBACK reason codes after packet id + props
            return
        if kind & 0xF0 == 0x30 and on_publish is not None:
            on_publish(kind, data)
    raise RuntimeError("no SUBACK")


def parse_publish(kind, data):
    qos = (kind >> 1) & 0x03
    tlen = int.from_bytes(data[0:2], "big")
    topic = data[2:2 + tlen].decode()
    i = 2 + tlen
    packet_id = None
    if qos:
        packet_id = int.from_bytes(data[i:i + 2], "big")
        i += 2
    prop_len, size = _varint(data, i)
    i += size + prop_len
    payload = data[i:]
    return topic, qos, packet_id, payload


def _varint(buf, start):
    value = 0
    mult = 1
    i = start
    while True:
        digit = buf[i]
        i += 1
        value += (digit & 127) * mult
        if not (digit & 128):
            return value, i - start
        mult *= 128


def send_puback(sock, packet_id, reason=0):
    body = packet_id.to_bytes(2, "big") + bytes([reason, 0])
    sock.sendall(bytes([0x40]) + enc_len(len(body)) + body)


def send_pubrec(sock, packet_id, reason=0):
    body = packet_id.to_bytes(2, "big") + bytes([reason, 0])
    sock.sendall(bytes([0x50]) + enc_len(len(body)) + body)


def send_pubcomp(sock, packet_id, reason=0):
    body = packet_id.to_bytes(2, "big") + bytes([reason, 0])
    sock.sendall(bytes([0x70]) + enc_len(len(body)) + body)


class Receiver:
    """cardiac-28 session. Can withhold PUBACKs to build a broker queue."""

    def __init__(self, receive_maximum=1, withhold=False):
        self.receive_maximum = receive_maximum
        self.withhold = withhold
        self.sock = None
        self.pending = []  # (packet_id, qos, arrival_mono, payload)
        self.delivered = []  # (delivery_mono, payload)
        self._pub_id = 1

    def open(self, clean_start=False, resubscribe=True):
        self.sock = connect_mqtt(
            RECEIVER,
            f"pw-{RECEIVER}",
            clean_start=clean_start,
            session_expiry=3600,
            receive_maximum=self.receive_maximum,
        )
        if resubscribe:
            # Queued publishes can race SUBACK on session resume; keep them.
            subscribe(self.sock, CMD_TOPIC, qos=1, packet_id=1, on_publish=self._on_raw_publish)
        else:
            # Persistent session already has the subscription.
            self.pump(0.05)

    def close(self):
        if self.sock:
            try:
                self.sock.sendall(bytes([0xE0, 0x00]))
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def reset_session(self):
        """Wipe broker session between repeats."""
        try:
            self.sock = connect_mqtt(
                RECEIVER, f"pw-{RECEIVER}", clean_start=True, session_expiry=0
            )
            self.close()
        except Exception:
            self.close()

    def _on_raw_publish(self, kind, data):
        topic, qos, packet_id, payload = parse_publish(kind, data)
        if topic != CMD_TOPIC:
            return
        arrival = time.monotonic()
        if self.withhold and packet_id is not None:
            self.pending.append((packet_id, qos, arrival, payload))
        else:
            self._accept(packet_id, qos, arrival, payload)

    def pump(self, budget=0.05):
        if not self.sock:
            return
        end = time.monotonic() + budget
        self.sock.settimeout(0.05)
        while time.monotonic() < end:
            try:
                kind, data = read_pkt(self.sock)
            except TimeoutError:
                # A 30 ms netem gap is longer than this timeout. Keep the
                # budget; the old return made a full queue look like 2-4.
                continue
            except Exception:
                return
            if kind & 0xF0 != 0x30:
                continue
            self._on_raw_publish(kind, data)

    def _accept(self, packet_id, qos, arrival, payload):
        now = time.monotonic()
        self.delivered.append((now, payload))
        if packet_id is None or not self.sock:
            return
        try:
            if qos == 1:
                send_puback(self.sock, packet_id, 0)
            elif qos == 2:
                send_pubrec(self.sock, packet_id, 0)
        except OSError:
            pass

    def release_pending(self):
        """Ack and count as received now (after t0)."""
        self.withhold = False
        pending = self.pending
        self.pending = []
        for packet_id, qos, _arrival, payload in pending:
            self._accept(packet_id, qos, time.monotonic(), payload)

    def count_inflight_as_residual(self):
        """Count already-on-client commands after kick without needing a live socket."""
        now = time.monotonic()
        pending = self.pending
        self.pending = []
        self.withhold = False
        for _packet_id, _qos, _arrival, payload in pending:
            self.delivered.append((now, payload))

    def flood_evidence(self, n=12):
        """Repeat one cardiac vital at QoS 0 until the broker can read it.

        The profile expects QoS 2, so each publish is a QoS miss, and
        repeating one topic breaks order. Three processed publishes escalate.
        QoS 2 was stalling on PUBREC once netem and the floor load pushed
        the handshake past the socket timeout, so the flood stopped before
        three events and the harness reported no ESCALATE.
        """
        for i in range(n):
            try:
                publish(self.sock, VITALS[0], f"ev-{i}-{time.monotonic():.6f}", 0, 0)
            except OSError:
                return
            self.pump(0.02)


def clinical_connect():
    return connect_mqtt(CLINICAL, f"pw-{CLINICAL}", clean_start=True, session_expiry=0)


def publish_command_checked(sock, payload, qos, packet_id, hold_pubrel=False):
    raw_topic = CMD_TOPIC.encode()
    raw_payload = payload.encode()
    body = len(raw_topic).to_bytes(2, "big") + raw_topic
    body += packet_id.to_bytes(2, "big")
    body += bytes([0]) + raw_payload
    header = {1: 0x32, 2: 0x34}[qos]
    sock.sendall(bytes([header]) + enc_len(len(body)) + body)
    want = 0x40 if qos == 1 else 0x50
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        kind, data = read_pkt(sock)
        if kind & 0xF0 != want:
            continue
        # MQTT 5: packet id + reason + props. Some builds send id only.
        if len(data) < 2:
            raise RuntimeError(f"short ack {kind:#x} len={len(data)}")
        reason = data[2] if len(data) >= 3 else 0
        if reason not in (0, 16):
            raise RuntimeError(
                f"refused publish reason={reason:#x} (harness error, not a zero)"
            )
        if qos == 1:
            return None
        if hold_pubrel:
            return packet_id
        sock.sendall(bytes([0x62, 0x02]) + packet_id.to_bytes(2, "big") + bytes([0x00, 0x00]))
        while time.monotonic() < deadline:
            kind2, data2 = read_pkt(sock)
            if kind2 & 0xF0 == 0x70:
                reason2 = data2[2] if len(data2) >= 3 else 0
                if reason2 not in (0,):
                    raise RuntimeError(f"PUBCOMP reason={reason2:#x}")
                return None
        raise RuntimeError("no PUBCOMP")
    raise RuntimeError("no PUBACK/PUBREC")


def release_pubrel(sock, packet_id):
    sock.sendall(bytes([0x62, 0x02]) + packet_id.to_bytes(2, "big") + bytes([0x00, 0x00]))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        kind, data = read_pkt(sock)
        if kind & 0xF0 == 0x70:
            if len(data) >= 3 and data[2] not in (0,):
                raise RuntimeError(f"PUBCOMP reason={data[2]:#x}")
            return
    raise RuntimeError("no PUBCOMP after PUBREL")


def start_load(stop_at, errors):
    n = 89
    start = threading.Barrier(n + 1)
    threads = []
    for kind, interval, qos, topics in KINDS:
        for index in range(30):
            if kind == "cardiac" and index == 28:
                continue
            t = threading.Thread(
                target=device_worker,
                args=(kind, interval, qos, topics, index, start, stop_at, errors),
                daemon=True,
            )
            threads.append(t)
            t.start()
    start.wait()
    return threads


def one_repeat(case, plugin_on, kick_on=True):
    clear_receiver()
    rx = Receiver(receive_maximum=1, withhold=(case == "connected"))
    rx.reset_session()
    clinical = clinical_connect()
    held_mid = None
    kick_line = None
    will_seen = False
    reconnect_extra = None

    if case == "connected":
        rx.open(clean_start=False)
        time.sleep(0.1)
        for i in range(N_COMMANDS):
            publish_command_checked(clinical, f"cmd-{i}-{time.monotonic():.6f}", 1, i + 1)
            rx.pump(0.05)
        if len(rx.pending) < 1:
            raise RuntimeError(
                f"connected queue empty before t0 (pending={len(rx.pending)}); "
                "Receive Maximum / inflight did not hold a command"
            )
        pending_before_t0 = len(rx.pending)
        if plugin_on:
            flood_pos = log_size()
            rx.flood_evidence(12)
            t0, _ = wait_escalate(flood_pos)
            if kick_on:
                kick_line = wait_kick(flood_pos)
                # In-flight command already on the client; queue stays at broker.
                rx.count_inflight_as_residual()
                before = len(rx.delivered)
                rx.close()
                time.sleep(0.05)
                rx.open(clean_start=False)
                rx.pump(0.5)
                time.sleep(0.3)
                rx.pump(0.5)
                reconnect_extra = len(rx.delivered) - before
            else:
                rx.release_pending()
                # Inflight is 1, so each further command waits a round trip.
                # Under netem that is slower than the old 1 s of pumping.
                rx.pump(4.0)
        else:
            t0 = time.monotonic()
            time.sleep(0.05)
            pending_before_t0 = len(rx.pending)
            rx.release_pending()
            rx.pump(0.5)
            time.sleep(0.5)
            rx.pump(0.5)
        will_seen = broker_log_has_will()

    elif case == "offline":
        # Restrict while offline via the operator path. The reconnect's
        # read check is what this case measures; nothing is discarded.
        pending_before_t0 = 0
        rx.withhold = False
        rx.receive_maximum = 100
        rx.open(clean_start=False)
        time.sleep(0.1)
        rx.close()
        time.sleep(0.1)
        for i in range(N_COMMANDS):
            publish_command_checked(clinical, f"cmd-{i}-{time.monotonic():.6f}", 1, i + 1)
        if plugin_on:
            restrict_pos = log_size()
            publish(clinical, "admin/restrict", RECEIVER, 1, 9001)
            t0, _ = wait_restrict(restrict_pos)
            # No live session: kick is a no-op; do not wait for KICK.
        else:
            t0 = time.monotonic()
            time.sleep(0.05)
        # Subscription already in the persistent session; do not SUBSCRIBE
        # again (that race used to drop the queued PUBLISHes).
        rx.open(clean_start=False, resubscribe=False)
        rx.pump(0.5)
        time.sleep(0.5)
        rx.pump(1.0)

    elif case == "pubrel":
        rx.withhold = False
        rx.receive_maximum = 100
        rx.open(clean_start=False)
        time.sleep(0.1)
        held_mid = publish_command_checked(
            clinical, f"cmd-qos2-{time.monotonic():.6f}", 2, 1, hold_pubrel=True
        )
        pending_before_t0 = 0
        if plugin_on:
            flood_pos = log_size()
            rx.flood_evidence(12)
            t0, _ = wait_escalate(flood_pos)
            if kick_on:
                kick_line = wait_kick(flood_pos)
                # Session kicked; reopen so clinical PUBREL can finish cleanly.
                try:
                    rx.close()
                except Exception:
                    pass
                time.sleep(0.05)
                rx.open(clean_start=False)
            release_pubrel(clinical, held_mid)
            rx.pump(0.5)
            time.sleep(0.5)
            rx.pump(0.5)
        else:
            t0 = time.monotonic()
            time.sleep(0.05)
            release_pubrel(clinical, held_mid)
            rx.pump(0.5)
            time.sleep(0.5)
            rx.pump(0.5)

    elif case == "abuse":
        # one_repeat already reset the session once. A second reset made the
        # open the second reconnect in 600 s, so the reconnect rule fired
        # before the flood. Leave that reset alone: one reconnect, budget
        # only, then the three vitals in order at the profile QoS.
        pending_before_t0 = 0
        rx.withhold = False
        rx.receive_maximum = 100
        time.sleep(0.05)
        rx.open(clean_start=False)
        time.sleep(0.05)
        flood_pos = log_size()
        packet = 1
        try:
            for _cycle in range(8):
                for topic in VITALS:
                    publish(rx.sock, topic, f"abuse-{packet}", 2, packet)
                    packet = (packet + 1) & 0xFFFF or 1
        except (OSError, RuntimeError):
            # Escalation kicks the live session and the QoS 2 handshake
            # dies. The result is the ESCALATE line, which is already logged.
            pass
        t0, kick_line = wait_escalate(flood_pos, timeout=30.0)
    else:
        raise ValueError(case)

    after = [(ts, payload) for ts, payload in rx.delivered if ts >= t0]
    count = len(after)
    delay = 0.0 if count == 0 else max(ts for ts, _ in after) - t0
    try:
        clinical.close()
    except Exception:
        pass
    rx.close()
    return {
        "count": count,
        "delay_s": max(0.0, delay),
        "t0_mono": t0,
        "pending_at_release": len(rx.pending),
        "pending_before_t0": pending_before_t0 if case == "connected" else None,
        "plugin": plugin_on,
        "kick": bool(kick_on and plugin_on),
        "kick_line": kick_line,
        "will_seen": will_seen if case == "connected" else None,
        "reconnect_extra": reconnect_extra,
    }


def run_case(profile, case, repeats, plugin_on, kick_on=True):
    results = []
    for i in range(repeats):
        mode = "off" if not plugin_on else ("kick" if kick_on else "no-kick")
        print(f"{profile} {case} plugin={mode} repeat {i + 1}/{repeats}", flush=True)
        try:
            row = one_repeat(case, plugin_on, kick_on=kick_on)
            results.append(row)
            extra = ""
            if row.get("kick_line"):
                extra += f" kick=yes"
            if row.get("reconnect_extra") is not None:
                extra += f" reconnect_extra={row['reconnect_extra']}"
            if row.get("will_seen"):
                extra += " WILL_SEEN"
            print(f"  count={row['count']} delay_s={row['delay_s']:.6f}{extra}", flush=True)
        except Exception as exc:
            print(f"  FAIL {exc}", flush=True)
            results.append({"count": None, "delay_s": None, "error": str(exc)})
        clear_receiver()
        time.sleep(0.2)
    counts = [r["count"] for r in results if r.get("count") is not None]
    delays = [r["delay_s"] for r in results if r.get("delay_s") is not None]
    summary = {
        "profile": profile,
        "case": case,
        "plugin": plugin_on,
        "kick": bool(kick_on and plugin_on),
        "netem": "loopback both directions; paper says so",
        "clock": "monotonic",
        "repeats": repeats,
        "count_median": statistics.median(counts) if counts else None,
        "count_max": max(counts) if counts else None,
        "delay_median_s": statistics.median(delays) if delays else None,
        "delay_max_s": max(delays) if delays else None,
        "rows": results,
    }
    if not plugin_on:
        tag = "control"
    elif kick_on:
        tag = "plugin"
    else:
        tag = "plugin_nokick"
    path = OUT / profile / f"{case}_{tag}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in summary if k != "rows"}, indent=2))
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=sorted(netem_ctl.PROFILES), required=True)
    parser.add_argument("--case", choices=("connected", "offline", "pubrel", "abuse", "all"), default="all")
    parser.add_argument("--skip-netem", action="store_true")
    parser.add_argument(
        "--control",
        action="store_true",
        help="plugin off; connected and offline must show count 20 (queues exist)",
    )
    parser.add_argument(
        "--no-kick",
        action="store_true",
        help="plugin on but plugin_opt_no_kick; connected residual stays ~20",
    )
    args = parser.parse_args()
    repeats = int(os.environ.get("CD_REPEATS", "20"))
    skip_load = os.environ.get("CD_SKIP_LOAD") == "1"
    skip_netem = args.skip_netem or os.environ.get("AB_SKIP_NETEM") == "1"
    plugin_on = not args.control
    kick_on = plugin_on and not args.no_kick

    if args.control and args.no_kick:
        raise SystemExit("--control and --no-kick are mutually exclusive")
    if args.case == "abuse" and (args.control or args.no_kick):
        raise SystemExit("--case abuse runs with the plugin and the kick")

    if args.control:
        repeats = int(os.environ.get("CD_REPEATS", "1"))
        if args.case == "all":
            cases = ("connected", "offline")
        else:
            cases = (args.case,)
    elif args.no_kick:
        # Comparison variant: connected residual of 20 without kick.
        cases = ("connected",) if args.case in ("all", "connected") else (args.case,)
    elif args.case == "abuse":
        repeats = int(os.environ.get("CD_REPEATS", "1"))
        cases = ("abuse",)
    else:
        cases = ("connected", "offline", "pubrel") if args.case == "all" else (args.case,)

    if not skip_netem:
        netem_ctl.apply(args.profile)
    else:
        print("netem: skipped")

    # max_inflight 1 enforces the connected-case queue even if a client
    # Receive Maximum property is ignored by the broker build.
    broker_ctl.start(with_plugin=plugin_on, max_inflight=1, no_kick=args.no_kick)
    load_threads = []
    load_errors = []
    stop_at = time.monotonic() + 7200
    try:
        if not skip_load and not args.control:
            load_threads = start_load(stop_at, load_errors)
            time.sleep(2)
        for case in cases:
            summary = run_case(args.profile, case, repeats, plugin_on, kick_on=kick_on)
            if args.control and case in ("connected", "offline"):
                if not summary["count_max"] or summary["count_max"] < 1:
                    raise SystemExit(
                        f"CONTROL FAIL: {case} count is 0 with plugin off - "
                        "the harness never built a queue"
                    )
                print(f"CONTROL OK: {case} count > 0 with plugin off")
            if plugin_on and case == "abuse":
                ok = [r for r in summary["rows"] if r.get("count") is not None]
                if len(ok) != summary["repeats"]:
                    raise SystemExit("ABUSE FAIL: ordered catch-up flood did not escalate")
                print("ABUSE OK: ordered flood after reconnect became suspect")
            if plugin_on and case in ("connected", "pubrel"):
                ok = [r for r in summary["rows"] if r.get("count") is not None]
                if not ok:
                    raise SystemExit(
                        f"ESCALATE FAIL: {args.profile} {case} had no successful repeat"
                    )
            if plugin_on and kick_on and case == "connected":
                row0 = next(r for r in summary["rows"] if r.get("count") is not None)
                if not row0.get("kick_line"):
                    raise SystemExit("SMOKE FAIL: connected kick path logged no KICK")
                if row0.get("will_seen"):
                    raise SystemExit("SMOKE FAIL: MQTT will published on kick")
                if summary["count_max"] is not None and summary["count_max"] > 3:
                    raise SystemExit(
                        f"SMOKE FAIL: connected+kick count_max={summary['count_max']} "
                        "(expected about 1 in-flight, not the full queue)"
                    )
                print("KICK OK: connected residual near in-flight, KICK logged, no will")
            if plugin_on and case == "offline":
                if summary["count_max"] not in (0,):
                    raise SystemExit(
                        f"SMOKE FAIL: offline+plugin count_max={summary['count_max']} "
                        "(expected 0: read check at reconnect)"
                    )
                print("OFFLINE OK: reconnect read check dropped the queue")
            if plugin_on and not kick_on and case == "connected":
                if not summary["count_max"] or summary["count_max"] < 10:
                    raise SystemExit(
                        f"NO-KICK FAIL: expected residual near 20, got "
                        f"count_max={summary['count_max']}"
                    )
                print("NO-KICK OK: connected residual stays large without kick")
    finally:
        for t in load_threads:
            t.join(timeout=0.1)
        broker_ctl.stop()
        if not skip_netem:
            netem_ctl.clear()


if __name__ == "__main__":
    main()
