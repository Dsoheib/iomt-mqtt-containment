#!/bin/bash
set -euo pipefail

prefix=$(echo "$DEVICE" | tr '[:lower:]' '[:upper:]')
topics_var="${prefix}_TOPICS"
alarm_var="${prefix}_ALARM_TOPIC"
config_var="${prefix}_CONFIG_TOPICS"
command_var="${prefix}_COMMAND_TOPICS"
subqos_var="${prefix}_SUB_QOS"
interval_var="${prefix}_INTERVAL"
qos_var="${prefix}_QOS"
ward_var="${prefix}_WARD"
export TOPICS="${!topics_var}"
export ALARM_TOPIC="${!alarm_var}"
export CONFIG_TOPICS="${!config_var}"
export COMMAND_TOPICS="${!command_var}"
export SUB_QOS="${!subqos_var}"
export INTERVAL="${!interval_var}"
export QOS="${!qos_var}"
export WARD="${!ward_var}"

dev=$(ip -o route show to default | awk '{print $5; exit}')
if [[ -z "$dev" ]]; then
  echo "no default route" >&2
  exit 1
fi

touch "/logs/netem-${DEVICE}.log"
chmod 666 "/logs/netem-${DEVICE}.log"
if [[ "${QDISC:-on}" == "off" ]]; then
  # No netem qdisc. The default interface queue stays. This is the host baseline.
  python - << 'PY' > "/logs/netem-${DEVICE}.log" 2>&1
import json
import clock
record = {"event": "netem", "args": ["qdisc", "off"]}
record.update(clock.stamp())
print(json.dumps(record), flush=True)
PY
else
  # shellcheck disable=SC2086
  tc qdisc replace dev "$dev" root netem $NETEM
  # shellcheck disable=SC2086
  python /app/netem.py "$dev" $NETEM > /logs/netem-${DEVICE}.log 2>&1 &
fi

python - << 'PY'
import os, socket, time
host = os.environ["BROKER"]
for _ in range(60):
    try:
        s = socket.create_connection((host, 1883), 2)
        s.close()
        break
    except OSError:
        time.sleep(0.5)
else:
    raise SystemExit("broker not reachable")
PY

for _ in $(seq 1 60); do
  if [[ -f /logs/logger.ready ]]; then
    break
  fi
  sleep 0.5
done
if [[ ! -f /logs/logger.ready ]]; then
  echo "logger did not subscribe" >&2
  exit 1
fi

count="${CLIENTS:-10}"
for i in $(seq 0 $((count - 1))); do
  INDEX=$i python /app/client.py > "/logs/${DEVICE}-${i}.jsonl" 2>&1 &
done
wait
