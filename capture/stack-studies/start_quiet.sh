#!/bin/bash
# One quiet hour: the three profiles, blackouts off. Not the seven-day run.
# After it prints the snapshot line, wait 60 minutes, then: python3 quiet_tcp.py check
set -euo pipefail
cd "$(dirname "$0")"
compose=(docker compose -f docker-compose.yml -f docker-compose.quiet.yml)

if "${compose[@]}" ps -q | grep -q .; then
  echo "containers already exist. this is not a second start on a live capture."
  exit 1
fi
if [[ -d logs ]] && [[ -n "$(ls -A logs 2>/dev/null)" ]]; then
  echo "logs/ is not empty. move the pilot aside first. this script will not delete it."
  exit 1
fi

echo "rule: KEEP if broker reorder counters stay at 0 on light and on typical for 60 minutes with no loss-100 blackout."
echo "DECLARE if those counters increase. The netem numbers are not edited either way."
echo "If DECLARE, read the reordering section of man tc-netem on this PC."
echo "One-way delay lines are printed only. They do not change KEEP or DECLARE."

"${compose[@]}" build
python3 -c 'import clock; clock.write_origin("run_start")'
mkdir -p logs/typical logs/light logs/degraded
chmod 777 logs/typical logs/light logs/degraded
"${compose[@]}" up -d

echo "waiting until each cardiac container has 10 MQTT connections"
for _ in $(seq 1 60); do
  if python3 quiet_tcp.py start; then
    echo "quiet hour started. leave this machine awake. in 60 minutes: python3 quiet_tcp.py check"
    exit 0
  fi
  sleep 5
done
echo "clients did not connect. leave the containers up and read docker compose logs."
exit 1
