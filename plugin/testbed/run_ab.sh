#!/bin/bash
# A/B latency §11.21–11.22. Run on the capture PC AFTER: docker compose stop
# Full run (~6 h):  sudo ./run_ab.sh
# Short smoke:      AB_BLOCK_SEC=90 AB_DROP_SEC=10 AB_SKIP_NETEM=1 ./run_ab.sh
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f contain.so ]]; then
  echo "compile plugin first:"
  echo "  cc -I/usr/include -fPIC -shared contain.c -o contain.so -lcrypto"
  exit 1
fi

./ensure_passwords.sh
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -q 'paho-mqtt>=2.1.0'
fi
mkdir -p /tmp/labeltest ab-out
PY=.venv/bin/python

PROFILES=(typical light degraded)
if [[ "${1:-}" != "" ]]; then
  PROFILES=("$1")
fi

SKIP_NETEM="${AB_SKIP_NETEM:-0}"
for profile in "${PROFILES[@]}"; do
  echo "======== A/B profile=$profile ========"
  if [[ "$SKIP_NETEM" == "1" ]]; then
    "$PY" ab_latency.py --profile "$profile" --skip-netem
  else
    # netem needs root on Linux
    if [[ "$(id -u)" -ne 0 ]]; then
      echo "re-run with sudo for netem, or AB_SKIP_NETEM=1" >&2
      exit 1
    fi
    "$PY" ab_latency.py --profile "$profile"
  fi
done

echo "======== A/B summaries ========"
for profile in typical light degraded; do
  if [[ -f "ab-out/$profile/summary.json" ]]; then
    echo "--- $profile ---"
    cat "ab-out/$profile/summary.json"
  fi
done
echo "done. copy ab-out/ to the Mac"
