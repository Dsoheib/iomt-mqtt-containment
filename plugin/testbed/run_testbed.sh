#!/bin/bash
# Full testbed after capture stop. On the capture PC (WSL):
#
#   cd ~/envelope-capture/eval
#   ./run_testbed.sh
#
# Order: compile plugin ? passwords ? A/B (3 profiles) ? containment (3 profiles).
# Wall time: many hours. For a 2-minute smoke on this Mac:
#   AB_BLOCK_SEC=60 AB_DROP_SEC=10 AB_SKIP_NETEM=1 CD_REPEATS=1 CD_SKIP_LOAD=1 \
#     ./run_testbed.sh smoke
set -euo pipefail
cd "$(dirname "$0")"

mode="${1:-full}"

echo "== compile contain.so =="
if [[ "$(uname -s)" == "Darwin" ]]; then
  cc -I/opt/homebrew/include -fPIC -shared -undefined dynamic_lookup contain.c -o contain.so
else
  cc -I/usr/include -fPIC -shared contain.c -o contain.so -lcrypto
fi
shasum -a 256 contain.c contain.so
./ensure_passwords.sh
mkdir -p /tmp/labeltest

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -q 'paho-mqtt>=2.1.0'
fi
PY=.venv/bin/python

if [[ "$mode" == "smoke" ]]; then
  export AB_BLOCK_SEC="${AB_BLOCK_SEC:-60}"
  export AB_DROP_SEC="${AB_DROP_SEC:-10}"
  export AB_SKIP_NETEM=1
  export CD_REPEATS="${CD_REPEATS:-1}"
  export CD_SKIP_LOAD=1
  echo "== CONTROL containment (plugin off: connected+offline queues) =="
  "$PY" containment_delay.py --profile typical --control --skip-netem
  echo "== smoke containment with plugin (kick) =="
  "$PY" containment_delay.py --profile typical --case connected --skip-netem
  echo "== smoke containment --no-kick (expect ~20) =="
  "$PY" containment_delay.py --profile typical --case connected --no-kick --skip-netem
  echo "== smoke containment offline (admin/restrict then reconnect) =="
  "$PY" containment_delay.py --profile typical --case offline --skip-netem
  echo "== smoke containment pubrel =="
  "$PY" containment_delay.py --profile typical --case pubrel --skip-netem
  echo "== smoke A/B typical =="
  "$PY" ab_latency.py --profile typical --skip-netem
  echo "smoke done"
  exit 0
fi

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "full testbed is for the capture PC (Linux/WSL). Use: ./run_testbed.sh smoke" >&2
  exit 1
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo "full testbed needs sudo for netem: sudo ./run_testbed.sh" >&2
  exit 1
fi

./run_ab.sh
./run_containment.sh
echo "testbed complete. copy eval/ab-out and eval/cd-out to the Mac"
