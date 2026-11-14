#!/usr/bin/env python3
"""QoS 2 command: hold PUBREL, restrict the source, then release.

Mosquitto queues the message to subscribers only when PUBREL arrives.
The prediction is that the read check then refuses it.
"""

import socket
import subprocess
import time

HOST, PORT = "127.0.0.1", 19783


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


def connect(username, password):
    props = bytes([0x11]) + (3600).to_bytes(4, "big")
    flags = 0x02 | 0x80 | 0x40
    cid = b"held"
    user, pw = username.encode(), password.encode()
    tail = len(cid).to_bytes(2, "big") + cid
    tail += len(user).to_bytes(2, "big") + user
    tail += len(pw).to_bytes(2, "big") + pw
    body = b"\x00\x04MQTT\x05" + bytes([flags]) + b"\x00\x1e" + enc_len(len(props)) + props + tail
    sock = socket.create_connection((HOST, PORT), timeout=3)
    sock.settimeout(3)
    sock.sendall(bytes([0x10]) + enc_len(len(body)) + body)
    header, data = read_pkt(sock)
    reason = data[1] if len(data) > 1 else None
    print(f"CONNACK {username} reason={reason}")
    if reason not in (0, None):
        raise SystemExit(1)
    return sock


def publish_qos2(sock, topic, payload, mid):
    t, p = topic.encode(), payload.encode()
    body = len(t).to_bytes(2, "big") + t + mid.to_bytes(2, "big") + bytes([0]) + p
    sock.sendall(bytes([0x34]) + enc_len(len(body)) + body)


def pubrel(sock, mid):
    body = mid.to_bytes(2, "big") + bytes([0x00, 0x00])
    sock.sendall(bytes([0x62]) + enc_len(len(body)) + body)


def wait_type(sock, want):
    for _ in range(6):
        header, data = read_pkt(sock)
        kind = header >> 4
        print(f"  pkt type={kind} header={header:#x} len={len(data)}")
        if kind == want:
            return data
    raise SystemExit(f"no packet type {want}")


def restrict(who):
    subprocess.run(
        ["mosquitto_pub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5",
         "-u", "clinical-typical", "-P", "pw-clinical-typical",
         "-t", "admin/restrict", "-m", who],
        check=False,
    )


def main():
    sub = subprocess.Popen(
        ["mosquitto_sub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5",
         "-u", "dispenser-0", "-P", "pw-dispenser-0",
         "-t", "device-commands/0/control", "-q", "2", "-W", "8",
         "-F", "payload=%p"],
        stdout=subprocess.PIPE, text=True,
    )
    time.sleep(0.4)
    pub = connect("cardiac-0", "pw-cardiac-0")
    topic = "device-commands/0/control"

    publish_qos2(pub, topic, "DOSE-LIVE", 1)
    print("control: wait PUBREC")
    wait_type(pub, 5)
    pubrel(pub, 1)
    print("control: wait PUBCOMP")
    wait_type(pub, 7)
    time.sleep(0.3)

    publish_qos2(pub, topic, "DOSE-HELD", 2)
    print("held: wait PUBREC, then restrict, then PUBREL")
    wait_type(pub, 5)
    restrict("cardiac-0")
    time.sleep(0.2)
    pubrel(pub, 2)
    print("held: wait PUBCOMP")
    wait_type(pub, 7)
    time.sleep(0.6)
    pub.close()
    sub.wait(timeout=8)
    got = sub.stdout.read() if sub.stdout else ""
    print("-- subscriber --")
    print(got.strip() or "(none)")


if __name__ == "__main__":
    main()
