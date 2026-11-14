"""Quiet-hour TCP reordering measurement. Read-only. The rule is fixed here.

A window is valid only if it lasts at least 60 minutes and no client netem
log in that window contains loss 100%.

Counters, summed per stack:
  reorder: on the broker, the increase in TCPOFOQueue, TCPOFODrop,
           TCPRenoReorder, TCPTSReorder, TCPSACKReorder
  retrans: on the three client containers, the increase in RetransSegs,
           TCPTimeouts, and TCPLossProbes

Light and typical decide. Degraded is printed only: its profile includes 2% loss.

  KEEP    reorder increased by 0 on both light and typical.
          The declared jitter stays. Do not look for an in-order option.
          The printed one-way delay is a record for the later netem-off
          comparison. It does not change this verdict. Excess delay is not
          TCP reordering.
          Non-zero retransmits are printed and do not change this verdict.
  DECLARE reorder increased on light or on typical.
          The declared jitter stays. Do not edit 30ms/10ms, 10ms/5ms, or 80ms/20ms.
          Record the counts. Packet reordering is part of the profile.
          Read the reordering section of `man tc-netem` on this PC before
          deciding whether packets can be kept in order. `tc ... netem help`
          only lists parameters and is not that decision.

Exit 0 KEEP, exit 1 DECLARE, exit 2 the window is not valid yet.

  python3 quiet_tcp.py start
  python3 quiet_tcp.py check
"""

import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAP = ROOT / "logs" / "quiet-tcp.json"
STACKS = ("light", "typical", "degraded")
DECIDE = ("light", "typical")
DEVICES = ("cardiac", "dispenser", "air")
MIN_SECONDS = 60 * 60
REORDER_KEYS = (
    "TCPOFOQueue",
    "TCPOFODrop",
    "TCPRenoReorder",
    "TCPTSReorder",
    "TCPSACKReorder",
)
RETRANS_KEYS = ("RetransSegs", "TCPTimeouts", "TCPLossProbes")
REQUIRED = ("TCPOFOQueue", "RetransSegs")


def sh(args):
    result = subprocess.run(args, check=True, capture_output=True, text=True)
    return result.stdout


def tables(text):
    lines = [line.split() for line in text.splitlines() if line.strip()]
    out = {}
    i = 0
    while i + 1 < len(lines):
        head, vals = lines[i], lines[i + 1]
        if head and vals and head[0] == vals[0] and len(head) == len(vals):
            out.update({key: int(val) for key, val in zip(head[1:], vals[1:])})
            i += 2
        else:
            i += 1
    return out


def counters(container):
    snmp = sh(["docker", "exec", container, "cat", "/proc/net/snmp"])
    netstat = sh(["docker", "exec", container, "cat", "/proc/net/netstat"])
    merged = {}
    merged.update(tables(snmp))
    merged.update(tables(netstat))
    return {key: merged[key] for key in REORDER_KEYS + RETRANS_KEYS if key in merged}


def mqtt_established(container):
    text = sh(["docker", "exec", container, "cat", "/proc/net/tcp"])
    count = 0
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4:
            continue
        local_port = fields[1].rsplit(":", 1)[-1]
        remote_port = fields[2].rsplit(":", 1)[-1]
        if fields[3] == "01" and (local_port == "075B" or remote_port == "075B"):
            count += 1
    return count


def sample():
    found = {}
    links = {}
    for stack in STACKS:
        broker = f"cap-{stack}-broker"
        found[broker] = counters(broker)
        links[broker] = mqtt_established(broker)
        for device in DEVICES:
            name = f"cap-{stack}-{device}"
            found[name] = counters(name)
            links[name] = mqtt_established(name)
    return found, links


def start():
    found, links = sample()
    for stack in DECIDE:
        clients = mqtt_established(f"cap-{stack}-cardiac")
        if clients < 10:
            raise SystemExit(f"cap-{stack}-cardiac has {clients} MQTT connections, need 10")
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(
        json.dumps(
            {"mono": time.monotonic(), "wall": time.time(), "counters": found, "links": links},
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"snapshot {SNAP}")
    print("check after 60 minutes: python3 quiet_tcp.py check")


def blackout(mono0):
    hits = []
    for stack in STACKS:
        for device in DEVICES:
            path = ROOT / "logs" / stack / f"netem-{device}.log"
            if not path.exists():
                hits.append(f"missing {path}")
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.startswith("{"):
                    continue
                row = json.loads(line)
                args = row.get("args") or []
                if args[:2] != ["loss", "100%"]:
                    continue
                if row.get("mono") is None or float(row["mono"]) >= mono0:
                    hits.append(f"{stack} {device} loss 100% at mono {row.get('mono')}")
    return hits


def delta(after, before, key):
    if key not in after or key not in before:
        return None
    return after[key] - before[key]


def stack_totals(now, before, stack):
    reorder = 0
    retrans = 0
    missing = []
    broker = f"cap-{stack}-broker"
    for key in REORDER_KEYS:
        change = delta(now[broker], before[broker], key)
        if change is None:
            if key in REQUIRED:
                missing.append(f"{broker} {key}")
        else:
            reorder += change
    for device in DEVICES:
        name = f"cap-{stack}-{device}"
        for key in RETRANS_KEYS:
            change = delta(now[name], before[name], key)
            if change is None:
                if key in REQUIRED:
                    missing.append(f"{name} {key}")
            else:
                retrans += change
    return reorder, retrans, missing


def delays(stack, mono0):
    """Print-only. One-way delay of device publishes in the window, from the
    payload's send_mono to the logger's recv_mono (one kernel, one clock)."""
    path = ROOT / "logs" / stack / "recv.jsonl"
    values = []
    if not path.exists():
        return None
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
            if sent is None or got is None or float(sent) < mono0:
                continue
            values.append(float(got) - float(sent))
    if len(values) < 20:
        return None
    values.sort()
    pick = lambda q: values[min(len(values) - 1, int(q * len(values)))] * 1000
    return len(values), pick(0.5), pick(0.99)


def check():
    if not SNAP.exists():
        raise SystemExit("no snapshot. run: python3 quiet_tcp.py start")
    saved = json.loads(SNAP.read_text(encoding="utf-8"))
    elapsed = time.monotonic() - float(saved["mono"])
    print(f"elapsed {elapsed / 60:.1f} min")
    if elapsed < MIN_SECONDS:
        print("too soon. the rule needs 60 minutes.")
        return 2
    hits = blackout(float(saved["mono"]))
    if hits:
        print("window invalid. a full-loss blackout occurred, or a netem log is missing:")
        for hit in hits:
            print(f"  {hit}")
        return 2
    now, _links = sample()
    before = saved["counters"]
    declare = []
    print()
    for stack in STACKS:
        reorder, retrans, missing = stack_totals(now, before, stack)
        print(f"{stack}: reorder {reorder}, retransmits {retrans}")
        d = delays(stack, float(saved["mono"]))
        if d:
            print(f"  one-way delay, vitals: n {d[0]}, median {d[1]:.1f} ms, p99 {d[2]:.1f} ms (printed only)")
        if missing:
            print("  missing counters: " + ", ".join(missing))
            print("window invalid. this kernel did not provide a required counter.")
            return 2
        if stack in DECIDE and reorder > 0:
            declare.append(stack)
    print()
    if declare:
        print("DECLARE. reorder counters increased on " + " and ".join(declare) + ".")
        print("The declared jitter stays. Do not edit the netem numbers.")
        print("Packet reordering is part of the profile.")
        print("Read the reordering section of man tc-netem on this PC.")
        return 1
    print("KEEP. reorder counters did not increase on light or typical.")
    print("The declared jitter stays. Do not switch to an in-order option.")
    print("The one-way delay lines above are the record for the netem-off comparison.")
    print("They do not change this verdict. Excess delay is not TCP reordering.")
    return 0


if __name__ == "__main__":
    import sys

    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "start":
        start()
    elif command == "check":
        raise SystemExit(check())
    else:
        raise SystemExit("usage: python3 quiet_tcp.py start|check")
