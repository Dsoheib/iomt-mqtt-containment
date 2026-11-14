#!/bin/bash
# Thirty minutes: one cardiac client, delay 30ms 10ms, Nagle off on both sides.
# Not the profile hour and not the seven-day run.
# After the snapshot line, wait 30 minutes, then: python3 nodelay_hour.py check
set -euo pipefail
cd "$(dirname "$0")"
compose=(docker compose -f docker-compose.nodelay.yml)

if docker ps -q --filter name=cap- | grep -q .; then
  echo "capture containers already exist. stop that run and keep its logs before this test."
  exit 1
fi
if [[ -d logs ]] && [[ -n "$(ls -A logs 2>/dev/null)" ]]; then
  echo "logs/ is not empty. move that directory aside first. this script will not delete it."
  exit 1
fi
if grep -q set_tcp_nodelay mosquitto.conf; then
  echo "mosquitto.conf mentions set_tcp_nodelay. The seven-day broker must keep the default."
  exit 1
fi

echo "rule: median <= 35 ms means Nagle with delayed ACK explains the excess."
echo "median >= 80 ms means it does not. Between those two, the test decides nothing."
echo "The seven-day run keeps Nagle on either way."

"${compose[@]}" build
python3 -c 'import clock; clock.write_origin("run_start")'
mkdir -p logs/solo
chmod 777 logs/solo
"${compose[@]}" up -d

echo "waiting until the solo client has 1 MQTT connection and Nagle is off on both sides"
for _ in $(seq 1 60); do
  set +e
  python3 nodelay_hour.py start
  rc=$?
  set -e
  if [[ "$rc" -eq 0 ]]; then
    echo "nodelay test started. leave this machine awake. in 30 minutes: python3 nodelay_hour.py check"
    exit 0
  fi
  if [[ "$rc" -eq 3 ]]; then
    echo "setup check failed. leave the containers up and read the lines above."
    exit 3
  fi
  sleep 5
done
echo "the solo client did not come up with Nagle off. leave the containers up and read docker compose logs."
exit 1
