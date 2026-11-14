#!/bin/sh
# Evaluation passwords. Each identity's password is pw-<identity>.
# The capture broker does not use this file.
set -e
cd "$(dirname "$0")"
out=passwords
rm -f "$out"
first=1
for kind in cardiac dispenser air; do
  i=0
  while [ "$i" -lt 10 ]; do
    user="$kind-$i"
    if [ "$first" -eq 1 ]; then
      mosquitto_passwd -b -c "$out" "$user" "pw-$user"
      first=0
    else
      mosquitto_passwd -b "$out" "$user" "pw-$user"
    fi
    i=$((i + 1))
  done
done
for stack in typical light degraded; do
  mosquitto_passwd -b "$out" "logger-$stack" "pw-logger-$stack"
  mosquitto_passwd -b "$out" "clinical-$stack" "pw-clinical-$stack"
done
echo "wrote $out"
