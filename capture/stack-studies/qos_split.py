"""One-way delay by publish QoS. Read-only. Exploratory. Prints; decides nothing.

This is not a pre-registered gate. The Nagle verdict stays UNDECIDED.

Hypothesis: Mosquitto forwards an incoming QoS 2 publish to subscribers only
when the client's PUBREL arrives. PUBLISH and PUBREL both leave through the
client's netem qdisc, so QoS 2 should cost about two netem delays and QoS 0/1
about one. Cardiac is QoS 2, dispenser QoS 1, air QoS 0 (devices.env).

Delay is the payload's send_mono to the logger's recv_mono, vitals only,
the same percentile as quiet_tcp.delays. Blackout windows are not removed,
so use logs from hours with blackouts off.

  python3 qos_split.py logs-quiet-tcp-20261016 logs-netem-off-20261017 logs-nodelay-20261017

--topic also splits by topic. Topics are published 40 ms apart in the order of
devices.env (first, second, health), so the first topic of a cycle is the one
that never waits behind an unacknowledged earlier publish.

  python3 qos_split.py --topic logs-quiet-tcp-20261016
"""

import json
import sys
from collections import defaultdict
from pathlib import Path


def pick(values, q):
    return values[min(len(values) - 1, int(q * len(values)))] * 1000


def split(path, by_topic=False):
    groups = defaultdict(list)
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            body = row.get("payload")
            if not isinstance(body, dict) or body.get("kind") != "vital":
                continue
            sent, got = body.get("send_mono"), row.get("recv_mono")
            if sent is None or got is None:
                continue
            device = str(body.get("client_id", "?")).rsplit("-", 1)[0]
            leaf = str(row.get("topic", "?")).rsplit("/", 1)[-1] if by_topic else ""
            groups[(device, row.get("qos"), leaf)].append(float(got) - float(sent))
    return groups


def main(dirs, by_topic=False):
    for name in dirs:
        root = Path(name)
        for recv in sorted(root.glob("*/recv.jsonl")):
            groups = split(recv, by_topic)
            if not groups:
                continue
            print(f"{root.name}/{recv.parent.name}")
            for (device, qos, leaf), values in sorted(groups.items(), key=lambda kv: str(kv[0])):
                if len(values) < 20:
                    suffix = f" {leaf}" if leaf else ""
                    print(f"  {device:10s} qos {qos}{suffix}: n {len(values)}, too few")
                    continue
                values.sort()
                suffix = f" {leaf}" if leaf else ""
                print(f"  {device:10s} qos {qos}{suffix}: n {len(values)}, median {pick(values, 0.5):.1f} ms, p99 {pick(values, 0.99):.1f} ms")


if __name__ == "__main__":
    args = sys.argv[1:]
    by_topic = "--topic" in args
    args = [a for a in args if a != "--topic"]
    if not args:
        raise SystemExit("usage: python3 qos_split.py [--topic] LOGDIR [LOGDIR ...]")
    main(args, by_topic)
