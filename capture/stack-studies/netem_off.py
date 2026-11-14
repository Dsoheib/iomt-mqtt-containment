"""Netem-off hour. The rule is fixed here, before this hour's numbers exist.

Two tests run together for 60 minutes. Blackouts stay off.

  Baseline: light, typical, and degraded, same ten-clients-per-container topology,
            no netem qdisc. The vital one-way delay is the host contribution.
  Solo:     one cardiac client, own container, own broker and logger,
            delay 30ms 10ms distribution normal. No clinical app.
  Shared:   ten cardiac clients in one container, own broker and logger,
            the same netem string, the same hour. The control for solo.

sharing = shared cardiac median minus solo cardiac median.
Both are measured in this hour, on cardiac clients only, so host load and
device type are the same on both sides. The quiet hour's typical median
(86.7 ms, all device types) is printed for reference and does not decide.

  SPLIT          sharing is at least 20 ms.
                 One container per client before the profile hours.
                 The declared netem strings stay.
  KEEP TOPOLOGY  sharing is under 20 ms.
                 Ten clients stay in one container.
                 Report the measured one-way delays.
                 Do not cite typical as the 32.3 ms Wi-Fi mean.

20 ms sits between the quiet-hour excesses (+12 ms light, +57 ms typical)
and is not revised after this hour.

The three baseline medians must lie within 10 ms. A wider span means the
host number is not one number, and the hour decides nothing.

Exit 0 KEEP TOPOLOGY, exit 1 SPLIT, exit 2 the window is not valid.
Exit 3 from `start` means a qdisc was wrong and retrying will not fix it.

  python3 netem_off.py start
  python3 netem_off.py check
"""

import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAP = ROOT / "logs" / "netem-off.json"
STACKS = ("light", "typical", "degraded")
DEVICES = ("cardiac", "dispenser", "air")
MIN_SECONDS = 60 * 60
QUIET_TYPICAL_MS = 86.7
GAP_MS = 20.0
SPAN_MS = 10.0
SOLO_ARGS = ["delay", "30ms", "10ms", "distribution", "normal"]


def sh(args):
    result = subprocess.run(args, check=True, capture_output=True, text=True)
    return result.stdout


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


def qdisc_show(container):
    return sh(["docker", "exec", container, "tc", "qdisc", "show"])


def qdisc_problems():
    problems = []
    for stack in STACKS:
        for device in DEVICES:
            name = f"cap-{stack}-{device}"
            if "netem" in qdisc_show(name):
                problems.append(f"{name} still has a netem qdisc")
    for name in ("cap-solo-cardiac", "cap-shared-cardiac"):
        if "netem" not in qdisc_show(name):
            problems.append(f"{name} has no netem qdisc")
    return problems


def ready():
    waiting = []
    for stack in STACKS:
        for device in DEVICES:
            name = f"cap-{stack}-{device}"
            count = mqtt_established(name)
            if count < 10:
                waiting.append(f"{name} has {count} MQTT connections, need 10")
    solo = mqtt_established("cap-solo-cardiac")
    if solo != 1:
        waiting.append(f"cap-solo-cardiac has {solo} MQTT connections, need 1")
    shared = mqtt_established("cap-shared-cardiac")
    if shared < 10:
        waiting.append(f"cap-shared-cardiac has {shared} MQTT connections, need 10")
    return waiting


def start():
    waiting = ready()
    if waiting:
        print(waiting[0])
        raise SystemExit(1)
    problems = qdisc_problems()
    if problems:
        for problem in problems:
            print(problem)
        raise SystemExit(3)
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(
        json.dumps({"mono": time.monotonic(), "wall": time.time()}, indent=2),
        encoding="utf-8",
    )
    print(f"snapshot {SNAP}")
    print("check after 60 minutes: python3 netem_off.py check")


def log_rows(stack, device):
    path = ROOT / "logs" / stack / f"netem-{device}.log"
    if not path.exists():
        return None, [f"missing {path}"]
    rows = []
    bad = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.startswith("{"):
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            bad.append(f"unreadable {path}")
    return rows, bad


def window_problems(mono0):
    problems = []
    for stack in STACKS:
        for device in DEVICES:
            rows, bad = log_rows(stack, device)
            problems.extend(bad)
            if rows is None:
                continue
            if not any(row.get("args") == ["qdisc", "off"] for row in rows):
                problems.append(f"{stack} {device} did not record qdisc off")
            for row in rows:
                if (row.get("args") or [])[:2] == ["loss", "100%"]:
                    problems.append(f"{stack} {device} loss 100%")
    for side in ("solo", "shared"):
        rows, bad = log_rows(side, "cardiac")
        problems.extend(bad)
        if rows is None:
            continue
        if not any((row.get("args") or [])[:5] == SOLO_ARGS for row in rows):
            problems.append(f"{side} cardiac did not record delay 30ms 10ms")
        if any(row.get("args") == ["qdisc", "off"] for row in rows):
            problems.append(f"{side} cardiac recorded qdisc off")
        for row in rows:
            args = row.get("args") or []
            if args[:2] == ["loss", "100%"] and (row.get("mono") is None or float(row["mono"]) >= mono0):
                problems.append(f"{side} cardiac loss 100%")
    return problems


def delays(stack, mono0, client_id=None):
    """Same percentile as quiet_tcp.delays, so these medians compare with 86.7."""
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
            if client_id is not None and body.get("client_id") != client_id:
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


def decide(sharing):
    if sharing >= GAP_MS:
        return 1, "SPLIT"
    return 0, "KEEP TOPOLOGY"


def check():
    if not SNAP.exists():
        raise SystemExit("no snapshot. run: python3 netem_off.py start")
    saved = json.loads(SNAP.read_text(encoding="utf-8"))
    mono0 = float(saved["mono"])
    elapsed = time.monotonic() - mono0
    print(f"elapsed {elapsed / 60:.1f} min")
    if elapsed < MIN_SECONDS:
        print("too soon. the rule needs 60 minutes.")
        return 2
    problems = qdisc_problems() + window_problems(mono0)
    if problems:
        print("window invalid.")
        for problem in problems:
            print(f"  {problem}")
        return 2
    print()
    medians = []
    for stack in STACKS:
        sample = delays(stack, mono0)
        if sample is None:
            print(f"{stack}: no delay sample")
            print("window invalid. a baseline stack has fewer than 20 vitals.")
            return 2
        medians.append(sample[1])
        print(f"{stack}: no netem, vitals n {sample[0]}, median {sample[1]:.1f} ms, p99 {sample[2]:.1f} ms")
    span = max(medians) - min(medians)
    host = sorted(medians)[1]
    print(f"host contribution: {host:.1f} ms (middle of the three medians, span {span:.1f} ms)")
    if span > SPAN_MS:
        print("window invalid. the three no-netem medians are more than 10 ms apart.")
        return 2
    solo = delays("solo", mono0, client_id="cardiac-0")
    if solo is None:
        print("window invalid. the solo cardiac client has fewer than 20 vitals.")
        return 2
    shared = delays("shared", mono0)
    if shared is None:
        print("window invalid. the shared cardiac container has fewer than 20 vitals.")
        return 2
    sharing = shared[1] - solo[1]
    print(f"solo cardiac:   n {solo[0]}, median {solo[1]:.1f} ms, p99 {solo[2]:.1f} ms")
    print(f"shared cardiac: n {shared[0]}, median {shared[1]:.1f} ms, p99 {shared[2]:.1f} ms")
    print(f"sharing = {shared[1]:.1f} - {solo[1]:.1f} = {sharing:.1f} ms")
    print(f"(reference only: quiet-hour typical median, all device types, was {QUIET_TYPICAL_MS} ms)")
    print()
    code, name = decide(sharing)
    if name == "SPLIT":
        print("SPLIT. sharing is at least 20 ms.")
        print("Use one container per client before the profile hours.")
        print("The declared netem strings stay.")
    else:
        print("KEEP TOPOLOGY. sharing is under 20 ms.")
        print("Ten clients stay in one container.")
        print("Report the measured one-way delays.")
        print("Do not cite typical as the 32.3 ms Wi-Fi mean.")
    print(f"The host contribution above is {host:.1f} ms. It does not move this verdict.")
    return code


if __name__ == "__main__":
    import sys

    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "start":
        start()
    elif command == "check":
        raise SystemExit(check())
    else:
        raise SystemExit("usage: python3 netem_off.py start|check")
