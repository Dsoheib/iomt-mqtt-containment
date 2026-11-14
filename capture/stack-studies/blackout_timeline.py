"""Per-client timeline around the first short stall and the first long blackout. Read-only.

Times are seconds from run_start on the monotonic clock. Prints; decides nothing.

  last_rx    the logger's last receipt of this client's messages before the
             blackout. The broker heard the client at least then; paho pings
             are not logged, so the real silence can be shorter.
  silence    blackout start minus last_rx
  disc       client disconnect events in the window, with paho's reason
  conn       client connect events in the window
  will       the logger's receipt of this client's will in the window

  python3 blackout_timeline.py            all clients, both windows
  python3 blackout_timeline.py degraded   one stack
  python3 blackout_timeline.py typical --short 21720   a later short stall
  python3 blackout_timeline.py typical --long 44100    a later long blackout
"""

import json
import sys
from pathlib import Path

import clock

ROOT = Path(__file__).resolve().parent
STACKS = ("typical", "light", "degraded")
DEVICES = ("cardiac", "dispenser", "air")
WINDOWS = (("short", 120, 100, 300), ("long", 900, 860, 1100))


def rows(path):
    out = []
    if not path.exists():
        return out
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def main(stacks, windows=WINDOWS):
    _wall, mono0 = clock.read_origin(ROOT / "run_start")
    if mono0 is None:
        raise SystemExit("run_start has no monotonic origin")
    for stack in stacks:
        logdir = ROOT / "logs" / stack
        recv = {}
        wills = {}
        for row in rows(logdir / "recv.jsonl"):
            body = row.get("payload")
            if not isinstance(body, dict) or row.get("recv_mono") is None:
                continue
            cid = body.get("client_id")
            t = float(row["recv_mono"]) - mono0
            if body.get("kind") == "will":
                wills.setdefault(cid, []).append(t)
            else:
                recv.setdefault(cid, []).append(t)
        for name, at, lo, hi in windows:
            print(f"== {stack} {name} blackout at {at} s")
            for device in DEVICES:
                for index in range(10):
                    cid = f"{device}-{index}"
                    events = rows(logdir / f"{cid}.jsonl")
                    before = [t for t in recv.get(cid, []) if t < at]
                    last = max(before) if before else None
                    disc = [
                        f"{float(e['mono']) - mono0:.1f} {e.get('reason')}"
                        for e in events
                        if e.get("event") == "disconnect" and e.get("mono") is not None
                        and lo <= float(e["mono"]) - mono0 <= hi
                    ]
                    conn = [
                        f"{float(e['mono']) - mono0:.1f}"
                        for e in events
                        if e.get("event") == "connect" and e.get("mono") is not None
                        and lo <= float(e["mono"]) - mono0 <= hi
                    ]
                    will = [f"{t:.1f}" for t in wills.get(cid, []) if lo <= t <= hi]
                    if not disc and not will:
                        continue
                    last_s = f"{last:.1f}" if last is not None else "-"
                    silence = f"{at - last:.1f}" if last is not None else "-"
                    print(
                        f"  {cid:12s} last_rx {last_s:>7s} silence {silence:>5s}"
                        f"  disc [{'; '.join(disc)}]  conn [{', '.join(conn)}]  will [{', '.join(will)}]"
                    )


if __name__ == "__main__":
    args = sys.argv[1:]
    windows = []
    for flag, name, lo, hi in (("--short", "short", -20, 180), ("--long", "long", -40, 200)):
        while flag in args:
            i = args.index(flag)
            at = float(args[i + 1])
            windows.append((name, at, at + lo, at + hi))
            del args[i:i + 2]
    picked = [s for s in args if s in STACKS] or list(STACKS)
    main(picked, tuple(windows) or WINDOWS)
