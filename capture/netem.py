"""Apply the stack profile, then the two blackouts, on the container egress device."""

import json
import os
import subprocess
import sys
import time

import clock

SHORT_AT = 120
SHORT_EVERY = 3 * 3600
SHORT_LEN = 20
LONG_AT = 15 * 60
LONG_EVERY = 12 * 3600
LONG_LEN = 70
HORIZON = 8 * 24 * 3600


def apply(dev, args):
    subprocess.check_call(["tc", "qdisc", "replace", "dev", dev, "root", "netem", *args])
    record = {"event": "netem", "args": args}
    record.update(clock.stamp())
    print(json.dumps(record), flush=True)


def main():
    dev = sys.argv[1]
    base = sys.argv[2:]
    _wall, run_mono = clock.read_origin()
    events = []
    t = SHORT_AT
    while t < HORIZON:
        events.append((t, SHORT_LEN))
        t += SHORT_EVERY
    t = LONG_AT
    while t < HORIZON:
        events.append((t, LONG_LEN))
        t += LONG_EVERY
    events.sort()

    apply(dev, base)
    if os.environ.get("BLACKOUTS", "1") == "0":
        record = {"event": "netem", "args": ["blackouts", "off"]}
        record.update(clock.stamp())
        print(json.dumps(record), flush=True)
        while True:
            time.sleep(3600)
    for rel, dur in events:
        t_on = run_mono + rel
        t_off = t_on + dur
        now = time.monotonic()
        if now >= t_off:
            continue
        if now < t_on:
            clock.sleep_until(t_on)
        apply(dev, ["loss", "100%"])
        clock.sleep_until(t_off)
        apply(dev, base)


if __name__ == "__main__":
    main()
