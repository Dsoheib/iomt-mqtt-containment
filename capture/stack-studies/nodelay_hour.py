"""Nagle test. The rule is fixed here, before this test's median exists.

Solo stack only, 30 minutes, delay 30ms 10ms, blackouts off.
Nagle off on the client socket and on the broker (set_tcp_nodelay true).
mosquitto.conf, used by the seven-day run, is not this broker.

Prior solo median with Nagle left on: 90.9 ms. Printed for reference. It does not decide.
Host contribution from the netem-off hour: 1.4 ms. Declared delay: 30 ms.

  EXPLAINED   median <= 35 ms.
              Nagle with delayed ACK accounts for the excess.
              The seven-day run keeps Nagle on. The paper states that the
              measured delay is netem plus this TCP effect.
  ELSEWHERE   median >= 80 ms.
              The excess remains with Nagle off. Do not turn Nagle off for
              the seven-day run on the strength of this test.
              The next look is ss -ti inside the container.
  UNDECIDED   35 ms < median < 80 ms.
              The test decides nothing. Do not start the profile hour.

35 ms is the top of "about 30-35". 80 ms is still near the measured 90.9.
Neither bound is revised after the test.

Exit 0 EXPLAINED, exit 1 ELSEWHERE, exit 2 the window is not valid, exit 3 UNDECIDED.
Exit 3 from `start` means the setup is wrong and retrying will not fix it.

  python3 nodelay_hour.py start
  python3 nodelay_hour.py check
"""

import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAP = ROOT / "logs" / "nodelay.json"
MIN_SECONDS = 30 * 60
EXPLAINED_MAX_MS = 35.0
ELSEWHERE_MIN_MS = 80.0
PRIOR_SOLO_MS = 90.9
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


def broker_conf_problems():
    """Return (fatal, messages). fatal means retrying will not fix it."""
    seven_day = (ROOT / "mosquitto.conf").read_text(encoding="utf-8")
    if "set_tcp_nodelay" in seven_day:
        return True, ["mosquitto.conf mentions set_tcp_nodelay. The seven-day broker must keep the default."]
    try:
        text = sh(["docker", "exec", "cap-solo-broker", "cat", "/mosquitto/config/mosquitto.conf"])
    except subprocess.CalledProcessError as err:
        return False, [f"broker conf unreadable: {err}"]
    if not any(line.strip() == "set_tcp_nodelay true" for line in text.splitlines()):
        return True, ["solo broker conf does not contain set_tcp_nodelay true"]
    return False, []


def qdisc_problems():
    try:
        text = sh(["docker", "exec", "cap-solo-cardiac", "tc", "qdisc", "show"])
    except subprocess.CalledProcessError as err:
        return [f"qdisc unreadable: {err}"]
    if "netem" not in text:
        return ["cap-solo-cardiac has no netem qdisc"]
    return []


def client_rows():
    path = ROOT / "logs" / "solo" / "cardiac-0.jsonl"
    if not path.exists():
        return None
    rows = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def nodelay_problems():
    rows = client_rows()
    if rows is None:
        return ["missing logs/solo/cardiac-0.jsonl"]
    values = [row.get("value") for row in rows if row.get("event") == "tcp_nodelay"]
    if not values:
        return ["client has not logged tcp_nodelay"]
    # value is the kernel's getsockopt read-back after setsockopt, one per connect.
    # ss -ti cannot confirm this: tcp_info has no TCP_NODELAY field.
    if any(value != 1 for value in values):
        return ["client logged tcp_nodelay other than 1"]
    return []


def ready_problem():
    try:
        count = mqtt_established("cap-solo-cardiac")
    except subprocess.CalledProcessError as err:
        return f"connections unreadable: {err}"
    if count != 1:
        return f"cap-solo-cardiac has {count} MQTT connections, need 1"
    return None


def start():
    fatal, conf = broker_conf_problems()
    if conf:
        for item in conf:
            print(item)
        raise SystemExit(3 if fatal else 1)
    waiting = ready_problem()
    if waiting:
        print(waiting)
        raise SystemExit(1)
    qdisc = qdisc_problems()
    if qdisc:
        for item in qdisc:
            print(item)
        raise SystemExit(3)
    nodelay = nodelay_problems()
    if nodelay:
        print(nodelay[0])
        raise SystemExit(1)
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(
        json.dumps({"mono": time.monotonic(), "wall": time.time()}, indent=2),
        encoding="utf-8",
    )
    print(f"snapshot {SNAP}")
    print("check after 30 minutes: python3 nodelay_hour.py check")


def log_rows(device):
    path = ROOT / "logs" / "solo" / f"netem-{device}.log"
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
    rows, bad = log_rows("cardiac")
    problems = list(bad)
    if rows is None:
        return problems
    if not any((row.get("args") or [])[:5] == SOLO_ARGS for row in rows):
        problems.append("solo cardiac did not record delay 30ms 10ms")
    if any(row.get("args") == ["qdisc", "off"] for row in rows):
        problems.append("solo cardiac recorded qdisc off")
    for row in rows:
        args = row.get("args") or []
        if args[:2] == ["loss", "100%"] and (row.get("mono") is None or float(row["mono"]) >= mono0):
            problems.append("solo cardiac loss 100%")
    return problems


def delays(mono0):
    """Same percentile as quiet_tcp.delays."""
    path = ROOT / "logs" / "solo" / "recv.jsonl"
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
            if body.get("client_id") != "cardiac-0":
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


def decide(median):
    if median <= EXPLAINED_MAX_MS:
        return 0, "EXPLAINED"
    if median >= ELSEWHERE_MIN_MS:
        return 1, "ELSEWHERE"
    return 3, "UNDECIDED"


def check():
    if not SNAP.exists():
        raise SystemExit("no snapshot. run: python3 nodelay_hour.py start")
    saved = json.loads(SNAP.read_text(encoding="utf-8"))
    mono0 = float(saved["mono"])
    elapsed = time.monotonic() - mono0
    print(f"elapsed {elapsed / 60:.1f} min")
    if elapsed < MIN_SECONDS:
        print("too soon. the rule needs 30 minutes.")
        return 2
    _fatal, conf = broker_conf_problems()
    problems = conf + qdisc_problems() + nodelay_problems() + window_problems(mono0)
    if problems:
        print("window invalid.")
        for problem in problems:
            print(f"  {problem}")
        return 2
    sample = delays(mono0)
    if sample is None:
        print("window invalid. the solo cardiac client has fewer than 20 vitals.")
        return 2
    print(f"solo cardiac, Nagle off: n {sample[0]}, median {sample[1]:.1f} ms, p99 {sample[2]:.1f} ms")
    print(f"(reference only: solo median with Nagle on was {PRIOR_SOLO_MS} ms)")
    print()
    code, name = decide(sample[1])
    if name == "EXPLAINED":
        print("EXPLAINED. the median is at most 35 ms.")
        print("Nagle with delayed ACK accounts for the excess.")
        print("The seven-day run keeps Nagle on.")
        print("The paper states that the measured delay is netem plus this TCP effect.")
    elif name == "ELSEWHERE":
        print("ELSEWHERE. the median is at least 80 ms.")
        print("The excess remains with Nagle off.")
        print("Do not turn Nagle off for the seven-day run on the strength of this test.")
        print("The next look is ss -ti inside the container.")
    else:
        print("UNDECIDED. the median is between 35 ms and 80 ms.")
        print("This test decides nothing. Do not start the profile hour.")
    return code


if __name__ == "__main__":
    import sys

    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "start":
        start()
    elif command == "check":
        raise SystemExit(check())
    else:
        raise SystemExit("usage: python3 nodelay_hour.py start|check")
