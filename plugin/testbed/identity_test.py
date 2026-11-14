#!/usr/bin/env python3
"""Credential binding, a delayed floor will, and one restricted command."""

import socket
import subprocess
import time

HOST, PORT = "127.0.0.1", 19783
PUB = ["mosquitto_pub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5"]
SUB = ["mosquitto_sub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5"]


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


def user_prop(key, value):
    kb, vb = key.encode(), value.encode()
    return bytes([38]) + len(kb).to_bytes(2, "big") + kb + len(vb).to_bytes(2, "big") + vb


def connect_auth(client_id, username, password, will_topic=None, will_payload=None, will_delay=0):
    props = bytes([0x11]) + (3600).to_bytes(4, "big")
    flags = 0x02 | 0x80 | 0x40
    tail = bytearray()
    cid = client_id.encode()
    tail += len(cid).to_bytes(2, "big") + cid
    if will_topic is not None:
        flags |= 0x04 | 0x08
        wp = user_prop("trust", "broker")
        if will_delay:
            wp = bytes([0x18]) + int(will_delay).to_bytes(4, "big") + wp
        topic = will_topic.encode()
        payload = will_payload.encode()
        tail += enc_len(len(wp)) + wp
        tail += len(topic).to_bytes(2, "big") + topic
        tail += len(payload).to_bytes(2, "big") + payload
    user = username.encode()
    pw = password.encode()
    tail += len(user).to_bytes(2, "big") + user
    tail += len(pw).to_bytes(2, "big") + pw
    body = b"\x00\x04MQTT\x05" + bytes([flags]) + b"\x00\x1e" + enc_len(len(props)) + props + tail
    sock = socket.create_connection((HOST, PORT), timeout=3)
    sock.settimeout(2)
    sock.sendall(bytes([0x10]) + enc_len(len(body)) + body)
    try:
        header, data = read_pkt(sock)
    except (ConnectionError, socket.timeout):
        sock.close()
        print(f"CONNECT id={client_id} user={username} no connack")
        return None
    reason = data[1] if len(data) > 1 else None
    print(f"CONNECT id={client_id} user={username} connack reason={reason}")
    if reason not in (0, None):
        sock.close()
        return None
    return sock


def publish(sock, topic, payload, retain=False):
    t = topic.encode()
    p = payload.encode()
    body = len(t).to_bytes(2, "big") + t + bytes([0]) + p
    header = 0x31 if retain else 0x30
    sock.sendall(bytes([header]) + enc_len(len(body)) + body)


def main():
    anon = subprocess.run(PUB + ["-i", "anon", "-t", "patient-vitals/cardiac/0/ecg", "-m", "x"], capture_output=True, text=True)
    print(f"anonymous exit={anon.returncode}")
    bad = subprocess.run(
        PUB + ["-i", "cardiac-0", "-u", "cardiac-0", "-P", "wrong", "-t", "patient-vitals/cardiac/0/ecg", "-m", "x"],
        capture_output=True, text=True,
    )
    print(f"wrong password exit={bad.returncode}")
    ok = subprocess.run(
        PUB + ["-i", "spoofed", "-u", "cardiac-0", "-P", "pw-cardiac-0",
               "-t", "patient-vitals/cardiac/0/ecg", "-q", "1", "-m", "VITAL",
               "-D", "publish", "user-property", "trust", "forged"],
        capture_output=True, text=True,
    )
    print(f"spoofed client id with cardiac-0 password exit={ok.returncode}")

    sub = subprocess.Popen(
        SUB + ["-i", "anything", "-u", "logger-typical", "-P", "pw-logger-typical",
               "-t", "patient-vitals/cardiac/0/ecg", "-t", "patient-vitals/cardiac/0/will",
               "-t", "cardiac/0/will", "-t", "device-commands/0/control",
               "-q", "1", "-W", "12", "-F", "topic=%t payload=%p props=%P"],
        stdout=subprocess.PIPE, text=True,
    )
    time.sleep(0.3)
    held = connect_auth(
        "not-the-device", "cardiac-0", "pw-cardiac-0",
        "patient-vitals/cardiac/0/will", "forged-delay", will_delay=1,
    )
    if held:
        publish(held, "patient-vitals/cardiac/0/ecg", "VITAL-LIVE", retain=True)
        time.sleep(0.1)
        held.close()
    time.sleep(3.0)
    cmd = connect_auth("ignored", "cardiac-0", "pw-cardiac-0")
    if cmd:
        publish(cmd, "device-commands/0/control", "DOSE", retain=True)
        time.sleep(0.2)
        cmd.close()
    subprocess.run(
        PUB + ["-u", "clinical-typical", "-P", "pw-clinical-typical",
               "-t", "admin/restrict", "-m", "cardiac-0"],
        check=False,
    )
    time.sleep(0.3)
    after = subprocess.run(
        SUB + ["-u", "logger-typical", "-P", "pw-logger-typical", "-i", "late",
               "-t", "patient-vitals/cardiac/0/ecg", "-t", "device-commands/0/control",
               "-t", "cardiac/0/will", "-q", "1", "-W", "1",
               "-F", "retain=%r topic=%t payload=%p props=%P"],
        capture_output=True, text=True,
    )
    sub.terminate()
    live = sub.stdout.read() if sub.stdout else ""
    print("-- subscriber during the drop --")
    print(live.strip() or "(none)")
    print("-- later subscriber --")
    print(after.stdout.strip() or "(none)")


if __name__ == "__main__":
    main()
