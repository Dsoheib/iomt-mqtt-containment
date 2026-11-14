"""Pilot and synthetic checks for C1?. The pilot is not a result.

Does not read the seven-day logs.
"""

import math
from pathlib import Path

import envelope_c1p as c1p
import envelope_mine as mine
import envelope_rules as rules

PILOT = Path(__file__).resolve().parent / "pilot-20261018"
G_MIN = 1.651
T_CARDIAC = 2.0


def _send(interval, duration):
    times = []
    t = 0.0
    while t <= duration:
        times.append(t)
        t += interval
    return times


def _rows(times, interval):
    """One topic, so order stays in step. Gap bounds are left open.

    The cycle decision is the one under test.
    """
    spec = mine._spec_for("cardiac", 0)
    spec["interval"] = interval
    topic = spec["topics"][0]
    spec["topics"] = (topic,)
    events = [(offset, "vital", topic, spec["qos"]) for offset in times]
    return list(c1p.walk_client(events, spec, (0.0, 1e9), []))


def admitted(times, interval):
    """Charged vitals the cycle accountant kept. Exempt rows are not charged."""
    return sum(
        1
        for _offset, kind, exempt, reasons, _gap, _topic in _rows(times, interval)
        if kind == "vital" and not exempt and "cycle" not in reasons
    )


def cycle_flags(times, interval):
    return sum(1 for row in _rows(times, interval) if "cycle" in row[3])


def test_schedule_at_the_declared_interval_stays_inside():
    times = _send(T_CARDIAC, 3600)
    assert cycle_flags(times, T_CARDIAC) == 0


def test_small_jitter_stays_inside():
    # Jitter about the declared schedule. It does not shorten every cycle.
    times = [0.0]
    for n in range(1, 200):
        shift = -0.3 if n % 2 else 0.3
        times.append(n * T_CARDIAC + shift)
    assert cycle_flags(times, T_CARDIAC) == 0


def test_g_min_attacker_is_admitted_at_the_declared_rate_plus_slack():
    # Starts when the declared long blackout ends. The next short blackout
    # is at 10920 s, so two hours here is one anchored stretch.
    hour = 3600.0
    start = 1060.0
    times = [start + t for t in _send(G_MIN, hour)]
    kept = admitted(times, T_CARDIAC)
    cap = math.floor((times[-1] - times[0]) / T_CARDIAC) + c1p.CYCLE_SLACK
    assert kept == cap
    assert len(times) - kept > 300
    # Three topics at g_min, minus the declared rate, is the 1140 in 11.18a.
    # Those extra arrivals are flagged. They are not admitted.
    per_hour = 3 * (hour / G_MIN - hour / T_CARDIAC)
    assert per_hour > 1100
    # The second hour of the same stretch adds the declared rate, not another 2.
    longer = [start + t for t in _send(G_MIN, 2 * hour)]
    two = admitted(longer, T_CARDIAC)
    assert two == math.floor((longer[-1] - longer[0]) / T_CARDIAC) + c1p.CYCLE_SLACK
    assert hour / T_CARDIAC - 2 < two - kept < hour / T_CARDIAC + 1


def test_one_duplicate_flags_exactly_one_vital():
    """A stretch already on the slack bound. One extra flags that vital only.

    Arrivals sit 0.3 s early, which the slack of 2 still admits. A second
    copy then crosses the bound. Counting it would flag every vital after it.
    """
    spec = mine._spec_for("cardiac", 0)
    topics = spec["topics"]
    interval = spec["interval"]
    duplicate_at = 10
    events = []
    for n in range(20):
        base = 0.0 if n == 0 else n * interval - 0.3
        for i, topic in enumerate(topics):
            events.append((base + i * 0.01, "vital", topic, spec["qos"]))
        if n == duplicate_at:
            events.append((base + 0.02, "vital", topics[0], spec["qos"]))
    rows = list(c1p.walk_client(events, spec, (1.6, 2.4), []))
    flagged = [row for row in rows if "cycle" in row[3]]
    assert len(flagged) == 1
    flagged_offset = flagged[0][0]
    assert flagged[0][5] == topics[0]
    assert abs(flagged_offset - (duplicate_at * interval - 0.3 + 0.02)) < 1e-9
    later = [
        row for row in rows
        if row[0] > flagged_offset and "cycle" in row[3]
    ]
    assert later == []


def test_silence_is_a_notice_and_not_a_cycle_flag():
    notices = c1p.silence_notices([0.0, 2.0, 30.0], 2.359)
    assert notices == [2.0 + 2.359]


def _pilot_cycle_flags():
    origin = mine.origin_from_netem(PILOT)
    events, disconnects = mine.load_stack(
        mine.resolve_archive(PILOT) / "typical", origin, 0.0, 25 * rules.HOUR
    )
    flagged = []
    checked = 0
    for device in rules.TYPES:
        fit = mine.fit_type(events, disconnects, device)
        for index in range(7, 10):
            spec = mine._spec_for(device, index)
            rows = events.get((device, index), [])
            discs = disconnects.get((device, index), [])
            for offset, kind, catchup, reasons, _gap, topic in c1p.walk_client(
                rows, spec, fit["bounds"], discs
            ):
                if kind != "vital" or catchup or rules.in_blackout(offset):
                    continue
                checked += 1
                if "cycle" in reasons:
                    flagged.append((device, index, offset, topic, reasons))
    return checked, flagged


def test_pilot_held_out_vitals_are_not_flagged_by_the_cycle():
    checked, flagged = _pilot_cycle_flags()
    assert checked > 0, "pilot held-out vitals were not loaded"
    assert flagged == [], (flagged[:8], len(flagged), checked)


if __name__ == "__main__":
    test_schedule_at_the_declared_interval_stays_inside()
    test_small_jitter_stays_inside()
    test_g_min_attacker_is_admitted_at_the_declared_rate_plus_slack()
    test_one_duplicate_flags_exactly_one_vital()
    test_silence_is_a_notice_and_not_a_cycle_flag()
    test_pilot_held_out_vitals_are_not_flagged_by_the_cycle()
    print("c1p checks passed")
