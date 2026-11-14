#!/usr/bin/env python3
"""End-to-end A/B latency. Plan sections 11.21, 11.22, 11.32.

Four 30-minute blocks per profile: without, with, with, without.
Drop the first 2 minutes of each block. Difference is with minus without.
Bootstrap over 1-minute blocks.

Times use time.monotonic() on both sides (send_mono in the payload;
receive stamped in a paho on_message callback). Netem on loopback delays
both directions; the summary records that.

  sudo .venv/bin/python ab_latency.py --profile typical
  AB_BLOCK_SEC=90 AB_DROP_SEC=10 AB_SKIP_NETEM=1 .venv/bin/python ab_latency.py --profile typical --skip-netem
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import socket
import statistics
import threading
import time
from pathlib import Path

import broker_ctl
import netem_ctl

try:
    from paho.mqtt.client import CallbackAPIVersion, Client
except ImportError as exc:
    raise SystemExit(
        "paho-mqtt missing. In eval/: python3 -m venv .venv && "
        ".venv/bin/pip install 'paho-mqtt>=2.1.0' && use .venv/bin/python"
    ) from exc

EVAL = Path(__file__).resolve().parent
OUT = EVAL / "ab-out"
HOST, PORT = broker_ctl.HOST, broker_ctl.PORT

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

BLOCK_ORDER = ("without", "with", "with", "without")
NETEM_NOTE = (
    "profiles applied on loopback in both directions; "
    "the with/without difference is the quantity reported"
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


def start_logger(delays, errors):
    """In-process paho subscriber. Stamps time.monotonic() in on_message."""
    client = Client(
        CallbackAPIVersion.VERSION2,
        client_id="logger-ab",
    )
    client.username_pw_set("logger-ab", "pw-logger-ab")
    ready = threading.Event()

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code != 0:
            errors.append(f"logger CONNACK {reason_code}")
            return
        client.subscribe("#", qos=1)
        ready.set()

    def on_message(client, userdata, msg):
        recv_mono = time.monotonic()
        try:
            payload = msg.payload.decode("utf-8", "replace")
        except Exception:
            return
        if not payload.startswith("send_mono="):
            return
        try:
            send_mono = float(payload.split("=", 1)[1].split(" ", 1)[0])
        except ValueError:
            return
        delays.append((recv_mono, send_mono, recv_mono - send_mono))

    client.on_connect = on_connect
    client.on_message = on_message
    try:
        client.connect(HOST, PORT, keepalive=600)
    except Exception as exc:
        errors.append(f"logger connect {exc}")
        return None
    client.loop_start()
    if not ready.wait(timeout=5):
        errors.append("logger subscribe timeout")
    return client


def device_worker(kind, interval, qos, topics, index, start, stop_at, errors):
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
        while time.monotonic() < stop_at:
            base = origin + (sent // 3) * interval
            step = sent % 3
            when = base + step * 0.01
            delay = when - time.monotonic()
            if delay > 0:
                time.sleep(min(delay, 0.5))
                continue
            # A missed cycle is skipped whole. Catching it up publishes
            # faster than the envelope and is kicked (gap-below, cycle).
            if -delay >= interval:
                now = time.monotonic()
                sent = (int((now - origin) / interval) + 1) * 3
                continue
            payload = f"send_mono={time.monotonic():.9f}"
            publish(sock, topics[step].format(index), payload, qos, packet_id)
            packet_id = (packet_id + 1) & 0xFFFF or 1
            sent += 1
    except Exception as exc:
        errors.append(f"{name} {exc}")
    finally:
        try:
            sock.close()
        except OSError:
            pass


def run_block(profile, block_index, mode, block_sec, drop_sec):
    with_plugin = mode == "with"
    print(f"=== {profile} block {block_index} {mode} plugin={with_plugin} {block_sec}s ===", flush=True)
    broker_ctl.start(with_plugin=with_plugin)
    time.sleep(0.5)
    delays = []
    errors = []
    logger = start_logger(delays, errors)
    time.sleep(0.3)
    start = threading.Barrier(91)
    block_mono_start = time.monotonic()
    stop_at = block_mono_start + block_sec
    threads = []
    for kind, interval, qos, topics in KINDS:
        for index in range(30):
            t = threading.Thread(
                target=device_worker,
                args=(kind, interval, qos, topics, index, start, stop_at, errors),
                daemon=True,
            )
            threads.append(t)
            t.start()
    start.wait()
    for t in threads:
        t.join()
    if logger is not None:
        logger.loop_stop()
        logger.disconnect()
    broker_ctl.stop()
    cut = block_mono_start + drop_sec
    kept = [d for d in delays if d[0] >= cut]
    out = OUT / profile / f"block{block_index}_{mode}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as handle:
        for recv_mono, send_mono, delay in kept:
            handle.write(json.dumps({
                "recv_mono": recv_mono,
                "send_mono": send_mono,
                "delay_s": delay,
            }) + "\n")
    print(f"wrote {out} n={len(kept)} errors={len(errors)}", flush=True)
    for item in errors[:5]:
        print(" ", item, flush=True)
    return kept


def percentile(xs, p):
    if not xs:
        return None
    ordered = sorted(xs)
    if len(ordered) == 1:
        return ordered[0]
    rank = p * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] * (hi - rank) + ordered[hi] * (rank - lo)


def minute_blocks(samples):
    buckets = {}
    for recv_mono, _send, delay in samples:
        key = int(recv_mono // 60)
        buckets.setdefault(key, []).append(delay)
    return [statistics.median(v) for v in buckets.values() if v]


def bootstrap_diff(with_mins, without_mins, rounds=2000):
    if not with_mins or not without_mins:
        return None, None
    diffs = []
    rng = random.Random(20261031)
    for _ in range(rounds):
        w = statistics.mean(rng.choices(with_mins, k=len(with_mins)))
        o = statistics.mean(rng.choices(without_mins, k=len(without_mins)))
        diffs.append(w - o)
    diffs.sort()
    lo = diffs[int(0.025 * len(diffs))]
    hi = diffs[int(0.975 * len(diffs))]
    return lo, hi


def summarise(profile):
    with_samples = []
    without_samples = []
    for path in sorted((OUT / profile).glob("block*.jsonl")):
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            rows.append((row["recv_mono"], row["send_mono"], row["delay_s"]))
        if path.stem.endswith("_with"):
            with_samples.extend(rows)
        elif path.stem.endswith("_without"):
            without_samples.extend(rows)
    with_d = [r[2] for r in with_samples]
    without_d = [r[2] for r in without_samples]
    summary = {
        "profile": profile,
        "netem": NETEM_NOTE,
        "clock": "monotonic send_mono + paho on_message",
        "n_with": len(with_d),
        "n_without": len(without_d),
        "median_with_s": statistics.median(with_d) if with_d else None,
        "median_without_s": statistics.median(without_d) if without_d else None,
        "p99_with_s": percentile(with_d, 0.99),
        "p99_without_s": percentile(without_d, 0.99),
    }
    if with_d and without_d:
        summary["delta_median_s"] = summary["median_with_s"] - summary["median_without_s"]
        summary["delta_p99_s"] = summary["p99_with_s"] - summary["p99_without_s"]
        blo, bhi = bootstrap_diff(minute_blocks(with_samples), minute_blocks(without_samples))
        summary["delta_median_bootstrap_95"] = [blo, bhi]
    path = OUT / profile / "summary.json"
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=sorted(netem_ctl.PROFILES), required=True)
    parser.add_argument("--skip-netem", action="store_true")
    parser.add_argument("--score-only", action="store_true")
    args = parser.parse_args()
    block_sec = float(os.environ.get("AB_BLOCK_SEC", "1800"))
    drop_sec = float(os.environ.get("AB_DROP_SEC", "120"))
    if args.score_only:
        summarise(args.profile)
        return
    skip = args.skip_netem or os.environ.get("AB_SKIP_NETEM") == "1"
    if not skip:
        netem_ctl.apply(args.profile)
    else:
        print("netem: skipped")
    try:
        for index, mode in enumerate(BLOCK_ORDER, start=1):
            run_block(args.profile, index, mode, block_sec, drop_sec)
            time.sleep(2)
        summarise(args.profile)
    finally:
        broker_ctl.stop()
        if not skip:
            netem_ctl.clear()


if __name__ == "__main__":
    main()
