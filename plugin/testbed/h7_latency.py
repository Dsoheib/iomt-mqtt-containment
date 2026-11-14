#!/usr/bin/env python3
"""H7. All 90 device clients stay connected and publish on the declared schedule.

The plugin records the time it adds on each floor publish. This process
only generates that load. The broker has to be stopped afterwards so the
plugin can write the samples.
"""

import socket
import threading
import time

HOST, PORT = "127.0.0.1", 19783
SECONDS = 60
KINDS = (
    ("cardiac", 2.0, 2, (
        "patient-vitals/cardiac/{}/ecg",
        "patient-vitals/cardiac/{}/heart-rate",
        "device-status/monitor/{}/health",
    )),
    ("dispenser", 31.8, 1, (
        "patient-medication/{}/dispensed",
        "patient-medication/{}/adherence",
        "device-status/dispenser/{}/health",
    )),
    ("air", 33.6, 0, (
        "patient-environment/air-quality/{}/pm25",
        "patient-environment/air-quality/{}/humidity",
        "device-status/air-quality/{}/health",
    )),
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
    sock.settimeout(5)
    sock.sendall(bytes([0x10]) + enc_len(len(body)) + body)
    header, data = read_pkt(sock)
    reason = data[1] if header == 0x20 and len(data) > 1 else None
    if reason not in (0, None):
        sock.close()
        raise RuntimeError(f"CONNECT {username} reason={reason}")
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
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        kind, _data = read_pkt(sock)
        if kind & 0xF0 == want:
            break
    else:
        raise RuntimeError(f"no ack {topic}")
    if qos == 2:
        sock.sendall(bytes([0x62, 0x02]) + packet_id.to_bytes(2, "big"))
        while time.monotonic() < deadline:
            kind, _data = read_pkt(sock)
            if kind & 0xF0 == 0x70:
                return
        raise RuntimeError(f"no pubcomp {topic}")


def device(kind, interval, qos, topics, index, start, errors):
    name = f"{kind}-{index}"
    try:
        sock = connect(name)
    except Exception as exc:
        errors.append(f"{name} connect {exc}")
        start.wait()
        return
    start.wait()
    packet_id = 1
    origin = time.monotonic() + (index % 10) * interval / 10
    sent = 0
    try:
        while time.monotonic() - origin < SECONDS:
            base = origin + sent // 3 * interval
            step = sent % 3
            delay = base + step * 0.01 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            if time.monotonic() - origin >= SECONDS:
                break
            publish(sock, topics[step].format(index), f"{name}-{sent}", qos, packet_id)
            packet_id = (packet_id + 1) & 0xFFFF or 1
            sent += 1
    except Exception as exc:
        errors.append(f"{name} {exc}")
    finally:
        sock.close()
        print(f"{name} sent={sent}", flush=True)


def main():
    errors = []
    start = threading.Barrier(91)
    threads = []
    for kind, interval, qos, topics in KINDS:
        for index in range(30):
            thread = threading.Thread(
                target=device,
                args=(kind, interval, qos, topics, index, start, errors),
                daemon=True,
            )
            threads.append(thread)
            thread.start()
    start.wait()
    for thread in threads:
        thread.join()
    if errors:
        print("H7 errors")
        for item in errors:
            print(item)
        raise SystemExit(1)
    print(f"H7 load finished, clients=90, seconds={SECONDS}")


if __name__ == "__main__":
    main()
