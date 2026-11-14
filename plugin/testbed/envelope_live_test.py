#!/usr/bin/env python3
"""Connected checks for the C1' rules on the scratch broker.

A cardiac client stays connected. The legitimate run is three topics
every 2 s. The stall run pauses for 5 s without disconnecting.
Neither run is the confirmation score, and neither is H7.
"""

import socket
import subprocess
import time
from pathlib import Path

HOST, PORT = "127.0.0.1", 19783
LOG = Path("/tmp/labeltest/eval-events.log")
TOPICS = (
    "patient-vitals/cardiac/{}/ecg",
    "patient-vitals/cardiac/{}/heart-rate",
    "device-status/monitor/{}/health",
)


def enc_len(n):
    out = bytearray()
    while True:
        digit = n % 128
        n //= 128
        if n:
            digit |= 0x80
        out.append(digit)
        if not n:
            return bytes(out)


def read_pkt(sock):
    header = sock.recv(1)
    if not header:
        raise ConnectionError("closed")
    value = 0
    multiplier = 1
    while True:
        digit = sock.recv(1)[0]
        value += (digit & 127) * multiplier
        if not (digit & 128):
            break
        multiplier *= 128
    data = b""
    while len(data) < value:
        chunk = sock.recv(value - len(data))
        if not chunk:
            raise ConnectionError("short")
        data += chunk
    return header[0], data


def connect(username):
    """Keepalive 600 s, so a few minutes of silence is not a disconnect."""
    props = bytes([0x11]) + (3600).to_bytes(4, "big")
    flags = 0x02 | 0x80 | 0x40
    user = username.encode()
    password = f"pw-{username}".encode()
    tail = bytearray()
    tail += len(user).to_bytes(2, "big") + user
    tail += len(user).to_bytes(2, "big") + user
    tail += len(password).to_bytes(2, "big") + password
    body = b"\x00\x04MQTT\x05" + bytes([flags]) + (600).to_bytes(2, "big")
    body += enc_len(len(props)) + props + tail
    sock = socket.create_connection((HOST, PORT), timeout=5)
    sock.settimeout(3)
    sock.sendall(bytes([0x10]) + enc_len(len(body)) + body)
    header, data = read_pkt(sock)
    reason = data[1] if header == 0x20 and len(data) > 1 else None
    if reason not in (0, None):
        sock.close()
        raise SystemExit(f"CONNECT {username} reason={reason}")
    return sock


def publish(sock, topic, payload, qos, packet_id):
    raw_topic = topic.encode()
    raw_payload = payload.encode()
    body = len(raw_topic).to_bytes(2, "big") + raw_topic
    if qos:
        body += packet_id.to_bytes(2, "big")
    body += bytes([0]) + raw_payload
    header = {0: 0x30, 1: 0x32, 2: 0x34}[qos]
    sock.sendall(bytes([header]) + enc_len(len(body)) + body)
    if qos == 0:
        return
    want = 0x40 if qos == 1 else 0x50
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        kind, _data = read_pkt(sock)
        if kind & 0xF0 == want:
            break
    else:
        raise SystemExit(f"no ack for {topic}")
    if qos == 2:
        rel = bytes([0x62, 0x02]) + packet_id.to_bytes(2, "big")
        sock.sendall(rel)
        while time.monotonic() < deadline:
            kind, _data = read_pkt(sock)
            if kind & 0xF0 == 0x70:
                return
        raise SystemExit(f"no pubcomp for {topic}")


def wait_until(when):
    delay = when - time.monotonic()
    if delay > 0:
        time.sleep(delay)


def log_size():
    return LOG.stat().st_size if LOG.exists() else 0


def log_since(pos):
    with LOG.open(encoding="utf-8", errors="replace") as handle:
        handle.seek(pos)
        return handle.read()


def count_kind(text, client, kind, why=None):
    found = 0
    for line in text.splitlines():
        if f"id={client} " not in line:
            continue
        if f"ENVELOPE {kind}" not in line:
            continue
        if why and f"why={why}" not in line:
            continue
        found += 1
    return found


def subscribe(client, count, seconds):
    topics = []
    for pattern in TOPICS:
        topics.extend(["-t", pattern.format(client.split("-", 1)[1])])
    return subprocess.Popen(
        [
            "mosquitto_sub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5",
            "-u", "logger-typical", "-P", "pw-logger-typical",
            *topics, "-q", "2", "-C", str(count), "-W", str(seconds),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )


def send_cycle(sock, client, stamp, packet_id):
    index = client.split("-", 1)[1]
    for step, pattern in enumerate(TOPICS):
        wait_until(stamp + step * 0.01)
        publish(sock, pattern.format(index), f"{client}-{stamp:.3f}-{step}", 2, packet_id)
        packet_id += 1
    return packet_id


def legitimate(client="cardiac-8", cycles=90):
    """Three topics every 2 s. cycles=90 is three minutes."""
    sub = subscribe(client, cycles * 3, cycles * 2 + 30)
    time.sleep(0.3)
    sock = connect(client)
    pos = log_size()
    packet_id = 1
    start = time.monotonic()
    late = 0.0
    try:
        for n in range(cycles):
            target = start + n * 2.0
            late = max(late, time.monotonic() - target)
            packet_id = send_cycle(sock, client, target, packet_id)
            if n and n % 30 == 0:
                print(f"legitimate progress cycles={n}", flush=True)
    finally:
        text = log_since(pos)
        sock.close()
    sub.wait(timeout=cycles * 2 + 40)
    received = [line for line in sub.stdout.read().splitlines() if line]
    flags = count_kind(text, client, "flag")
    notices = count_kind(text, client, "notice")
    print(
        f"legitimate client={client} cycles={cycles} sent={cycles * 3} "
        f"received={len(received)} flags={flags} notices={notices} "
        f"max_lateness_s={late:.3f}"
    )
    if flags or notices or len(received) != cycles * 3:
        raise SystemExit("legitimate stream failed")


def stall(client="cardiac-9"):
    """Stay connected, pause 5 s, publish, pause 5 s again."""
    sub = subscribe(client, 6, 40)
    time.sleep(0.3)
    sock = connect(client)
    packet_id = 1
    start = time.monotonic()
    packet_id = send_cycle(sock, client, start, packet_id)
    pos = log_size()
    time.sleep(5)
    first = log_since(pos)
    first_notices = count_kind(first, client, "notice", "telemetry-missing")
    restricted = "RESTRICT" in first or "ACL DENY" in first
    packet_id = send_cycle(sock, client, time.monotonic(), packet_id)
    pos = log_size()
    time.sleep(5)
    second = log_since(pos)
    second_notices = count_kind(second, client, "notice", "telemetry-missing")
    restricted = restricted or "RESTRICT" in second or "ACL DENY" in second
    sock.close()
    sub.wait(timeout=20)
    received = [line for line in sub.stdout.read().splitlines() if line]
    print(
        f"stall client={client} first_notices={first_notices} "
        f"second_notices={second_notices} received={len(received)} "
        f"restricted={restricted}"
    )
    if first_notices != 1 or second_notices != 1 or restricted or len(received) != 6:
        raise SystemExit("connected stall failed")


if __name__ == "__main__":
    legitimate()
    stall()
    print("live checks passed")
