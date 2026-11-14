#!/bin/bash
# Start the three stacks. The first hour of this run is the test.
# If that hour passes, leave the containers up. Do not run this script again.
set -euo pipefail
cd "$(dirname "$0")"

if docker compose ps -q | grep -q .; then
  echo "containers already exist. leave a passing hour running. if the hour failed: docker compose down -v, then start again."
  exit 1
fi

python3 - << 'PY'
import sys
vals = {}
for line in open("devices.env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    vals[k] = v.strip()
missing = []
for dev in ("CARDIAC", "DISPENSER", "AIR"):
    for field in ("TOPICS", "CONFIG_TOPICS"):
        items = [p.strip() for p in vals.get(f"{dev}_{field}", "").split(",") if p.strip()]
        if not items:
            missing.append(f"{dev}_{field}")
        vals[f"{dev}_{field}_LIST"] = items
    items = [p.strip() for p in vals.get(f"{dev}_COMMAND_TOPICS", "").split(",") if p.strip()]
    if dev != "AIR" and not items:
        missing.append(f"{dev}_COMMAND_TOPICS")
    vals[f"{dev}_COMMAND_TOPICS_LIST"] = items
    for field in ("ALARM_TOPIC", "SUB_QOS", "INTERVAL", "QOS", "WARD"):
        if not vals.get(f"{dev}_{field}"):
            missing.append(f"{dev}_{field}")
if missing:
    sys.exit("fill devices.env before the hour: " + ", ".join(missing))
for dev in ("CARDIAC", "DISPENSER", "AIR"):
    qos = int(vals[f"{dev}_QOS"])
    sub_qos = int(vals[f"{dev}_SUB_QOS"])
    interval = float(vals[f"{dev}_INTERVAL"])
    topics = vals[f"{dev}_TOPICS_LIST"]
    alarm = vals[f"{dev}_ALARM_TOPIC"]
    named = topics + vals[f"{dev}_CONFIG_TOPICS_LIST"] + vals[f"{dev}_COMMAND_TOPICS_LIST"] + [alarm]
    bare = [item for item in named if "{id}" not in item]
    if bare:
        sys.exit(dev + " topic has no {id} (Zhang's topics have none; this capture adds one): " + ", ".join(bare))
    if alarm in topics:
        sys.exit(dev + " lists its alarm topic inside TOPICS. Alerts are events only, not part of the cycle.")
    if dev == "CARDIAC" and len(topics) != 3:
        sys.exit("CARDIAC_TOPICS must be the three non-alert topics, in Zhang's order")
    if qos not in (0, 1, 2) or sub_qos not in (0, 1, 2) or interval <= 0:
        sys.exit(f"{dev} QoS must be 0, 1, or 2 and interval must be positive")
    if len(topics) > 1 and interval <= (len(topics) - 1) * 0.04:
        sys.exit(f"{dev} interval is shorter than the 40 ms topic list")
    count = (70.0 / interval) * len(topics)
    print(f"{dev}: about {count:.0f} messages in 70 s across {len(topics)} topics")
    if count > 8000:
        sys.exit(f"{dev} would queue {count:.0f} messages, above the client queue of 10000")
print("devices.env ok")
PY

echo "checking that distribution normal is accepted"
docker run --rm --cap-add NET_ADMIN nicolaka/netshoot \
  tc qdisc add dev eth0 root netem delay 30ms 10ms distribution normal

# Stop the previous run's watchdog and event log before moving its files.
if [[ -f logs/watchdog.pid ]]; then
  kill "$(cat logs/watchdog.pid)" 2>/dev/null || true
fi
if [[ -f logs/events.pid ]]; then
  kill "$(cat logs/events.pid)" 2>/dev/null || true
fi
# Never delete an earlier run's logs: move them aside instead.
if [[ -d logs ]] && [[ -n "$(ls -A logs 2>/dev/null)" ]]; then
  archive="logs-archive-$(date +%Y%m%d-%H%M%S)"
  mv logs "$archive"
  echo "earlier logs moved to $archive"
fi
mkdir -p logs/typical logs/light logs/degraded
chmod 777 logs/typical logs/light logs/degraded
echo "building images before the clock starts"
docker compose build
python3 -c 'import clock; clock.write_origin("run_start")'
cp preregistration.txt "logs/preregistration.$(head -n 1 run_start).txt"
cp devices.env "logs/devices.$(head -n 1 run_start).env"

docker compose up -d

# run_start's monotonic number was written on this shell. The containers schedule
# against it, so their monotonic clock must be the same one. Stop if it is not.
sleep 5
host_mono=$(python3 -c 'import time; print(time.monotonic())')
cont_mono=$(docker exec cap-typical-logger python -c 'import time; print(time.monotonic())')
if ! python3 -c "import sys; sys.exit(0 if abs($host_mono - $cont_mono) < 1.0 else 1)"; then
  echo "host monotonic $host_mono and container monotonic $cont_mono differ by more than 1 s."
  echo "the containers do not share this shell's clock. stopping."
  docker compose down -v
  exit 1
fi
echo "monotonic clock shared with containers (host $host_mono, container $cont_mono)"

nohup stdbuf -oL docker compose events --json > logs/compose-events.jsonl 2>&1 &
echo $! > logs/events.pid
nohup python3 watch.py > logs/watchdog.out 2>&1 &
echo $! > logs/watchdog.pid
echo "run_start=$(head -n 1 run_start)"
echo "hour clock started. leave this WSL terminal open for the seven days."
echo "also leave the PowerShell window that is running: wsl -d Ubuntu -e sleep infinity"
echo "tomorrow, logs/alive.log should have a new block. if it stopped, the capture stopped."
