#!/usr/bin/env python3
"""H8 floor-refusal count. Plan section 11.61, fourth amendment.

The previous script, hash bf2dd8a1, was started. Light and typical finished
with no refusal. Degraded never started: its profile already contains
loss 2%, and adding loss 100% made tc reject the qdisc. A blackout now
keeps the profile delay and distribution and uses a single loss 100%.
The open profile is unchanged.

Mosquitto 2.0.22 handles a reconnect in one call. It authenticates the
new connection, disconnects the old one, then sends CONNACK. It does not
return to the poll loop in between, so a publish on the old socket cannot
be delivered after the plugin has switched to the new connection. An ack
on that socket after CONNACK is impossible. Those publishes are loss.

The stall is still 20 s, inside the 45 s keepalive drop. The old socket
stays open and keeps publishing while the new connection authenticates
and sends catch-up. The 70 s blackout is catch-up after the session expires.

A refusal is an ACL DENY line, or an MQTT reason code of 0x80 or higher.
One refusal refutes. A missing ack with no DENY is loss. The run is
incomplete only when the takeover connect does not log AUTH for that
client. A hold is zero refusals, with that AUTH line present.

Run on the capture PC, after this file's hash is the one in section 11.61:

    cd ~/envelope-capture/eval
    sudo -E .venv/bin/python h8_confirm.py

Wall time is about 15 to 20 minutes. Do not run a superseded script.
The hashes that must not be run begin 5a9555ed, 050feaa6, 5d2c5aa3,
and bf2dd8a1.
"""

from __future__ import annotations

import socket
import subprocess
import threading
import time

import broker_ctl
import envelope_live_test as live
import netem_ctl

PROFILES = ("light", "typical", "degraded")
CLIENTS = (
    ("cardiac-20", 2, 2.0, (
        "patient-vitals/cardiac/{}/ecg",
        "patient-vitals/cardiac/{}/heart-rate",
        "device-status/monitor/{}/health",
    ), "patient-alerts/cardiac/{}/arrhythmia"),
    ("dispenser-20", 1, 31.8, (
        "patient-medication/{}/dispensed",
        "patient-medication/{}/adherence",
        "device-status/dispenser/{}/health",
    ), "patient-alerts/dispenser/{}/event"),
    ("air-20", 0, 33.6, (
        "patient-environment/air-quality/{}/pm25",
        "patient-environment/air-quality/{}/humidity",
        "device-status/air-quality/{}/health",
    ), "patient-alerts/air-quality/{}/event"),
)
ACCEPTED = {0x00, 0x10}
ALARM_BURST = 4
CATCHUP_CYCLES = 4


def qdisc(profile, blackout):
    iface = netem_ctl._iface()
    parts = netem_ctl.PROFILES[profile].split()
    if blackout:
        kept = []
        index = 0
        while index < len(parts):
            if parts[index] == "loss":
                index += 2
                continue
            kept.append(parts[index])
            index += 1
        parts = kept + ["loss", "100%"]
    cmd = ["tc", "qdisc", "replace", "dev", iface, "root", "netem"] + parts
    subprocess.check_call(cmd)
    print("netem", profile, "blackout" if blackout else "open", flush=True)


def connect_30(username):
    """Keepalive 30 s and clean_start false, as client.py does. Session expiry 3600 s."""
    props = bytes([0x11]) + (3600).to_bytes(4, "big")
    flags = 0x80 | 0x40
    user = username.encode()
    password = f"pw-{username}".encode()
    tail = bytearray()
    tail += len(user).to_bytes(2, "big") + user
    tail += len(user).to_bytes(2, "big") + user
    tail += len(password).to_bytes(2, "big") + password
    body = b"\x00\x04MQTT\x05" + bytes([flags]) + (30).to_bytes(2, "big")
    body += live.enc_len(len(props)) + props + tail
    sock = socket.create_connection((live.HOST, live.PORT), timeout=8)
    sock.settimeout(8)
    sock.sendall(bytes([0x10]) + live.enc_len(len(body)) + body)
    header, data = live.read_pkt(sock)
    reason = data[1] if header == 0x20 and len(data) > 1 else None
    if reason not in (0, None):
        sock.close()
        raise SystemExit(f"CONNECT {username} reason={reason}")
    return sock


def publish_reason(sock, topic, payload, qos, packet_id, wait_s):
    raw_topic = topic.encode()
    raw_payload = payload.encode()
    body = len(raw_topic).to_bytes(2, "big") + raw_topic
    if qos:
        body += packet_id.to_bytes(2, "big")
    body += bytes([0]) + raw_payload
    header = {0: 0x30, 1: 0x32, 2: 0x34}[qos]
    sock.sendall(bytes([header]) + live.enc_len(len(body)) + body)
    if qos == 0:
        return None
    want = 0x40 if qos == 1 else 0x50
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        kind, data = live.read_pkt(sock)
        if kind & 0xF0 != want:
            continue
        reason = data[2] if len(data) >= 3 else 0
        if qos == 2 and reason in ACCEPTED:
            rel = bytes([0x62, 0x02]) + packet_id.to_bytes(2, "big")
            sock.sendall(rel)
            while time.monotonic() < deadline:
                kind, _data = live.read_pkt(sock)
                if kind & 0xF0 == 0x70:
                    break
        return reason
    return "no-ack"


class Tally:
    def __init__(self):
        self._lock = threading.Lock()
        self.offered = 0
        self.accepted = 0
        self.bad_reason = 0
        self.loss = 0
        self.takeover_auth = False
        self.deny_lines = []
        self.notes = []

    def add(self, label, outcome, detail, after=False):
        del after
        with self._lock:
            self.offered += 1
            if outcome == "accepted":
                self.accepted += 1
            elif outcome == "refused":
                self.bad_reason += 1
                self.notes.append(f"REFUSED {label} {detail}")
            else:
                self.loss += 1
                self.notes.append(f"LOSS {label} {detail}")


def offer(sock, tally, client, topic, payload, qos, packet_id, label, wait_s, after=False):
    try:
        reason = publish_reason(sock, topic, payload, qos, packet_id, wait_s)
    except (ConnectionError, TimeoutError, OSError, socket.timeout) as exc:
        reason = f"socket:{exc.__class__.__name__}"
    if isinstance(reason, int) and reason not in ACCEPTED:
        tally.add(label, "refused", f"reason={reason}", after=after)
    elif reason is None and after:
        tally.add(label, "loss", "old socket after takeover")
    elif reason in (0, 16) or reason is None:
        tally.add(label, "accepted", "")
    else:
        tally.add(label, "loss", f"reason={reason}", after=after)
    return packet_id + 1


def cycle(sock, tally, client, topics, qos, packet_id, label, wait_s, after=False):
    index = client.split("-", 1)[1]
    for step, pattern in enumerate(topics):
        packet_id = offer(
            sock, tally, client, pattern.format(index),
            f"{label}-{step}", qos, packet_id, f"{label}:vital{step}", wait_s, after,
        )
    return packet_id


def alarm(sock, tally, client, topic_fmt, qos, packet_id, label, wait_s, after=False):
    index = client.split("-", 1)[1]
    return offer(
        sock, tally, client, topic_fmt.format(index),
        label, qos, packet_id, label, wait_s, after,
    )


def during(sock, tally, client, topics, qos, alarm_fmt, packet_id, seconds, interval, label):
    """Publish into the open socket for `seconds`. Short ack wait: the network is black."""
    sock.settimeout(0.5)
    end = time.monotonic() + seconds
    n = 0
    next_at = time.monotonic()
    while time.monotonic() < end:
        if time.monotonic() >= next_at or n == 0:
            packet_id = cycle(sock, tally, client, topics, qos, packet_id, f"{label}-{n}", 0.5)
            if n == 0:
                packet_id = alarm(
                    sock, tally, client, alarm_fmt, qos, packet_id, f"{label}-alarm", 0.5,
                )
            n += 1
            next_at = time.monotonic() + interval
        time.sleep(min(0.5, max(0.0, end - time.monotonic())))
    return packet_id


def run_client(profile, client, qos, interval, topics, alarm_fmt):
    tally = Tally()
    pos = live.log_size()
    packet_id = 1
    old = connect_30(client)
    packet_id = cycle(old, tally, client, topics, qos, packet_id, "baseline", 8)
    for n in range(ALARM_BURST):
        packet_id = alarm(old, tally, client, alarm_fmt, qos, packet_id, f"episode-{n}", 8)
    time.sleep(1)
    packet_id = alarm(old, tally, client, alarm_fmt, qos, packet_id, "isolated", 8)

    qdisc(profile, True)
    packet_id = during(
        old, tally, client, topics, qos, alarm_fmt, packet_id, 20, interval, "stall",
    )
    qdisc(profile, False)

    authed = threading.Event()
    fresh_box = {}

    def keep_old():
        packet = 5000
        sent_after = 0
        total = 0
        alarmed = False
        old.settimeout(0.5)
        while sent_after < CATCHUP_CYCLES and total < 24:
            phase = "takeover-after" if authed.is_set() else "takeover-during"
            packet = cycle(
                old, tally, client, topics, qos, packet, f"{phase}-{total}", 0.5,
                after=authed.is_set(),
            )
            if authed.is_set() and not alarmed:
                packet = alarm(
                    old, tally, client, alarm_fmt, qos, packet, "takeover-after-alarm", 0.5,
                    after=True,
                )
                alarmed = True
            if authed.is_set():
                sent_after += 1
            total += 1

    worker = threading.Thread(target=keep_old, daemon=True)
    fresh = None
    worker.start()
    try:
        takeover_at = live.log_size()
        fresh = connect_30(client)
        fresh_box["sock"] = fresh
        authed.set()
        tally.takeover_auth = f"AUTH id={client} " in live.log_since(takeover_at)
        for n in range(CATCHUP_CYCLES):
            packet_id = cycle(
                fresh, tally, client, topics, qos, packet_id, f"stall-catchup-{n}", 8,
            )
        packet_id = alarm(
            fresh, tally, client, alarm_fmt, qos, packet_id, "stall-catchup-alarm", 8,
        )
        worker.join(30)

        qdisc(profile, True)
        packet_id = during(
            fresh, tally, client, topics, qos, alarm_fmt, packet_id, 70, interval, "blackout",
        )
        qdisc(profile, False)
        later = connect_30(client)
        fresh_box["later"] = later
        for n in range(CATCHUP_CYCLES):
            packet_id = cycle(
                later, tally, client, topics, qos, packet_id, f"expiry-catchup-{n}", 8,
            )
        packet_id = alarm(
            later, tally, client, alarm_fmt, qos, packet_id, "expiry-catchup-alarm", 8,
        )
        text = live.log_since(pos)
        if f"ESCALATE id={client} " in text:
            try:
                later.close()
            except OSError:
                pass
            later = connect_30(client)
            fresh_box["later"] = later
            packet_id = cycle(later, tally, client, topics, qos, packet_id, "after-kick", 8)
            packet_id = alarm(
                later, tally, client, alarm_fmt, qos, packet_id, "after-kick-alarm", 8,
            )
    finally:
        worker.join(5)
        time.sleep(2)
        for sock in (fresh_box.get("later"), fresh, old):
            if sock is None:
                continue
            try:
                sock.close()
            except OSError:
                pass
    for line in live.log_since(pos).splitlines():
        if f"id={client} " in line and "ACL DENY" in line:
            tally.deny_lines.append(line.strip())
    return tally


def main():
    if not netem_ctl.available():
        raise SystemExit(
            "H8 needs netem on Linux as root. Run this on the capture PC: "
            "sudo -E .venv/bin/python h8_confirm.py"
        )
    print("h8_confirm takeover-window start", flush=True)
    broker_ctl.start(with_plugin=True)
    grand_deny = 0
    grand_bad = 0
    grand_loss = 0
    grand_offered = 0
    grand_missed = 0
    try:
        for profile in PROFILES:
            qdisc(profile, False)
            print(f"profile {profile}", flush=True)
            for client, qos, interval, topics, alarm_fmt in CLIENTS:
                tally = run_client(profile, client, qos, interval, topics, alarm_fmt)
                missed = not tally.takeover_auth
                print(
                    f"{profile} {client} offered={tally.offered} "
                    f"accepted={tally.accepted} bad_reason={tally.bad_reason} "
                    f"deny={len(tally.deny_lines)} loss={tally.loss} "
                    f"takeover_auth={int(tally.takeover_auth)}",
                    flush=True,
                )
                for note in tally.notes:
                    print(f"  {note}", flush=True)
                for line in tally.deny_lines:
                    print(f"  {line}", flush=True)
                grand_offered += tally.offered
                grand_bad += tally.bad_reason
                grand_deny += len(tally.deny_lines)
                grand_loss += tally.loss
                grand_missed += 1 if missed else 0
    finally:
        netem_ctl.clear()
        broker_ctl.stop()
    if grand_deny or grand_bad:
        verdict = "refuted"
    elif grand_missed:
        verdict = "incomplete: takeover AUTH line missing"
    else:
        verdict = "holds on this offered set"
    print(
        f"H8 offered={grand_offered} bad_reason={grand_bad} "
        f"deny={grand_deny} loss={grand_loss} missed={grand_missed} verdict={verdict}",
        flush=True,
    )


if __name__ == "__main__":
    main()
