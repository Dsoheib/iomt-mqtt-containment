"""C1'. Section 11.17 and 11.18a as amended on 27 October 2026.

Imports the frozen rules and does not modify them. Silence is a notice.
It is not a violation and it does not restrict. The cycle slack is 2.
N counts vitals the cycle accountant admitted. A flagged vital does not
add to N, and the anchor does not move.
"""

import envelope_rules as rules

CYCLE_SLACK = 2


def alarm_burst(spec):
    """Two episodes. Section 11.18b. The rate stays the declared mean."""
    return 2 * spec["episode_n"]


def alarm_rate(spec):
    return spec["episode_n"] / (24 * rules.HOUR) + 1 / spec["isolated_mean"]


def cycle_inside(count, elapsed, interval):
    """N <= floor(elapsed / T) + 2. The 2 does not grow with elapsed."""
    if elapsed < 0 or interval <= 0:
        return False
    return count <= (elapsed // interval) + CYCLE_SLACK


def silence_notices(vital_times, threshold):
    """One notice each time the wait for the next floor publish exceeds threshold.

    vital_times is sorted. The notice is the clinical event. It is not a flag.
    """
    notices = []
    previous = None
    for offset in vital_times:
        if previous is not None and offset - previous > threshold:
            notices.append(previous + threshold)
        previous = offset
    return notices


def walk_client(events, spec, bounds, disconnects):
    """Same rows as the frozen walk. The vital bucket is the cycle accountant.

    Alarm burst is two episodes. Catch-up and outages are not charged, and
    the next charged vital of a topic sets a new anchor.
    """
    rate = alarm_rate(spec)
    burst = float(alarm_burst(spec))
    tokens = burst
    last_alarm = None
    n_topics = len(spec["topics"])
    min_gap, max_gap = bounds
    expect = 0
    last_first = None
    prev = None
    catchup = False
    anchors = {}
    for offset, kind, topic, qos in events:
        if kind == "alarm":
            if topic != spec["alarm"]:
                yield offset, kind, False, ("unknown topic",), None, topic
                continue
            if rules.artefact_alarm(offset, spec["index"], spec):
                yield offset, kind, False, (), None, topic
                continue
            reasons = []
            if qos != spec["qos"]:
                reasons.append("QoS")
            if last_alarm is not None:
                tokens = min(burst, tokens + (offset - last_alarm) * rate)
            if not catchup and tokens < 1:
                reasons.append("flagged alarm")
                last_alarm = offset
            elif not catchup:
                tokens -= 1
                last_alarm = offset
            yield offset, kind, catchup, tuple(reasons), None, topic
            continue
        if kind != "vital":
            continue
        try:
            pos = spec["topics"].index(topic)
        except ValueError:
            yield offset, kind, False, ("unknown topic",), None, topic
            prev = offset
            continue
        reasons = []
        gap = None
        spans = prev is not None and rules.spans_outage(prev, offset, disconnects)
        if qos != spec["qos"]:
            reasons.append("QoS")
        if spans:
            expect = (pos + 1) % n_topics
            catchup = True
            anchors = {}
            last_first = offset if pos == 0 else None
        else:
            if pos != expect:
                reasons.append("order")
            expect = (pos + 1) % n_topics
            if pos == 0 and last_first is not None:
                gap = offset - last_first
                inside = min_gap <= gap <= max_gap
                if catchup and inside:
                    catchup = False
                elif not catchup and not inside:
                    reasons.append("gap below" if gap < min_gap else "gap above")
            if pos == 0:
                last_first = offset
        exempt = spans or catchup
        if not exempt:
            anchor, count = anchors.get(topic, (None, 0))
            if anchor is None:
                anchors[topic] = (offset, 1)
            else:
                # A vital already outside the bound is not admitted, so it
                # does not raise N. Otherwise one extra flags the rest of
                # the stretch. Section 11.18a, second amendment.
                prospective = count + 1
                if cycle_inside(prospective, offset - anchor, spec["interval"]):
                    anchors[topic] = (anchor, prospective)
                else:
                    reasons.append("cycle")
        yield offset, kind, exempt, tuple(reasons), gap, topic
        prev = offset
