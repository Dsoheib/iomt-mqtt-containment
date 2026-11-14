"""Confirmation-window scorer. Section 11.14, 11.17 and 11.18c.

Imports the frozen miner and the hashed C1' file. It does not edit them.
The pilot is not a result. Offsets at or after 604800 are read only with
--confirmation, which passes the run_start origin explicitly.

  python3 envelope_confirm.py PILOT --origin ORIGIN --from-hour 0 --to-hour 25
  python3 envelope_confirm.py run7d-20261019 --confirmation --exclude LO:HI
"""

import sys
from pathlib import Path

import attacker_capacity as attack
import envelope_c1p as c1p
import envelope_mine as mine
import envelope_rules as rules

RUN_START = 299276.152731
WINDOW = (604800.0, 864000.0)
EXCLUDE = ((657105.0, 664538.0),)
PAST = 604800.0


def confirmation_parameters():
    return {
        "origin": RUN_START,
        "lo": WINDOW[0],
        "hi": WINDOW[1],
        "excludes": EXCLUDE,
    }


def decide(c1_ratio, c1p_ratio, c1_rate, c1p_rate):
    """Section 11.18c. Strictly lower excess, and V not up by more than 1e-4."""
    if None in (c1_ratio, c1p_ratio, c1_rate, c1p_rate):
        return "undefined"
    if not c1p_ratio < c1_ratio:
        return "worse"
    if c1p_rate <= c1_rate + 1e-4:
        return "better"
    return "mixed"


def apply_exclusions(events, disconnects, excludes):
    """Drop publishes inside an exclusion and mark the hole as an outage."""
    if not excludes:
        return events, disconnects
    punched = {}
    discs = {key: list(stamps) for key, stamps in disconnects.items()}
    for key, rows in events.items():
        kept = [row for row in rows if not _inside(row[0], excludes)]
        if kept:
            punched[key] = kept
        stamps = discs.setdefault(key, [])
        for lo, hi in excludes:
            if hi > lo:
                stamps.append(lo + (hi - lo) / 2.0)
        stamps.sort()
    return punched, discs


def _inside(offset, excludes):
    return any(lo <= offset < hi for lo, hi in excludes)


def _rate(scored, violations):
    if scored == 0:
        return None
    return violations / scored


def _tally(rows, spec):
    scored = violations = 0
    charged = []
    flags = []
    for offset, kind, catchup, reasons, gap, topic in rows:
        bad = bool(reasons)
        artefact = kind == "alarm" and rules.artefact_alarm(offset, spec["index"], spec)
        if kind == "alarm" and topic == spec["alarm"] and not catchup and not artefact:
            charged.append(offset)
        if artefact and not bad:
            continue
        scored += 1
        violations += int(bad)
        if bad:
            flags.append((offset, reasons, gap, topic))
    return {
        "scored": scored,
        "violations": violations,
        "rate": _rate(scored, violations),
        "charged": charged,
        "flags": flags,
    }


def _silence(events, disconnects, device, indices, threshold):
    """Notices are not flags. Declared blackouts are reported on their own.

    A gap that only crosses a disconnect or an excluded hole is catch-up.
    Catch-up is not a notice.
    """
    stalls = others = 0
    pattern = rules.TYPES[device]["topics"][0]
    for index in indices:
        topic = rules.expand(pattern, index)
        times = [
            offset
            for offset, kind, name, _qos in events.get((device, index), [])
            if kind == "vital" and name == topic
        ]
        discs = disconnects.get((device, index), [])
        previous = None
        for offset in times:
            if previous is not None and offset - previous > threshold:
                if rules.overlaps_blackout(previous, offset):
                    stalls += 1
                elif rules.spans_outage(previous, offset, discs):
                    pass
                else:
                    others += 1
            previous = offset
    return stalls, others


def _reason_counts(flags):
    counts = {}
    for _offset, reasons, _gap, _topic in flags:
        for reason in reasons:
            counts[reason] = counts.get(reason, 0) + 1
    return counts


def _score_c1(events, disconnects, device, fit, indices):
    hold = mine.score_type(events, disconnects, device, fit, indices)
    return {
        "scored": hold["scored"],
        "violations": hold["violations"],
        "rate": hold["rate"],
        "flags": [(row["offset"], row["reasons"], row["gap"], row["topic"]) for row in hold["details"]],
        "charged": hold["charged_alarms"],
    }


def _score_c1p(events, disconnects, device, fit, indices):
    scored = violations = 0
    charged_groups = []
    flags = []
    for index in indices:
        spec = mine._spec_for(device, index)
        rows = c1p.walk_client(
            events.get((device, index), []),
            spec,
            fit["bounds"],
            disconnects.get((device, index), []),
        )
        tally = _tally(rows, spec)
        scored += tally["scored"]
        violations += tally["violations"]
        charged_groups.append(tally["charged"])
        flags.extend(tally["flags"])
    return {
        "scored": scored,
        "violations": violations,
        "rate": _rate(scored, violations),
        "flags": flags,
        "charged": charged_groups,
    }


def _excess_ratio(excess, baseline):
    if excess is None or baseline is None or baseline <= 0:
        return None
    return excess / baseline


def evaluate_device(events, disconnects, device, fit, h1, indices, lo, hi, excludes):
    punched, discs = apply_exclusions(
        mine.slice_events(events, lo, hi), disconnects, excludes
    )
    c1 = _score_c1(punched, discs, device, fit, indices)
    prime = _score_c1p(punched, discs, device, fit, indices)
    window = attack.c1p_excess(device, fit, lo, hi, excludes)
    threshold = fit["bounds"][1]
    stalls, others = _silence(punched, discs, device, indices, threshold)
    c1_excess = None if h1 is None else h1["excess_envelope"]
    c1_ratio = None if h1 is None else h1["excess_ratio"]
    base = None if h1 is None else h1["excess_baseline"]
    prime_ratio = _excess_ratio(window["excess_per_hour"], base)
    return {
        "c1": c1,
        "c1p": prime,
        "c1_excess": c1_excess,
        "c1_ratio": c1_ratio,
        "c1p_excess": window["excess_per_hour"],
        "c1p_ratio": prime_ratio,
        "baseline_excess": base,
        "stretches": window["stretches"],
        "admitted_per_topic": window["admitted_per_topic"],
        "threshold": threshold,
        "stall_notices": stalls,
        "other_notices": others,
        "verdict": decide(c1_ratio, prime_ratio, c1["rate"], prime["rate"]),
        "curve": rules.allowance_curve(
            mine._spec_for(device, 0), prime["charged"], prime["scored"]
        ),
    }


def evaluate(events, disconnects, score_lo, score_hi, excludes, fit_hi):
    train = mine.slice_events(events, 0.0, fit_hi)
    found = {}
    for device in rules.TYPES:
        fit = mine.fit_type(train, disconnects, device)
        if fit is None:
            continue
        train_score = mine.score_type(train, disconnects, device, fit, mine.TRAIN)
        h1 = mine.h1_table(train, disconnects, device, fit, train_score["rate"])
        found[device] = {
            "fit": fit,
            "holdout": evaluate_device(
                events, disconnects, device, fit, h1, mine.HOLDOUT,
                score_lo, score_hi, excludes,
            ),
            "reported": evaluate_device(
                events, disconnects, device, fit, h1, mine.TRAIN,
                score_lo, score_hi, excludes,
            ),
        }
    return found


def load(archive, origin, end):
    logdir = mine.resolve_archive(Path(archive)) / "typical"
    if not (logdir / "recv.jsonl").exists():
        raise SystemExit(f"no typical/recv.jsonl under {archive}")
    return mine.load_stack(logdir, origin, 0.0, end)


def _flag_line(row):
    rate = "none" if row["rate"] is None else f"{row['rate']:.6e}"
    return f"held-out flags: {row['violations']} / {row['scored']} = {rate}"


def _capacity_line(excess, ratio, baseline):
    excess_text = "undefined" if excess is None else f"{excess:.4f}/h"
    ratio_text = "undefined" if ratio is None else f"{ratio:.6f}"
    base_text = "undefined" if baseline is None else f"{baseline:.4f}/h"
    return (
        f"excess-vital capacity: {excess_text} "
        f"(ratio {ratio_text}, baseline {base_text})"
    )


def format_report(archive, origin, lo, hi, excludes, result, confirmation):
    lines = []
    if confirmation:
        lines.append("confirmation window")
    else:
        lines.append("pilot, not a confirmation result")
    lines.append(f"archive {archive}")
    lines.append(f"origin {origin:.6f}")
    excl = ", ".join(f"[{a:.0f}, {b:.0f})" for a, b in excludes) or "none"
    lines.append(f"window [{lo:.0f}, {hi:.0f}) excluding {excl}")
    lines.append("clients 7-9 decide. clients 0-6 are reported and do not decide.")
    for device, row in result.items():
        hold = row["holdout"]
        lines.append(f"{device}")
        lines.append(f"  C1 {_flag_line(hold['c1'])}")
        lines.append(f"  C1 {_capacity_line(hold['c1_excess'], hold['c1_ratio'], hold['baseline_excess'])}")
        lines.append("  C1 silence notices during declared stalls: 0")
        lines.append("  C1 silence notices outside stalls: 0")
        lines.append("  C1 time until a silent device is noticed: never")
        lines.append(f"  C1' {_flag_line(hold['c1p'])}")
        lines.append(
            f"  C1' {_capacity_line(hold['c1p_excess'], hold['c1p_ratio'], hold['baseline_excess'])}"
        )
        lines.append(
            f"  C1' stretches {hold['stretches']}, "
            f"admitted per topic {hold['admitted_per_topic']}, slack {c1p.CYCLE_SLACK}"
        )
        lines.append(f"  C1' silence notices during declared stalls: {hold['stall_notices']}")
        lines.append(f"  C1' silence notices outside stalls: {hold['other_notices']}")
        lines.append(
            f"  C1' time until a silent device is noticed: {hold['threshold']:.3f} s"
        )
        counts = _reason_counts(hold["c1p"]["flags"])
        if counts:
            shown = ", ".join(f"{name} {counts[name]}" for name in sorted(counts))
            lines.append(f"  C1' flag reasons: {shown}")
        lines.append("  C1' alarm episodes, two decides:")
        for curve in hold["curve"]:
            lines.append(
                f"    {curve['episodes']} flags {curve['flags']} "
                f"capacity {curve['capacity']:.4f}/h"
            )
        lines.append(f"  verdict: {hold['verdict']}")
        reported = row["reported"]
        lines.append(
            f"  clients 0-6 C1 flags {reported['c1']['violations']} / {reported['c1']['scored']}"
        )
        lines.append(
            f"  clients 0-6 C1' flags {reported['c1p']['violations']} / {reported['c1p']['scored']}"
        )
    return "\n".join(lines)


def run(archive, origin, lo, hi, excludes, confirmation):
    if hi > PAST and not confirmation:
        raise SystemExit("refusing offsets at or after 604800 without --confirmation")
    fit_hi = mine.TRAIN_HI
    events, disconnects = load(archive, origin, max(fit_hi, hi))
    result = evaluate(events, disconnects, lo, hi, excludes, fit_hi)
    return format_report(archive, origin, lo, hi, excludes, result, confirmation)


def _argument(argv, name):
    if name not in argv:
        return None
    slot = argv.index(name)
    if slot + 1 >= len(argv):
        raise SystemExit(f"missing value for {name}")
    return argv[slot + 1]


def extra_excludes(argv):
    """Further [lo, hi) holes, as --exclude LO:HI. Repeatable.

    The confirmation run always keeps [657105, 664538). A later snapshot
    adds its own hour-either-side here, and that interval is written into
    the plan before the score.
    """
    found = []
    for slot, token in enumerate(argv):
        if token != "--exclude":
            continue
        if slot + 1 >= len(argv) or ":" not in argv[slot + 1]:
            raise SystemExit("--exclude needs LO:HI")
        left, right = argv[slot + 1].split(":", 1)
        lo, hi = float(left), float(right)
        if hi <= lo:
            raise SystemExit("--exclude needs LO < HI")
        found.append((lo, hi))
    return tuple(found)


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    archive = argv[1]
    confirmation = "--confirmation" in argv
    if "run7d" in archive and not confirmation:
        raise SystemExit("refusing the seven-day archive without --confirmation")
    if confirmation:
        params = confirmation_parameters()
        origin = params["origin"]
        lo, hi = params["lo"], params["hi"]
        excludes = params["excludes"] + extra_excludes(argv)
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
        excludes = extra_excludes(argv)
    print(run(archive, origin, lo, hi, excludes, confirmation))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
