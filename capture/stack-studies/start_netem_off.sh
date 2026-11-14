#!/bin/bash
# One hour: three stacks with no netem qdisc, and one solo cardiac client
# on delay 30ms 10ms. Not the seven-day run.
# After the snapshot line, wait 60 minutes, then: python3 netem_off.py check
set -euo pipefail
cd "$(dirname "$0")"
compose=(docker compose -f docker-compose.yml -f docker-compose.netemoff.yml)

if "${compose[@]}" ps -q | grep -q .; then
  echo "containers already exist. stop the quiet hour and keep its logs before this run."
  exit 1
fi
if [[ -d logs ]] && [[ -n "$(ls -A logs 2>/dev/null)" ]]; then
  echo "logs/ is not empty. move that directory aside first. this script will not delete it."
  exit 1
fi

echo "rule: sharing = shared cardiac median minus solo cardiac median, both measured in this hour under delay 30ms 10ms."
echo "SPLIT if sharing is at least 20 ms: one container per client. The netem strings stay."
echo "KEEP TOPOLOGY if sharing is under 20 ms: ten clients per container, and report the measured delays."
echo "The three no-netem medians are the host contribution. They must lie within 10 ms."

"${compose[@]}" build
python3 -c 'import clock; clock.write_origin("run_start")'
mkdir -p logs/typical logs/light logs/degraded logs/solo logs/shared
chmod 777 logs/typical logs/light logs/degraded logs/solo logs/shared
"${compose[@]}" up -d

echo "waiting until each baseline cardiac container has 10 MQTT connections the shared cardiac container has 10, and the solo client has 1"
for _ in $(seq 1 60); do
  set +e
  python3 netem_off.py start
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    echo "netem-off hour started. leave this machine awake. in 60 minutes: python3 netem_off.py check"
    exit 0
  fi
  if [[ "$rc" -eq 3 ]]; then
    echo "qdisc check failed. leave the containers up and read the lines above."
    exit 3
  fi
  sleep 5
done
echo "clients did not connect. leave the containers up and read docker compose logs."
exit 1
