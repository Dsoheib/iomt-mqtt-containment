#!/usr/bin/env python3
"""Escalation on the scratch broker.

A flood becomes suspect at the third evidence event. Alarms past the
allowance do not. A legitimate cycle does not. This is not H7 and it
does not read the capture.
"""

import subprocess
import threading
import time
from pathlib import Path

import envelope_live_test as live

HOST, PORT = live.HOST, live.PORT
LOG = live.LOG
ALARM = "patient-alerts/cardiac/{}/arrhythmia"
EVIDENCE_WHY = ("cycle", "gap-below", "gap-above", "order", "qos", "unknown-topic")


def evidence_ns(text, client):
    found = []
    for line in text.splitlines():
        if f"ENVELOPE evidence id={client} " not in line:
            continue
        found.append(int(line.rsplit("n=", 1)[1]))
    return found


def escalated(text, client):
    return f"ESCALATE id={client} " in text


def flood(client="cardiac-20"):
    """Same topic, fast. The third evidence event is the restriction."""
    index = client.split("-", 1)[1]
    topic = live.TOPICS[0].format(index)
    sub = live.subscribe(client, 8, 20)
    time.sleep(0.3)
    sock = live.connect(client)
    pos = live.log_size()
    try:
        for packet_id in range(1, 9):
            live.publish(sock, topic, f"flood-{packet_id}", 2, packet_id)
    finally:
        text = live.log_since(pos)
        sock.close()
    sub.wait(timeout=20)
    received = [line for line in sub.stdout.read().splitlines() if line]
    ns = evidence_ns(text, client)
    print(f"flood client={client} evidence={ns} received={len(received)}")
    if ns != [1, 2, 3] or not escalated(text, client) or len(received) != 8:
        raise SystemExit("flood did not restrict at the third evidence event")
    # The clear is what a repeat uses. The next event starts again at 1.
    pos = live.log_size()
    subprocess.run(
        [
            "mosquitto_pub", "-h", HOST, "-p", str(PORT), "-V", "mqttv5",
            "-u", "clinical-typical", "-P", "pw-clinical-typical",
            "-t", "admin/clear", "-m", client,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    sock = live.connect(client)
    try:
        # The reconnect publish is catch-up. The one after it is evidence.
        live.publish(sock, topic, "after-clear-1", 2, 1)
        live.publish(sock, topic, "after-clear-2", 2, 2)
    finally:
        cleared = live.log_since(pos)
        sock.close()
    again = evidence_ns(cleared, client)
    print(f"flood after clear evidence={again}")
    if f"CLEAR id={client} " not in cleared or again != [1] or escalated(cleared, client):
        raise SystemExit("clear did not reset the evidence counter")


def allowance(client="cardiac-21"):
    """More alarms than the two-episode bucket. Never suspect."""
    index = client.split("-", 1)[1]
    topic = ALARM.format(index)
    sock = live.connect(client)
    pos = live.log_size()
    try:
        for packet_id in range(1, 41):
            live.publish(sock, topic, f"alarm-{packet_id}", 2, packet_id)
    finally:
        text = live.log_since(pos)
        sock.close()
    flags = live.count_kind(text, client, "flag", "alarm")
    ns = evidence_ns(text, client)
    print(f"allowance client={client} alarm_flags={flags} evidence={ns}")
    if flags < 1 or ns or escalated(text, client):
        raise SystemExit("allowance abuser became suspect or was not flagged")


def denied(client="cardiac-23"):
    """Three denied publishes. The third is the restriction."""
    pos = live.log_size()
    for _n in range(3):
        sock = live.connect(client)
        try:
            live.publish(sock, "admin/restrict", "nope", 0, 1)
            time.sleep(0.05)
        finally:
            try:
                sock.close()
            except OSError:
                pass
    text = live.log_since(pos)
    ns = evidence_ns(text, client)
    print(f"denied client={client} evidence={ns}")
    if ns != [1, 2, 3] or not escalated(text, client):
        raise SystemExit("denied publishes did not restrict at the third")


def one_stream(client, interval, qos, topics, cycles):
    index = client.split("-", 1)[1]
    sock = live.connect(client)
    start = time.monotonic()
    packet_id = 1
    try:
        for n in range(cycles):
            stamp = start + n * interval
            for step, pattern in enumerate(topics):
                live.wait_until(stamp + step * 0.01)
                live.publish(sock, pattern.format(index), f"{client}-{n}-{step}", qos, packet_id)
                packet_id += 1
    finally:
        sock.close()


def legitimate():
    streams = (
        ("cardiac-22", 2.0, 2, live.TOPICS, 15),
        ("dispenser-22", 31.8, 1, (
            "patient-medication/{}/dispensed",
            "patient-medication/{}/adherence",
            "device-status/dispenser/{}/health",
        ), 2),
        ("air-22", 33.6, 0, (
            "patient-environment/air-quality/{}/pm25",
            "patient-environment/air-quality/{}/humidity",
            "device-status/air-quality/{}/health",
        ), 2),
    )
    pos = live.log_size()
    errors = []

    def run(spec):
        try:
            one_stream(*spec)
        except Exception as exc:
            errors.append(f"{spec[0]}: {exc}")

    threads = [threading.Thread(target=run, args=(spec,)) for spec in streams]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    text = live.log_since(pos)
    if errors:
        raise SystemExit("legitimate stream error: " + "; ".join(errors))
    for client, _interval, _qos, _topics, _cycles in streams:
        ns = evidence_ns(text, client)
        flags = live.count_kind(text, client, "flag")
        print(f"legitimate client={client} flags={flags} evidence={ns}")
        if flags or ns or escalated(text, client):
            raise SystemExit(f"legitimate stream restricted {client}")


if __name__ == "__main__":
    flood()
    allowance()
    denied()
    legitimate()
    print("escalation checks passed")
