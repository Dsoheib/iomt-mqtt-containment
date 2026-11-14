"""Mine one envelope per device type and score the hold-out.

Implements analysis-plan-20261020.txt section 11, including 11.9.
The pilot run debugs this program. It does not change the plan, and its
violation rate is not H2.

  python3 envelope_mine.py ARCHIVE --from-hour 0 --to-hour 25
  python3 envelope_mine.py ARCHIVE --from-hour 0 --to-hour 168

ARCHIVE is the directory that contains typical/, or a parent of it.
A parent is accepted when it has exactly one logs-archive-* child with
typical/ (the pilot tarball), or, if it has none, a logs/ child with
typical/ (the seven-day archive). The seven-day command is:

  python3 envelope_mine.py run7d-20261019 --from-hour 0 --to-hour 168

The pilot origin is the first loss-100% mono in typical/netem-cardiac.log
minus 120 s. Pass --mono-origin only to override that. A folder with no
typical/recv.jsonl exits before any score.
The seven-day split is internal: train [0, 345600), unused [345600, 388800),
test [388800, 604800). H2 is V_both. The pilot has no test window.
"""

import json
import sys
from pathlib import Path

import envelope_rules as rules

TRAIN = range(0, 7)
HOLDOUT = range(7, 10)
TRAIN_HI = 345600.0
TEST_LO = 388800.0
TEST_HI = 604800.0


def iter_jsonl(path):
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def load_stack(logdir, origin, start, end):
    events = {}
    path = logdir / "recv.jsonl"
    if not path.exists():
        return {}, {}
    for row in iter_jsonl(path):
        body = row.get("payload")
        if not isinstance(body, dict) or row.get("recv_mono") is None:
            continue
        kind = body.get("kind")
        client = body.get("client_id")
        if kind not in ("vital", "alarm") or not client or "-" not in client:
            continue
        offset = float(row["recv_mono"]) - origin
        if offset < start or offset >= end:
            continue
        device, index = client.rsplit("-", 1)
        if device not in rules.TYPES:
            continue
        key = (device, int(index))
        events.setdefault(key, []).append((offset, kind, row.get("topic"), int(row.get("qos", -1))))
    disconnects = {}
    for device in rules.TYPES:
        for index in range(10):
            client_log = logdir / f"{device}-{index}.jsonl"
            if not client_log.exists():
                continue
            stamps = []
            for row in iter_jsonl(client_log):
                if row.get("event") == "disconnect" and row.get("mono") is not None:
                    stamps.append(float(row["mono"]) - origin)
            if stamps:
                disconnects[(device, index)] = sorted(stamps)
    for key in events:
        events[key].sort()
    return events, disconnects


def _spec_for(device, index):
    spec = dict(rules.TYPES[device])
    spec["index"] = index
    spec["topics"] = tuple(rules.expand(topic, index) for topic in spec["topics"])
    spec["alarm"] = rules.expand(spec["alarm"], index)
    return spec


def _first_times(events, device, index):
    topic = _spec_for(device, index)["topics"][0]
    return [offset for offset, kind, name, _qos in events.get((device, index), []) if kind == "vital" and name == topic]


def _prepared(device, index, bounds):
    spec = _spec_for(device, index)
    spec["_vital_rate"] = 1e9
    spec["_vital_burst"] = 1e9
    spec["_alarm_rate"] = 1e9
    spec["_alarm_burst"] = 1e9
    spec["_bounds"] = bounds
    return spec


def _legit_rows(events, device, index, bounds, disconnects):
    """Vitals outside blackout and catch-up, and alarms that are not the artefact."""
    spec = _prepared(device, index, bounds)
    vitals = []
    alarms = []
    for offset, kind, catchup, _reasons, _gap, _topic in rules.walk_client(
        events.get((device, index), []), spec, bounds, disconnects.get((device, index), [])
    ):
        if kind == "vital" and not catchup and not rules.in_blackout(offset):
            vitals.append(offset)
        elif kind == "alarm" and not rules.artefact_alarm(offset, index, spec):
            alarms.append(offset)
    return vitals, alarms


def fit_type(events, disconnects, device):
    spec = rules.TYPES[device]
    gaps = []
    for index in TRAIN:
        times = _first_times(events, device, index)
        discs = disconnects.get((device, index), [])
        gaps.extend(rules.clean_gaps(times, lambda left, right, discs=discs: any(left < stamp < right for stamp in discs)))
    if not gaps:
        return None
    mid = rules.median(gaps)
    bounds = rules.gap_bounds(gaps, spec["interval"], rules.MARGIN)
    window_counts = []
    vital_groups = []
    for index in TRAIN:
        vitals, _alarms = _legit_rows(events, device, index, bounds, disconnects)
        window_counts.append(rules.most_in_window(vitals, 10))
        vital_groups.append(vitals)
    vital_rate_median = len(spec["topics"]) / mid
    mean_gap = sum(gaps) / len(gaps)
    legitimate_rate = len(spec["topics"]) / mean_gap
    burst_10s = max(window_counts) if window_counts else 1
    if burst_10s < 1:
        burst_10s = 1
    # Section 11.11b. The 10 s window stays in the report and does not decide.
    deciding = rules.smallest_burst(vital_groups, legitimate_rate, 0.0)
    if deciding is None:
        deciding = rules.BURST_GRID[-1]
    alarm_rate, alarm_burst, alarm_capacity = rules.alarm_bucket(spec)
    return {
        "gaps": gaps,
        "median_gap": mid,
        "bounds": bounds,
        "vital_rate": legitimate_rate,
        "vital_rate_median": vital_rate_median,
        "legitimate_rate": legitimate_rate,
        "vital_burst": deciding,
        "vital_burst_10s": burst_10s,
        "alarm_rate": alarm_rate,
        "alarm_burst": alarm_burst,
        "alarm_capacity": alarm_capacity,
    }


def score_type(events, disconnects, device, fit, indices):
    units = []
    details = []
    charged = []
    scored = violations = 0
    for index in indices:
        spec = _spec_for(device, index)
        result = rules.score_client(
            events.get((device, index), []),
            spec,
            fit["bounds"],
            fit["vital_rate"],
            fit["vital_burst"],
            fit["alarm_rate"],
            fit["alarm_burst"],
            disconnects.get((device, index), []),
        )
        count, bad, days, found, alarms = result
        scored += count
        violations += bad
        charged.append(alarms)
        for day, pair in sorted(days.items()):
            units.append(pair)
        for offset, reasons, gap, topic in found:
            distance, which = rules.nearest_blackout(offset)
            details.append({
                "client": f"{device}-{index}",
                "offset": offset,
                "reasons": reasons,
                "gap": gap,
                "topic": topic,
                "blackout_distance": distance,
                "blackout": which,
            })
    rate = None if scored == 0 else violations / scored
    return {
        "scored": scored,
        "violations": violations,
        "rate": rate,
        "units": units,
        "details": details,
        "charged_alarms": charged,
    }


def margin_curve(events, disconnects, device, gaps):
    spec = rules.TYPES[device]
    rows = []
    for margin in rules.MARGINS:
        bounds = rules.gap_bounds(gaps, spec["interval"], margin)
        fit = {
            "bounds": bounds,
            "vital_rate": len(spec["topics"]) / rules.median(gaps),
            "vital_burst": 10**9,
            "alarm_rate": 10**9,
            "alarm_burst": 10**9,
        }
        scored = score_type(events, disconnects, device, fit, TRAIN)
        rows.append((margin, scored["rate"]))
    return rows


def _baseline_groups(events, disconnects, device, bounds):
    shared = []
    alarms = []
    vitals_only = []
    for index in TRAIN:
        vitals, alarm_times = _legit_rows(events, device, index, bounds, disconnects)
        shared.append(sorted(vitals + alarm_times))
        alarms.append(alarm_times)
        vitals_only.append(vitals)
    return shared, alarms, vitals_only


def h1_table(events, disconnects, device, fit, train_rate):
    fraction = 0.0 if train_rate is None else train_rate
    shared, alarms, _vitals_only = _baseline_groups(events, disconnects, device, fit["bounds"])
    matched = rules.matched_rate_limit(shared, fraction)
    if matched is None:
        return None
    capacity, rate, burst = matched
    n_topics = len(rules.TYPES[device]["topics"])
    env_excess, base_excess = rules.excess_vital(fit, capacity, n_topics)
    per_topic = rules.matched_rate_limit(alarms, fraction)
    per_ratio = None
    per_capacity = None
    if per_topic is not None and per_topic[0] > 0:
        per_capacity = per_topic[0]
        per_ratio = fit["alarm_capacity"] / per_capacity
    legitimate = fit["vital_rate"] * rules.HOUR
    previous = dict(fit)
    previous["vital_rate"] = fit.get("vital_rate_median", fit["vital_rate"])
    previous["vital_burst"] = fit.get("vital_burst_10s", fit["vital_burst"])
    previous_excess, _previous_base = rules.excess_vital(previous, capacity, n_topics)
    return {
        "rate": rate,
        "burst": burst,
        "capacity": capacity,
        "false_alarm": fit["alarm_capacity"] / capacity if capacity else None,
        "excess_envelope": env_excess,
        "excess_baseline": base_excess,
        "excess_ratio": None if base_excess <= 0 else env_excess / base_excess,
        "in_rhythm": (legitimate + fit["vital_burst"]) / capacity if capacity else None,
        "per_topic_false_alarm": per_ratio,
        "per_topic_capacity": per_capacity,
        "previous_excess": previous_excess,
        "previous_ratio": None if base_excess <= 0 else previous_excess / base_excess,
        "previous_burst": fit.get("vital_burst_10s", fit["vital_burst"]),
    }


def slice_events(events, lo, hi):
    """Publishes with offset in [lo, hi). The unused gap is in neither slice."""
    chosen = {}
    for key, rows in events.items():
        kept = [row for row in rows if lo <= row[0] < hi]
        if kept:
            chosen[key] = kept
    return chosen


def score_splits(events, disconnects, device, fit):
    """Section 3. V_client and the pilot hold-out share the train window."""
    train_events = slice_events(events, 0.0, TRAIN_HI)
    test_events = slice_events(events, TEST_LO, TEST_HI)
    v_client = score_type(train_events, disconnects, device, fit, HOLDOUT)
    return {
        "v_client": v_client,
        "v_time": score_type(test_events, disconnects, device, fit, TRAIN),
        "v_both": score_type(test_events, disconnects, device, fit, HOLDOUT),
        "holdout": v_client,
    }


def analyze(events, disconnects):
    """Fit on typical train clients 0-6 inside the train window."""
    found = {}
    train_events = slice_events(events, 0.0, TRAIN_HI)
    for device in rules.TYPES:
        fit = fit_type(train_events, disconnects, device)
        if fit is None:
            continue
        train = score_type(train_events, disconnects, device, fit, TRAIN)
        splits = score_splits(events, disconnects, device, fit)
        found[device] = {
            "fit": fit,
            "train": train,
            "curve": margin_curve(train_events, disconnects, device, fit["gaps"]),
            "h1": h1_table(train_events, disconnects, device, fit, train["rate"]),
            **splits,
        }
    return found


def format_report(stack, result, draws):
    lines = [f"stack {stack}"]
    for device, row in result.items():
        fit = row["fit"]
        low, high = fit["bounds"]
        lines.append(
            f"  {device}: train gaps {len(fit['gaps'])}, median {fit['median_gap']:.3f} s, "
            f"bounds at {rules.MARGIN:.2f} [{low:.3f}, {high:.3f}] s"
        )
        lines.append("  margin curve on training clients (gap rule only):")
        for margin, rate in row["curve"]:
            shown = "none" if rate is None else f"{rate:.6f}"
            lines.append(f"    {margin:.2f}  V {shown}")
        h1 = row["h1"]
        if h1 is None:
            lines.append("  H1: no training publishes")
        else:
            lines.append(
                f"  matched rate limit: r {h1['rate']:.4f}/s, burst {h1['burst']}, "
                f"capacity {h1['capacity']:.1f}/h"
            )
            lines.append(f"  H1 false alarm ratio {h1['false_alarm']:.4f} (delivered without a flag)")
            excess = "undefined" if h1["excess_ratio"] is None else f"{h1['excess_ratio']:.4f}"
            lines.append(
                f"  H1 excess vital ratio {excess} "
                f"(envelope burst {fit['vital_burst']}, envelope {h1['excess_envelope']:.1f}/h, "
                f"baseline {h1['excess_baseline']:.1f}/h, decides)"
            )
            previous = "undefined" if h1["previous_ratio"] is None else f"{h1['previous_ratio']:.4f}"
            lines.append(
                f"  previous 10 s excess vital ratio {previous} "
                f"(burst {h1['previous_burst']}, envelope {h1['previous_excess']:.1f}/h, not deciding)"
            )
            lines.append(f"  in-rhythm vital ratio {h1['in_rhythm']:.4f} (reported beside H1)")
            if h1["per_topic_false_alarm"] is None:
                lines.append("  per-topic alarm baseline: no training alarms to tune")
            else:
                lines.append(
                    f"  per-topic alarm ratio {h1['per_topic_false_alarm']:.4f} "
                    f"(capacity {h1['per_topic_capacity']:.1f}/h, not the H1 bar)"
                )
            lines.append("  actuation: closed by the ACL")
            lines.append("  disclosure: closed by the ACL")
            static = rules.static_abac_capacity()
            lines.append(
                f"  static ABAC: {rules.STATIC_RATE:.0f}/s, burst {rules.STATIC_BURST}, "
                f"any devices.env topic, any QoS, capacity {static:.0f}/h"
            )
            lines.append(
                f"  Zhang: same permits, capacity {rules.zhang_capacity():.0f}/h "
                f"(detector does not change permit or deny)"
            )
            lines.append(
                f"  false-alarm capacity / static row {fit['alarm_capacity'] / static:.6f} (not the H1 bar)"
            )
        lines.extend(training_lines(row["train"], fit["bounds"]))
        lines.extend(format_slice(
            "V_client clients 7-9 in [0, 345600)", row["v_client"], fit["bounds"], draws, device, True
        ))
        lines.extend(format_slice(
            "V_time clients 0-6 in [388800, 604800)", row["v_time"], fit["bounds"], draws, device, True
        ))
        lines.extend(format_slice(
            "V_both clients 7-9 in [388800, 604800)  H2", row["v_both"], fit["bounds"], draws, device, True
        ))
    return "\n".join(lines)


def reason_summary(details):
    counts = {name: 0 for name in rules.REASONS}
    for row in details:
        for reason in row["reasons"]:
            counts[reason] = counts.get(reason, 0) + 1
    return ", ".join(f"{name} {counts.get(name, 0)}" for name in rules.REASONS)


def training_lines(train, bounds):
    lines = [f"  training violations {train['violations']}"]
    lines.append(f"  training by reason: {reason_summary(train['details'])}")
    others = [row for row in train["details"] if row["reasons"] != ("flagged alarm",)]
    if train["violations"] and not others:
        lines.append("  training violations are all flagged alarms")
    for row in others:
        lines.append("  " + violation_text(row, bounds))
    return lines


def allowance_lines(device, hold):
    rows = rules.allowance_curve(rules.TYPES[device], hold["charged_alarms"], hold["scored"])
    lines = ["  allowance curve (exploratory, does not decide H1 or H2):"]
    for row in rows:
        rate = "none" if row["rate"] is None else f"{row['rate']:.6f}"
        lines.append(
            f"    {row['episodes']} episode: flags {row['flags']}, rate {rate}, "
            f"unflagged capacity {row['capacity']:.1f}/h"
        )
    return lines


def format_slice(title, hold, bounds, draws, device, list_each):
    rate = "none" if hold["rate"] is None else f"{hold['rate']:.6f}"
    lines = [f"  {title}: {hold['violations']} / {hold['scored']} = {rate}"]
    if hold["scored"] == 0:
        return lines
    lines.append(flagged_alarm_line(hold))
    interval = rules.bootstrap_rate(hold["units"], draws=draws)
    if interval is not None:
        lines.append(f"  95% interval: [{interval[0]:.6f}, {interval[1]:.6f}]")
    lines.append(f"  by reason: {reason_summary(hold['details'])}")
    if list_each:
        low, high = bounds
        for row in hold["details"]:
            lines.append("  " + violation_text(row, (low, high)))
    lines.extend(allowance_lines(device, hold))
    return lines


def violation_text(row, bounds):
    low, high = bounds
    gap = ""
    if row["gap"] is not None:
        gap = f", gap {row['gap']:.3f} s bounds [{low:.3f}, {high:.3f}]"
    topic = row["topic"] or ""
    return (
        f"{row['client']} at {row['offset']:.3f} s topic {topic}: "
        f"{'+'.join(row['reasons'])}{gap}; "
        f"nearest {row['blackout']} blackout {row['blackout_distance']:.1f} s"
    )


def flagged_alarm_line(hold):
    details = hold.get("details") or []
    flagged = sum(1 for row in details if "flagged alarm" in row["reasons"])
    scored = hold["scored"]
    rate = "none" if not scored else f"{flagged / scored:.6f}"
    return f"  flagged alarms {flagged} / {scored} = {rate}"


def resolve_archive(archive):
    """Find the directory that contains typical/.

    Three layouts, in this order: the path itself; exactly one
    logs-archive-* child (the pilot tarball); a logs/ child (the
    seven-day archive). A logs-archive child wins when both exist, so a
    capture tree that still has old archives is not read as the live logs.
    """
    archive = Path(archive)
    if (archive / "typical").is_dir():
        return archive
    inner = [p for p in archive.glob("logs-archive-*") if (p / "typical").is_dir()]
    if len(inner) == 1:
        return inner[0]
    logs = archive / "logs"
    if (logs / "typical").is_dir():
        return logs
    return archive


def run(archive, origin, start, end, draws):
    archive = resolve_archive(archive)
    lines = []
    mine = None
    for stack in ("typical", "light", "degraded"):
        logdir = archive / stack
        if not (logdir / "recv.jsonl").exists():
            continue
        events, disconnects = load_stack(logdir, origin, start, end)
        if stack == "typical":
            fitted = analyze(events, disconnects)
            lines.append(format_report(stack, fitted, draws))
            mine = fitted
        elif mine is None:
            lines.append(f"stack {stack}: no typical envelope to apply")
        else:
            lines.append(_score_with(stack, events, disconnects, mine, draws))
    if not lines:
        return "no recv.jsonl under that archive"
    return "\n".join(lines)


def _score_with(stack, events, disconnects, mine, draws):
    """Apply the typical envelopes. Light and degraded are the grid, not a refit."""
    lines = [f"stack {stack} scored with the typical envelopes"]
    for device, row in mine.items():
        splits = score_splits(events, disconnects, device, row["fit"])
        lines.append(f"  {device}")
        for title, key in (
            ("V_client clients 7-9 in [0, 345600)", "v_client"),
            ("V_time clients 0-6 in [388800, 604800)", "v_time"),
            ("V_both clients 7-9 in [388800, 604800)  H2", "v_both"),
        ):
            lines.extend(format_slice(title, splits[key], row["fit"]["bounds"], draws, device, True))
    return "\n".join(lines)


def origin_from_netem(archive):
    """First 100% loss in the cardiac netem log, minus the 120 s short-stall offset."""
    path = resolve_archive(archive) / "typical" / "netem-cardiac.log"
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        args = row.get("args") or []
        if list(args)[:2] == ["loss", "100%"] and row.get("mono") is not None:
            return float(row["mono"]) - rules.SHORT_AT
    return None


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    archive = argv[1]
    origin = None
    start, end = 0.0, TEST_HI
    draws = rules.BOOTSTRAP_DRAWS
    args = argv[2:]
    i = 0
    while i < len(args):
        if args[i] == "--mono-origin":
            origin = float(args[i + 1])
            i += 2
        elif args[i] == "--from-hour":
            start = float(args[i + 1]) * rules.HOUR
            i += 2
        elif args[i] == "--to-hour":
            end = float(args[i + 1]) * rules.HOUR
            i += 2
        elif args[i] == "--draws":
            draws = int(args[i + 1])
            i += 2
        else:
            print(f"unknown argument {args[i]}")
            return 2
    resolved = resolve_archive(archive)
    recv = resolved / "typical" / "recv.jsonl"
    netem = resolved / "typical" / "netem-cardiac.log"
    if not recv.is_file() or not netem.is_file():
        print(f"archive resolved to {resolved}")
        print("no typical/recv.jsonl or typical/netem-cardiac.log; not scoring")
        return 2
    print(f"archive {resolved}")
    if origin is None:
        origin = origin_from_netem(archive)
        if origin is None:
            print("no loss 100% in typical/netem-cardiac.log; pass --mono-origin")
            return 2
        print(f"mono origin {origin:.6f} = first loss 100% minus 120 s")
    print(run(archive, origin, start, end, draws))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
