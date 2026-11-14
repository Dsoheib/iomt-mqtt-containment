"""Delivery lag per hour of the run. Read-only. Prints; decides nothing.

For each stack: per hour of send time, the number of vitals received and the
median, p99 and max one-way delay (send_mono to the logger's recv_mono), and
the number of client disconnects that hour. Then how long ago the logger last
wrote anything. A growing delay means a backlog; then "absent" in the hour
check can mean "not delivered yet", not lost.

  python3 lag_report.py                 all stacks
  python3 lag_report.py typical         one stack
  python3 lag_report.py typical cardiac-6 140600 140605   did these seqs arrive
"""

import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import clock

ROOT = Path(__file__).resolve().parent
STACKS = ("typical", "light", "degraded")
DEVICES = ("cardiac", "dispenser", "air")


def pick(values, q):
    return values[min(len(values) - 1, int(q * len(values)))] * 1000


def report(stack, mono0):
    logdir = ROOT / "logs" / stack
    hours = defaultdict(list)
    last_recv = None
    with (logdir / "recv.jsonl").open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            got = row.get("recv_mono")
            if got is not None:
                last_recv = float(got) if last_recv is None else max(last_recv, float(got))
            body = row.get("payload")
            if not isinstance(body, dict) or body.get("kind") != "vital":
                continue
            sent = body.get("send_mono")
            if sent is None or got is None:
                continue
            hours[int((float(sent) - mono0) // 3600)].append(float(got) - float(sent))
    discs = defaultdict(int)
    for device in DEVICES:
        for index in range(10):
            path = logdir / f"{device}-{index}.jsonl"
            if not path.exists():
                continue
            with path.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if '"disconnect"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if row.get("event") == "disconnect" and row.get("mono") is not None:
                        discs[int((float(row["mono"]) - mono0) // 3600)] += 1
    print(f"== {stack}")
    for hour in sorted(set(hours) | set(discs)):
        values = sorted(hours.get(hour, []))
        if values:
            print(
                f"  hour {hour:3d}: n {len(values):6d}, median {pick(values, 0.5):8.1f} ms, "
                f"p99 {pick(values, 0.99):9.1f} ms, max {values[-1] * 1000:9.1f} ms, disconnects {discs.get(hour, 0)}"
            )
        else:
            print(f"  hour {hour:3d}: no vitals, disconnects {discs.get(hour, 0)}")
    if last_recv is not None:
        print(f"  logger last wrote {time.monotonic() - last_recv:.1f} s ago")


def probe(stack, cid, seqs):
    wanted = set(seqs)
    found = {}
    with (ROOT / "logs" / stack / "recv.jsonl").open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if cid not in line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            body = row.get("payload")
            if isinstance(body, dict) and body.get("client_id") == cid and body.get("seq") in wanted:
                found.setdefault(body["seq"], row.get("recv_mono"))
    _wall, mono0 = clock.read_origin(ROOT / "run_start")
    for seq in sorted(wanted):
        got = found.get(seq)
        where = f"received at {float(got) - mono0:.1f} s" if got is not None else "not received"
        print(f"  {stack} {cid} seq {seq}: {where}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) >= 3 and args[0] in STACKS:
        lo, hi = int(args[2]), int(args[3]) if len(args) > 3 else int(args[2])
        probe(args[0], args[1], range(lo, hi + 1))
    else:
        _wall, mono0 = clock.read_origin(ROOT / "run_start")
        for stack in [s for s in args if s in STACKS] or list(STACKS):
            report(stack, mono0)
