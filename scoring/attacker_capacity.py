"""Capacities for an attacker who knows the rule and holds one device credential.

This file is not part of the frozen miner. It imports the rules and does not
edit them. It opens no log and no capture archive. Pass the fit the miner
already printed: bounds, vital_rate, vital_burst, legitimate_rate, and the
matched baseline capacity r*3600+b.

The counts are a vector. They are not clinical harm. Actuation and
disclosure are closed by the device ACL: the credential publishes only its
own vital topics and its own alarm topic.
"""

import math

import envelope_c1p as c1p
import envelope_rules as rules


def allowance_capacities(device):
    """Unflagged false alarms per hour for a burst of 1, 2, 3, 4 episodes.

    The capacity column of the allowance curve. Flag counts need a log and
    stay in the miner. The implemented rule is one episode.
    """
    spec = rules.TYPES[device]
    rate = spec["episode_n"] / (24 * rules.HOUR) + 1 / spec["isolated_mean"]
    return [
        {"episodes": k, "unflagged_per_hour": rate * rules.HOUR + k * spec["episode_n"]}
        for k in (1, 2, 3, 4)
    ]


def vector(device, fit, baseline_capacity):
    """Per-class residual action per hour. fit is a dict of miner numbers."""
    if not isinstance(fit, dict):
        raise TypeError("fit is the miner's numbers, not a log path")
    spec = rules.TYPES[device]
    n_topics = len(spec["topics"])
    _rate, _burst, alarm_cap = rules.alarm_bucket(spec)
    env_excess, base_excess = rules.excess_vital(fit, baseline_capacity, n_topics)
    static = rules.static_abac_capacity()
    return {
        "false_alarm_unflagged_per_hour": alarm_cap,
        "false_alarm_ratio": None if baseline_capacity <= 0 else alarm_cap / baseline_capacity,
        "excess_vital_envelope": env_excess,
        "excess_vital_baseline": base_excess,
        "excess_vital_ratio": None if base_excess <= 0 else env_excess / base_excess,
        "actuation_per_hour": 0,
        "disclosure_per_hour": 0,
        "actuation": "closed by the ACL",
        "disclosure": "closed by the ACL",
        "static_per_hour": static,
        "zhang_per_hour": rules.zhang_capacity(),
        "allowance": allowance_capacities(device),
    }


def _blackout_holes(lo, hi):
    holes = []
    periods = (
        (rules.SHORT_AT, rules.SHORT_EVERY, rules.SHORT_SPAN),
        (rules.LONG_AT, rules.LONG_EVERY, rules.LONG_SPAN),
    )
    for at, every, span in periods:
        if hi <= at:
            continue
        k = 0 if lo <= at else max(0, int((lo - at) // every) - 1)
        while True:
            start = at + k * every
            if start >= hi:
                break
            end = start + span
            if end > lo and start < hi:
                holes.append((max(start, lo), min(end, hi)))
            k += 1
    return holes


def _merge(holes):
    chosen = [(a, b) for a, b in holes if b > a]
    chosen.sort()
    merged = []
    for start, end in chosen:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def clean_lengths(lo, hi, excludes=()):
    """Lengths of anchored stretches in [lo, hi).

    A declared blackout or an excluded snapshot interval ends a stretch.
    The next charged vital starts another. The slack is per stretch.
    """
    if hi <= lo:
        return []
    holes = _blackout_holes(lo, hi)
    for start, end in excludes:
        left, right = max(start, lo), min(end, hi)
        if right > left:
            holes.append((left, right))
    lengths = []
    cursor = lo
    for start, end in _merge(holes):
        if start > cursor:
            lengths.append(start - cursor)
        cursor = max(cursor, end)
    if cursor < hi:
        lengths.append(hi - cursor)
    return lengths


def admitted_per_topic(interval, lengths, slack=None):
    """Unflagged vitals of one topic. floor(length/T)+slack on each stretch.

    The last instant of a half-open stretch is not a second sample at the
    boundary, so the floor is taken just inside the length.
    """
    if slack is None:
        slack = c1p.CYCLE_SLACK
    total = 0
    for length in lengths:
        if length <= 0 or interval <= 0:
            continue
        total += math.floor((length - 1e-12) / interval) + slack
    return total


def c1p_alarm_capacity(device):
    """Unflagged alarms per hour. Two episodes. The rate is the declared mean."""
    spec = rules.TYPES[device]
    rate = spec["episode_n"] / (24 * rules.HOUR) + 1 / spec["isolated_mean"]
    return rate * rules.HOUR + 2 * spec["episode_n"]


def c1p_excess(device, fit, lo, hi, excludes=()):
    """Vital publishes per hour above the legitimate mean.

    The hourly figure is the declared rate plus the slack of 2 per topic
    spread across the anchored stretches of this window. A longer stretch
    does not grant the slack again.
    """
    if not isinstance(fit, dict):
        raise TypeError("fit is the miner's numbers, not a log path")
    spec = rules.TYPES[device]
    lengths = clean_lengths(lo, hi, excludes)
    connected = sum(lengths)
    per_topic = admitted_per_topic(spec["interval"], lengths)
    n_topics = len(spec["topics"])
    legitimate = fit["legitimate_rate"] * rules.HOUR
    per_hour = None if connected <= 0 else n_topics * per_topic / connected * rules.HOUR
    excess = None if per_hour is None else per_hour - legitimate
    return {
        "stretches": len(lengths),
        "connected_s": connected,
        "admitted_per_topic": per_topic,
        "per_hour": per_hour,
        "legitimate_per_hour": legitimate,
        "excess_per_hour": excess,
        "slack_per_topic_per_stretch": c1p.CYCLE_SLACK,
    }


def c1p_vector(device, fit, baseline_capacity, lo, hi, excludes=()):
    """C1′ residual action. The C1 vector is unchanged."""
    if not isinstance(fit, dict):
        raise TypeError("fit is the miner's numbers, not a log path")
    excess = c1p_excess(device, fit, lo, hi, excludes)
    base_excess = baseline_capacity - excess["legitimate_per_hour"]
    alarm_cap = c1p_alarm_capacity(device)
    env_excess = excess["excess_per_hour"]
    return {
        "false_alarm_unflagged_per_hour": alarm_cap,
        "false_alarm_ratio": None if baseline_capacity <= 0 else alarm_cap / baseline_capacity,
        "excess_vital_envelope": env_excess,
        "excess_vital_baseline": base_excess,
        "excess_vital_ratio": None if base_excess <= 0 or env_excess is None else env_excess / base_excess,
        "admitted_per_topic": excess["admitted_per_topic"],
        "stretches": excess["stretches"],
        "slack_per_topic_per_stretch": excess["slack_per_topic_per_stretch"],
        "actuation_per_hour": 0,
        "disclosure_per_hour": 0,
        "actuation": "closed by the ACL",
        "disclosure": "closed by the ACL",
        "static_per_hour": rules.static_abac_capacity(),
        "zhang_per_hour": rules.zhang_capacity(),
        "allowance": allowance_capacities(device),
        "alarm_episodes": 2,
    }


# Section 11.23e. These functions open no log.
# k and W are the escalation rule. Admitted vitals are not evidence.
# A silence notice and an alarm are not evidence. Becoming suspect does
# not refuse a later floor publish. It does refuse a command read when
# the source or the receiver is suspect.

EVIDENCE_K = 3
EVIDENCE_WINDOW_S = 600.0


def evidence_budget_per_hour(kept=None):
    """How many evidence events per hour stay inside the rule.

    kept is the most events allowed in any window. The hugger uses k - 1.
    """
    if kept is None:
        kept = EVIDENCE_K - 1
    if EVIDENCE_WINDOW_S <= 0:
        return None
    return kept * rules.HOUR / EVIDENCE_WINDOW_S


def catchup_budget(outage, interval):
    """Cycles of catch-up after a reconnect: ceil(outage / T) + 1.

    A non-positive outage grants one cycle. This is the plugin rule.
    Gap and cycle evidence stay silent for that many cycles.
    """
    if interval <= 0 or outage <= 0:
        return 1
    whole = int(outage / interval)
    if whole * interval < outage:
        whole += 1
    return whole + 1


def catchup_abuser(device, outage):
    """Upper bound on in-order publishes gained by reconnecting.

    No log is read. The first reconnect in a 600 s window is not evidence.
    Each later one is one evidence event and opens a new budget. Inside the
    budget, gap and cycle are silent. The span publish clears the cycle
    anchors, and they stay clear until catch-up ends. An in-bounds gap ends
    catch-up with no gap flag, and the new stretch then admits CYCLE_SLACK
    publishes per topic before the next one is a cycle flag. Those slack
    publishes are on top of the catch-up cycles.

    A reconnect more than 600 s after the previous one is free, so at most
    one free reconnect per window. The hugger can also spend k - 1 evidence
    events on further reconnects and stay short of suspicion.
    """
    spec = rules.TYPES[device]
    n_topics = len(spec["topics"])
    budget = catchup_budget(outage, spec["interval"])
    per_window = 1 + (EVIDENCE_K - 1)
    catchup_publishes = budget * n_topics
    slack_publishes = c1p.CYCLE_SLACK * n_topics
    per_reconnect = catchup_publishes + slack_publishes
    free_per_hour = rules.HOUR / EVIDENCE_WINDOW_S
    hugger_per_hour = per_window * free_per_hour
    return {
        "outage_s": outage,
        "budget_cycles": budget,
        "slack_per_topic": c1p.CYCLE_SLACK,
        "reconnects_per_window": per_window,
        "evidence_events": EVIDENCE_K - 1,
        "becomes_suspect": False,
        "catchup_publishes_per_reconnect": catchup_publishes,
        "slack_publishes_per_reconnect": slack_publishes,
        "publishes_per_reconnect": per_reconnect,
        "free_reconnects_per_hour": free_per_hour,
        "free_publishes_per_hour": per_reconnect * free_per_hour,
        "hugger_reconnects_per_hour": hugger_per_hour,
        "hugger_publishes_per_hour": per_reconnect * hugger_per_hour,
        "floor_refused": False,
        "actuation_per_hour": 0,
        "disclosure_per_hour": 0,
    }


def escalation(device, fit, lo, hi, excludes=()):
    """Residual action for the attackers. No log is read.

    The hugger never becomes suspect. The allowance abuser spends no
    evidence, because an alarm is not evidence. The flooder becomes
    suspect at the third evidence event. Floor publishes are still
    delivered after that. A command read is not.
    """
    if not isinstance(fit, dict):
        raise TypeError("fit is the miner's numbers, not a log path")
    admitted = c1p_excess(device, fit, lo, hi, excludes)
    alarms = c1p_alarm_capacity(device)
    budget = evidence_budget_per_hour()
    return {
        "hugger": {
            "evidence_per_hour": budget,
            "becomes_suspect": False,
            "admitted_per_topic": admitted["admitted_per_topic"],
            "admitted_vitals_per_hour": admitted["per_hour"],
            "unflagged_alarms_per_hour": alarms,
            "floor_refused": False,
            "actuation_per_hour": 0,
            "disclosure_per_hour": 0,
        },
        "allowance": {
            "unflagged_alarms_per_hour": alarms,
            "alarms_are_evidence": False,
            "becomes_suspect": False,
            "floor_refused": False,
            "actuation_per_hour": 0,
            "disclosure_per_hour": 0,
        },
        "flood": {
            "evidence_until_suspect": EVIDENCE_K,
            "becomes_suspect": True,
            "floor_after_suspect": "delivered",
            "command_read_after_suspect": "denied",
            "actuation_per_hour": 0,
            "disclosure_per_hour": 0,
        },
        # A vanishing outage is the largest surplus: the budget is still 2.
        "catchup": catchup_abuser(device, outage=1e-3),
    }
