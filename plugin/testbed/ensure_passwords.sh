#!/bin/sh
# Append any missing evaluation identities. Never uses -c (does not wipe).
set -e
cd "$(dirname "$0")"
out=passwords
if [ ! -f "$out" ]; then
  echo "missing $out — copy eval/passwords from the Mac first" >&2
  exit 1
fi
add() {
  user=$1
  if grep -q "^${user}:" "$out" 2>/dev/null; then
    return 0
  fi
  mosquitto_passwd -b "$out" "$user" "pw-$user"
  echo "added $user"
}
for kind in cardiac dispenser air; do
  i=0
  while [ "$i" -lt 30 ]; do
    add "$kind-$i"
    i=$((i + 1))
  done
done
for stack in typical light degraded; do
  add "logger-$stack"
  add "clinical-$stack"
done
add logger-ab
add cmdsub-0
echo "passwords ready: $(wc -l < "$out") lines"
