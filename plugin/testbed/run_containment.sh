#!/bin/bash
# Containment delay §11.24. Run on the capture PC AFTER docker compose stop
# and AFTER the plugin is compiled. Prefer after A/B, or alone.
# Full:  sudo ./run_containment.sh
# Smoke: CD_REPEATS=2 CD_SKIP_LOAD=1 AB_SKIP_NETEM=1 ./run_containment.sh
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f contain.so ]]; then
  echo "compile plugin first: cc -I/usr/include -fPIC -shared contain.c -o contain.so -lcrypto" >&2
  exit 1
fi

./ensure_passwords.sh
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
  .venv/bin/pip install -q 'paho-mqtt>=2.1.0'
fi
mkdir -p /tmp/labeltest cd-out
PY=.venv/bin/python

echo "======== CONTROL: plugin off, connected must be non-zero ========"
CD_SKIP_LOAD=1 AB_SKIP_NETEM=1 CD_REPEATS=1 \
  "$PY" containment_delay.py --profile typical --control --skip-netem

PROFILES=(typical light degraded)
if [[ "${1:-}" != "" ]]; then
  PROFILES=("$1")
fi

SKIP_NETEM="${AB_SKIP_NETEM:-0}"
for profile in "${PROFILES[@]}"; do
  echo "======== containment profile=$profile (kick) ========"
  if [[ "$SKIP_NETEM" == "1" ]]; then
    "$PY" containment_delay.py --profile "$profile" --skip-netem
  else
    if [[ "$(id -u)" -ne 0 ]]; then
      echo "re-run with sudo for netem, or AB_SKIP_NETEM=1" >&2
      exit 1
    fi
    "$PY" containment_delay.py --profile "$profile"
  fi
done

# Section 11.33: typical connected without kick, for the residual-of-20 pair.
echo "======== containment typical connected --no-kick ========"
if [[ "$SKIP_NETEM" == "1" ]]; then
  "$PY" containment_delay.py --profile typical --case connected --no-kick --skip-netem
else
  "$PY" containment_delay.py --profile typical --case connected --no-kick
fi

echo "======== containment summaries ========"
find cd-out -name '*.json' | sort | while read -r f; do
  echo "--- $f ---"
  python3 -c "import json,sys; d=json.load(open(sys.argv[1])); d.pop('rows',None); print(json.dumps(d,indent=2))" "$f"
done
echo "done. copy cd-out/ to the Mac"
