"""Envelope rules from analysis-plan-20261020.txt section 11.

Section 11 overrides the quantiles in section 6 and the H1 denominator in
section 7. Gaps use the logger recv_mono. The margin 0.10 is fixed.
"""

import random

SHORT_AT, SHORT_EVERY, SHORT_SPAN = 120, 3 * 3600, 60
LONG_AT, LONG_EVERY, LONG_SPAN = 900, 12 * 3600, 160
MARGIN = 0.10
MARGINS = (0.00, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30)
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 20261021
HOUR = 3600
STATIC_RATE = 10.0
STATIC_BURST = 30

TYPES = {
    "cardiac": {
        "interval": 2.0,
        "qos": 2,
        "topics": (
            "patient-vitals/cardiac/{id}/ecg",
            "patient-vitals/cardiac/{id}/heart-rate",
            "device-status/monitor/{id}/health",
        ),
        "alarm": "patient-alerts/cardiac/{id}/arrhythmia",
        "episode_n": 8,
        "episode_span": 14,
        "isolated_mean": 6 * HOUR,
    },
    "dispenser": {
        "interval": 31.8,
        "qos": 1,
        "topics": (
            "patient-medication/{id}/dispensed",
            "patient-medication/{id}/adherence",
            "device-status/dispenser/{id}/health",
        ),
        "alarm": "patient-alerts/dispenser/{id}/event",
        "episode_n": 4,
        "episode_span": 15,
        "isolated_mean": 12 * HOUR,
    },
    "air": {
        "interval": 33.6,
        "qos": 0,
        "topics": (
            "patient-environment/air-quality/{id}/pm25",
            "patient-environment/air-quality/{id}/humidity",
            "device-status/air-quality/{id}/health",
        ),
        "alarm": "patient-alerts/air-quality/{id}/event",
        "episode_n": 4,
        "episode_span": 15,
        "isolated_mean": 12 * HOUR,
    },
}


def expand(pattern, index):
    return pattern.replace("{id}", str(index))


def in_blackout(offset):
    return _periodic(offset, SHORT_AT, SHORT_EVERY, SHORT_SPAN) or _periodic(
        offset, LONG_AT, LONG_EVERY, LONG_SPAN
    )


def _periodic(rel, at, every, span):
    if rel < at:
        return False
    return (rel - at) % every <= span


def artefact_alarm(offset, index, spec):
    """Minute-30 episode and minute-40 isolated alarm. Not mined, not scored."""
    shift = index * spec["interval"] / 10
    ep_lo = 30 * 60 + shift - 5
    ep_hi = ep_lo + spec["episode_span"] + 30
    iso = 40 * 60 + shift
    if ep_lo <= offset <= ep_hi:
        return True
    return iso - 15 <= offset <= iso + 30


def alarm_bucket(spec):
    """Declared schedule, not a quantile. One-hour capacity includes one burst."""
    rate = spec["episode_n"] / (24 * HOUR) + 1 / spec["isolated_mean"]
    burst = spec["episode_n"]
    return rate, burst, rate * HOUR + burst


def static_abac_capacity():
    """Messages per hour. Any devices.env topic, any QoS, 10/s, burst 30."""
    return STATIC_RATE * HOUR + STATIC_BURST


def zhang_capacity():
    """Zhang permits the same actions. Its detector must not change permit or deny."""
    return static_abac_capacity()


def allowance_curve(spec, charged_groups, scored, episodes=(1, 2, 3, 4)):
    """Flag rate and unflagged capacity for a burst of 1 to 4 episodes.

    Exploratory. The implemented allowance stays one episode and decides H1 and H2.
    """
    rate = spec["episode_n"] / (24 * HOUR) + 1 / spec["isolated_mean"]
    rows = []
    for k in episodes:
        burst = k * spec["episode_n"]
        flags = _blocked(charged_groups, rate, burst)
        rows.append({
            "episodes": k,
            "flags": flags,
            "rate": None if not scored else flags / scored,
            "capacity": rate * HOUR + burst,
        })
    return rows


def gap_bounds(gaps, interval, margin):
    if not gaps:
        return None
    return min(gaps) - margin * interval, max(gaps) + margin * interval


def overlaps_blackout(left, right):
    """True when [left, right] meets a declared blackout window."""
    return _overlaps(left, right, SHORT_AT, SHORT_EVERY, SHORT_SPAN) or _overlaps(
        left, right, LONG_AT, LONG_EVERY, LONG_SPAN
    )


def _overlaps(left, right, at, every, span):
    if right <= left or right < at:
        return False
    k_first = 0 if left < at else int((left - at) // every)
    for k in (k_first - 1, k_first, k_first + 1):
        if k < 0:
            continue
        start = at + k * every
        if start < right and start + span > left:
            return True
    return False


def spans_outage(left, right, disconnects):
    """The gap crosses a blackout or a disconnect. Every QoS, every topic."""
    if overlaps_blackout(left, right):
        return True
    return any(left < stamp < right for stamp in disconnects)


def clean_gaps(times, disconnected_between):
    """First-topic gaps that are not an outage and not the catch-up after one.

    A gap after an outage stays out of the fit until one lands inside the
    bounds of the gaps that were never catch-up. That keeps a burst of
    queued cycles from pulling the lower bound down to a few milliseconds.
    """
    pieces = []
    for left, right in zip(times, times[1:]):
        if spans_outage(left, right, ()) or disconnected_between(left, right):
            pieces.append(None)
        else:
            pieces.append(right - left)
    settled = []
    catchup = False
    for gap in pieces:
        if gap is None:
            catchup = True
            continue
        if not catchup:
            settled.append(gap)
    if not settled:
        return [gap for gap in pieces if gap is not None]
    mid = median(settled)
    low = min(settled) - MARGIN * mid
    high = max(settled) + MARGIN * mid
    gaps = []
    catchup = False
    for gap in pieces:
        if gap is None:
            catchup = True
            continue
        if catchup:
            if low <= gap <= high:
                catchup = False
                gaps.append(gap)
            continue
        gaps.append(gap)
    return gaps


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def most_in_window(times, window):
    if not times:
        return 0
    best = 1
    start = 0
    for end, stamp in enumerate(times):
        while stamp - times[start] > window:
            start += 1
        best = max(best, end - start + 1)
    return best


BURST_GRID = (1, 2, 3, 4, 5, 8, 10, 15, 20, 30, 40, 60, 120)
REASONS = (
    "gap below",
    "gap above",
    "order",
    "QoS",
    "vital bucket",
    "flagged alarm",
    "unknown topic",
)


def nearest_blackout(offset):
    """Distance in seconds to the nearest declared blackout, and which one.

    Distance 0 means the publish falls inside a short or long window.
    """
    best = None
    for name, at, every, span in (
        ("short", SHORT_AT, SHORT_EVERY, SHORT_SPAN),
        ("long", LONG_AT, LONG_EVERY, LONG_SPAN),
    ):
        if offset <= at:
            starts = (at,)
        else:
            k = int((offset - at) // every)
            starts = tuple(at + i * every for i in (k - 1, k, k + 1) if i >= 0)
        for start in starts:
            end = start + span
            if start <= offset <= end:
                return 0.0, name
            dist = (start - offset) if offset < start else (offset - end)
            if best is None or dist < best[0]:
                best = (dist, name)
    return best


def smallest_burst(groups, rate, fraction):
    """Smallest grid burst that, at a fixed rate, blocks no more than fraction.

    Exploratory only. The pre-registered H1 burst stays the 10 s window.
    """
    total = sum(len(times) for times in groups)
    if total == 0 or rate <= 0:
        return None
    limit = fraction * total + 1e-9
    for burst in BURST_GRID:
        if _blocked(groups, rate, burst) <= limit:
            return burst
    return None


def token_blocked(times, rate, burst):
    """How many stamps a per-client bucket rejects. Rate is messages per second."""
    if rate <= 0:
        return len(times)
    tokens = float(burst)
    last = None
    blocked = 0
    for stamp in times:
        if last is not None:
            tokens = min(float(burst), tokens + (stamp - last) * rate)
        last = stamp
        if tokens >= 1:
            tokens -= 1
        else:
            blocked += 1
    return blocked


def matched_rate_limit(groups, envelope_fraction):
    """Smallest attacker capacity (messages per hour) that blocks no more
    legitimate publishes than the envelope. Burst is free, not fixed at 30.
    """
    total = sum(len(times) for times in groups)
    if total == 0:
        return None
    peak = 0.0
    for times in groups:
        for left, right in zip(times, times[1:]):
            gap = right - left
            if gap > 0:
                peak = max(peak, 1 / gap)
    peak = max(peak, 1.0)
    best = None
    for burst in BURST_GRID:
        rate = _smallest_rate(groups, total, burst, envelope_fraction, peak * 4)
        if rate is None:
            continue
        capacity = rate * HOUR + burst
        if best is None or capacity < best[0]:
            best = (capacity, rate, burst)
    return best


def _smallest_rate(groups, total, burst, fraction, rate_hi):
    limit = fraction * total + 1e-9
    if _blocked(groups, rate_hi, burst) > limit:
        return None
    lo, hi = 0.0, rate_hi
    for _ in range(24):
        mid = (lo + hi) / 2
        if _blocked(groups, mid, burst) <= limit:
            hi = mid
        else:
            lo = mid
    return hi


def _blocked(groups, rate, burst):
    return sum(token_blocked(times, rate, burst) for times in groups)


def bootstrap_rate(units, draws=BOOTSTRAP_DRAWS, seed=BOOTSTRAP_SEED):
    """95% interval. Each unit is (publishes, violations) for one client-day."""
    if not units:
        return None
    rng = random.Random(seed)
    n = len(units)
    vals = []
    for _ in range(draws):
        pubs = viol = 0
        for _pick in range(n):
            count, bad = units[rng.randrange(n)]
            pubs += count
            viol += bad
        vals.append(0.0 if pubs == 0 else viol / pubs)
    vals.sort()
    return vals[int(0.025 * (draws - 1))], vals[int(0.975 * (draws - 1))]


class ClientState:
    def __init__(self):
        self.expect = 0
        self.last_first = None
        self.vital_tokens = None
        self.vital_last = None
        self.alarm_tokens = None
        self.alarm_last = None


def walk_client(events, spec, bounds, disconnects):
    """Each yielded row is (offset, kind, catchup, reasons, gap, topic).

    reasons is empty when the publish is inside the envelope. gap is the
    first-topic gap when that gap was tested, and None otherwise.
    A gap that crosses a blackout or a disconnect is not a bound violation,
    for every QoS. The first vital after that gap restarts the cycle order.
    After any outage, no publish of any QoS is charged to either bucket
    until a first-topic gap falls back inside the bounds. Section 11.11c.
    An alarm beyond the allowance is flagged, not refused. Section 11.11a.
    """
    state = ClientState()
    state.vital_tokens = float(spec.get("_vital_burst", 0))
    state.alarm_tokens = float(spec.get("_alarm_burst", 0))
    vital_rate = spec["_vital_rate"]
    vital_burst = spec["_vital_burst"]
    alarm_rate = spec["_alarm_rate"]
    alarm_burst = spec["_alarm_burst"]
    n_topics = len(spec["topics"])
    min_gap, max_gap = bounds
    expect = 0
    last_first = None
    prev = None
    catchup = False
    for offset, kind, topic, qos in events:
        if kind == "alarm":
            if topic != spec["alarm"]:
                yield offset, kind, False, ("unknown topic",), None, topic
                continue
            if artefact_alarm(offset, spec["index"], spec):
                yield offset, kind, False, (), None, topic
                continue
            reasons = []
            if qos != spec["qos"]:
                reasons.append("QoS")
            if not catchup and not _take(state, "alarm", offset, alarm_rate, alarm_burst):
                reasons.append("flagged alarm")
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
        spans = prev is not None and spans_outage(prev, offset, disconnects)
        if qos != spec["qos"]:
            reasons.append("QoS")
        if spans:
            expect = (pos + 1) % n_topics
            catchup = True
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
        if not exempt and not _take(state, "vital", offset, vital_rate, vital_burst):
            reasons.append("vital bucket")
        yield offset, kind, exempt, tuple(reasons), gap, topic
        prev = offset


def score_client(events, spec, bounds, vital_rate, vital_burst, alarm_rate, alarm_burst, disconnects):
    """Returns scored, violations, per-day pairs, violation rows, and charged alarms.

    Each violation row is (offset, reasons, gap, topic). Charged alarms are the
    non-artefact alarms outside catch-up, one list for this client. Artefact
    alarms are omitted from the counts. Catch-up publishes are scored and are
    not violations.
    """
    spec = dict(spec)
    spec["_vital_rate"] = vital_rate
    spec["_vital_burst"] = vital_burst
    spec["_alarm_rate"] = alarm_rate
    spec["_alarm_burst"] = alarm_burst
    days = {}
    found = []
    charged = []
    scored = violations = 0
    for offset, kind, catchup, reasons, gap, topic in walk_client(events, spec, bounds, disconnects):
        bad = bool(reasons)
        if kind == "alarm" and topic == spec["alarm"] and not catchup and not artefact_alarm(offset, spec["index"], spec):
            charged.append(offset)
        if kind == "alarm" and not bad and artefact_alarm(offset, spec["index"], spec):
            continue
        day = int(offset // (24 * HOUR))
        _mark(days, day, bad)
        scored += 1
        violations += int(bad)
        if bad:
            found.append((offset, reasons, gap, topic))
    return scored, violations, days, found, charged


def excess_vital(fit, baseline_capacity, n_topics):
    """Vital publishes per hour above the legitimate mean. Section 11.9a.

    Neither side is defined as 'what the envelope refuses', so both can be
    above zero, and the ratio can fail.
    """
    g_min = fit["bounds"][0]
    legitimate = fit["legitimate_rate"] * HOUR
    packed = float("inf") if g_min <= 0 else n_topics * HOUR / g_min
    envelope_cap = min(packed, fit["vital_rate"] * HOUR + fit["vital_burst"])
    return envelope_cap - legitimate, baseline_capacity - legitimate


def _take(state, which, offset, rate, burst):
    tokens = state.vital_tokens if which == "vital" else state.alarm_tokens
    last = state.vital_last if which == "vital" else state.alarm_last
    if last is not None:
        tokens = min(float(burst), tokens + (offset - last) * rate)
    if tokens < 1:
        if which == "vital":
            state.vital_tokens = tokens
            state.vital_last = offset
        else:
            state.alarm_tokens = tokens
            state.alarm_last = offset
        return False
    tokens -= 1
    if which == "vital":
        state.vital_tokens = tokens
        state.vital_last = offset
    else:
        state.alarm_tokens = tokens
        state.alarm_last = offset
    return True


def _mark(days, day, bad):
    scored, violations = days.get(day, (0, 0))
    days[day] = (scored + 1, violations + int(bad))
