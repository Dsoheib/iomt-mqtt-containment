"""H5 scorer. Section 11.23 as amended before any day-8 message is read.

Imports the frozen miner and envelope_c1p.py. It does not edit them.
An identity becomes suspect on 3 evidence events inside any 600 s, and
stays suspect. This log has no operator-clear event, so each identity
contributes at most one transition.

The miner keeps vitals and alarms only. A denied publish, subscribe or
will is not in those events, so this score does not count one. A
disconnect, a reconnect, a will, a silence notice, and an alarm beyond
the allowance are not evidence.

The pilot is not a result. Offsets at or after 604800 are read only
with --confirmation.

  python3 envelope_h5.py PILOT --origin ORIGIN --from-hour 0 --to-hour 25
  python3 envelope_h5.py run7d-20261019 --confirmation --exclude LO:HI
"""

import math
import sys
from pathlib import Path

import envelope_c1p as c1p
import envelope_confirm as confirm
import envelope_mine as mine
import envelope_rules as rules

K = 3
WINDOW_S = 600.0
DAY = 24 * rules.HOUR
SEEN = (0.0, 604800.0)
REFUTE_RATE = 0.1
ALL = range(10)
EVIDENCE = frozenset({
    "cycle",
    "gap below",
    "gap above",
    "order",
    "QoS",
    "unknown topic",
})
PROFILES = ("typical", "light", "degraded")


def is_evidence(reasons):
    """One publish is one event, however many of these reasons it carries."""
    return any(reason in EVIDENCE for reason in reasons)


def restriction_offset(times, k=K, window=WINDOW_S):
    """Offset of the event that completes k events inside some window.

    The identity then stays suspect. Later clusters are not new transitions.
    """
    ordered = sorted(times)
    if len(ordered) < k:
        return None
    span = k - 1
    for index in range(span, len(ordered)):
        if ordered[index] - ordered[index - span] <= window:
            return ordered[index]
    return None


def observed_seconds(lo, hi, excludes):
    """Calendar time in [lo, hi) after the unread holes are removed."""
    holes = []
    for left, right in excludes:
        start, end = max(lo, left), min(hi, right)
        if end > start:
            holes.append((start, end))
    holes.sort()
    merged = []
    for start, end in holes:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    span = hi - lo
    for start, end in merged:
        span -= end - start
    return max(0.0, span)


def _poisson_cdf(count, mean):
    """P(X <= count) for a Poisson mean. count >= 0."""
    if mean <= 0:
        return 1.0
    term = math.exp(-mean)
    total = term
    for index in range(1, count + 1):
        term *= mean / index
        total += term
        if total >= 1.0:
            return 1.0
    return total


def poisson_upper_mean(count):
    """One-sided 95% upper bound on a Poisson mean.

    Zero events gives -ln(0.05), the rule of three.
    """
    if count < 0:
        raise ValueError(count)
    low, high = 0.0, max(20.0, count + 8.0 * math.sqrt(count + 1.0) + 10.0)
    for _step in range(60):
        mid = (low + high) / 2.0
        if _poisson_cdf(count, mid) > 0.05:
            low = mid
        else:
            high = mid
    return high


def upper_rate(transitions, days):
    """95% upper bound on transitions per device-day."""
    if days is None or days <= 0:
        return None
    return poisson_upper_mean(transitions) / days


def verdict(transitions, days):
    """Zero holds only when the rule-of-three bound is below 1/10.

    A rate above 1/10 is refuted. Anything else is between: not refuted,
    and not shown. The old 1/100 hold is not used. A pool of about 26
    device-days cannot reach it, and zero events there do not exclude 1/10.
    """
    if days is None or days <= 0:
        return "undefined"
    bound = upper_rate(transitions, days)
    rate = transitions / days
    if transitions == 0 and bound is not None and bound < REFUTE_RATE:
        return "holds"
    if rate > REFUTE_RATE:
        return "refuted"
    return "between"


def evidence_times(events, disconnects, device, fit, index):
    spec = mine._spec_for(device, index)
    rows = c1p.walk_client(
        events.get((device, index), []),
        spec,
        fit["bounds"],
        disconnects.get((device, index), []),
    )
    return [
        offset
        for offset, _kind, _catchup, reasons, _gap, _topic in rows
        if is_evidence(reasons)
    ]


def score_clients(events, disconnects, device, fit, indices, lo, hi, excludes):
    punched, discs = confirm.apply_exclusions(
        mine.slice_events(events, lo, hi), disconnects, excludes
    )
    hits = []
    evidence_n = 0
    for index in indices:
        times = evidence_times(punched, discs, device, fit, index)
        evidence_n += len(times)
        hit = restriction_offset(times)
        if hit is not None:
            hits.append((index, hit))
    days = len(list(indices)) * observed_seconds(lo, hi, excludes) / DAY
    rate = None if days <= 0 else len(hits) / days
    return {
        "transitions": len(hits),
        "hits": hits,
        "evidence": evidence_n,
        "device_days": days,
        "rate": rate,
        "upper": upper_rate(len(hits), days),
        "verdict": verdict(len(hits), days),
    }


def _load_profile(archive, profile, origin, end):
    logdir = mine.resolve_archive(Path(archive)) / profile
    if not (logdir / "recv.jsonl").exists():
        return None
    return mine.load_stack(logdir, origin, 0.0, end)


def _fit_typical(archive, origin):
    loaded = _load_profile(archive, "typical", origin, mine.TRAIN_HI)
    if loaded is None:
        raise SystemExit(f"no typical/recv.jsonl under {archive}")
    events, disconnects = loaded
    train = mine.slice_events(events, 0.0, mine.TRAIN_HI)
    found = {}
    for device in rules.TYPES:
        fit = mine.fit_type(train, disconnects, device)
        if fit is not None:
            found[device] = fit
    return found


def evaluate(archive, origin, lo, hi, excludes):
    """Typical clients 0-9, all three types, are the pool that decides.

    Clients 7-9 are scored on their own and reported. They do not decide.
    """
    fits = _fit_typical(archive, origin)
    rows = []
    for profile in PROFILES:
        loaded = _load_profile(archive, profile, origin, max(mine.TRAIN_HI, hi))
        if loaded is None:
            continue
        events, disconnects = loaded
        for device, fit in fits.items():
            rows.append({
                "profile": profile,
                "device": device,
                "pool": score_clients(
                    events, disconnects, device, fit, ALL, lo, hi, excludes
                ),
                "holdout": score_clients(
                    events, disconnects, device, fit, mine.HOLDOUT, lo, hi, excludes
                ),
            })
    return rows


def _rate_text(row):
    if row["rate"] is None:
        return "undefined"
    upper = "undefined" if row["upper"] is None else f"{row['upper']:.6f}"
    rule3 = None if row["device_days"] <= 0 else poisson_upper_mean(0) / row["device_days"]
    rule3_text = "undefined" if rule3 is None else f"{rule3:.6f}"
    name = "rule of three" if row["transitions"] == 0 else "Poisson 95% upper"
    return (
        f"{row['transitions']} / {row['device_days']:.4f} device-days = {row['rate']:.6e}; "
        f"95% upper {upper} per device-day ({name}); "
        f"rule of three {rule3_text}"
    )


def format_report(archive, origin, lo, hi, excludes, rows, confirmation, seen_rows):
    lines = []
    if confirmation:
        lines.append("confirmation window")
    else:
        lines.append("pilot, not an H5 result")
    lines.append(f"archive {archive}")
    lines.append(f"origin {origin:.6f}")
    excl = ", ".join(f"[{a:.0f}, {b:.0f})" for a, b in excludes) or "none"
    lines.append(f"window [{lo:.0f}, {hi:.0f}) excluding {excl}")
    lines.append(f"rule k={K} within {WINDOW_S:.0f} s. Alarms and silence do not count.")
    lines.append("typical clients 0-9, all three types, decide. Clients 7-9 are reported.")
    pooled_hits = 0
    pooled_days = 0.0
    for row in rows:
        if row["profile"] != "typical":
            continue
        pooled_hits += row["pool"]["transitions"]
        pooled_days += row["pool"]["device_days"]
    pooled = {
        "transitions": pooled_hits,
        "device_days": pooled_days,
        "rate": None if pooled_days <= 0 else pooled_hits / pooled_days,
        "upper": upper_rate(pooled_hits, pooled_days),
    }
    lines.append(f"decides: typical clients 0-9, {_rate_text(pooled)}, {verdict(pooled_hits, pooled_days)}")
    for row in rows:
        mark = "in the deciding pool" if row["profile"] == "typical" else "reported"
        lines.append(f"{row['profile']} {row['device']} ({mark})")
        lines.append(f"  clients 0-9 {_rate_text(row['pool'])} {row['pool']['verdict']}")
        lines.append(f"  clients 0-9 evidence events {row['pool']['evidence']}")
        lines.append(
            f"  clients 7-9 {_rate_text(row['holdout'])} {row['holdout']['verdict']} reported, not the decision"
        )
    if seen_rows:
        lines.append("seven-day window, already seen, does not decide")
        for row in seen_rows:
            if row["profile"] != "typical":
                continue
            lines.append(
                f"  {row['device']} clients 0-9 {_rate_text(row['pool'])} {row['pool']['verdict']}"
            )
            lines.append(
                f"  {row['device']} clients 7-9 {_rate_text(row['holdout'])} reported, not the decision"
            )
    return "\n".join(lines)


def run(archive, origin, lo, hi, excludes, confirmation):
    if hi > confirm.PAST and not confirmation:
        raise SystemExit("refusing offsets at or after 604800 without --confirmation")
    rows = evaluate(archive, origin, lo, hi, excludes)
    seen = []
    if confirmation:
        seen = evaluate(archive, origin, SEEN[0], SEEN[1], ())
    return format_report(archive, origin, lo, hi, excludes, rows, confirmation, seen)


def _argument(argv, name):
    if name not in argv:
        return None
    slot = argv.index(name)
    if slot + 1 >= len(argv):
        raise SystemExit(f"missing value for {name}")
    return argv[slot + 1]


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    archive = argv[1]
    confirmation = "--confirmation" in argv
    if "run7d" in archive and not confirmation:
        raise SystemExit("refusing the seven-day archive without --confirmation")
    if confirmation:
        params = confirm.confirmation_parameters()
        origin = params["origin"]
        lo, hi = params["lo"], params["hi"]
        excludes = params["excludes"] + confirm.extra_excludes(argv)
    else:
        origin_text = _argument(argv, "--origin")
        start_text = _argument(argv, "--from-hour")
        end_text = _argument(argv, "--to-hour")
        if origin_text is None or start_text is None or end_text is None:
            print(__doc__.strip())
            return 2
        origin = float(origin_text)
        lo = float(start_text) * rules.HOUR
        hi = float(end_text) * rules.HOUR
        excludes = confirm.extra_excludes(argv)
    print(run(archive, origin, lo, hi, excludes, confirmation))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
