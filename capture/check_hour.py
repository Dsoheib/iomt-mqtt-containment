"""Read the capture so far and print what passed.

The check fails only when the recorded data is damaged: a missing QoS 1 or
QoS 2 message sent while the logger was still writing, a disconnect that
never reconnects, a blackout that was not the one declared, or a logger
that has stopped. Stall reasons, will times and self-closes are counted
and printed. They are findings, not failures.

Logs are read one line at a time. Scheduled blackouts are excluded from
the gap numbers, so this can be run at any time after 60 minutes.
mosquitto.log is owned by the broker account; the timeout count is
printed, and needs sudo to be readable.
"""

import json
import statistics
import time
from pathlib import Path

import clock

ROOT = Path(__file__).resolve().parent
STACKS = ("typical", "light", "degraded")
DEVICES = ("cardiac", "dispenser", "air")
TYPE_CODE = {"cardiac": 0, "dispenser": 1, "air": 2}
FAILS = []
SEEDS = {stack: {} for stack in STACKS}


def fail(msg):
    if len(FAILS) < 40:
        print("FAIL", msg)
    elif len(FAILS) == 40:
        print("FAIL further failures omitted")
    FAILS.append(msg)


def iter_jsonl(path):
    if not path.exists():
        fail(f"missing {path}")
        return
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


SHORT_AT = 120
SHORT_EVERY = 3 * 3600
SHORT_SPAN = 60
LONG_AT = 15 * 60
LONG_EVERY = 12 * 3600
LONG_SPAN = 160
QOS0_SPAN = 80


def periodic(rel, at, every, span):
    if rel < at:
        return False
    return (rel - at) % every <= span


USE_MONO = False


def when(event):
    if USE_MONO and event.get("recv_mono") is not None:
        return float(event["recv_mono"])
    if USE_MONO and event.get("mono") is not None:
        return float(event["mono"])
    if "recv_ts" in event and "ts" not in event:
        return float(event["recv_ts"])
    return float(event["ts"])


def nearest_blackout(rel):
    best = None
    for name, at, every, length in (
        ("short", SHORT_AT, SHORT_EVERY, 20),
        ("long", LONG_AT, LONG_EVERY, 70),
    ):
        if rel < at - 120:
            continue
        k = round((rel - at) / every)
        if k < 0:
            continue
        scheduled = at + k * every
        dist = abs(rel - scheduled)
        if best is None or dist < best[0]:
            best = (dist, name, length, scheduled)
    if best is None or best[0] > 120:
        return None
    return best[1], best[2], best[3]


def check_blackouts(stack, origin):
    for device in DEVICES:
        path = ROOT / "logs" / stack / f"netem-{device}.log"
        rows = []
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as err:
            fail(f"{stack} {device} netem log unreadable ({err})")
            continue
        for line in text.splitlines():
            if not line.startswith("{"):
                continue
            row = json.loads(line)
            if row.get("event") == "netem":
                rows.append(row)
        for i, row in enumerate(rows):
            if (row.get("args") or [])[:2] != ["loss", "100%"]:
                continue
            if row.get("mono") is None:
                fail(f"{stack} {device} netem loss has no monotonic time")
                continue
            rel = float(row["mono"]) - origin
            declared = nearest_blackout(rel)
            if declared is None:
                fail(f"{stack} {device} loss at {rel:.1f}s matches no declared blackout")
                continue
            name, length, scheduled = declared
            if abs(rel - scheduled) > 1:
                fail(f"{stack} {device} {name} blackout started at {rel:.1f}s, declared {scheduled:.0f}s")
            if i + 1 >= len(rows):
                continue
            nxt = rows[i + 1]
            if nxt.get("mono") is None:
                fail(f"{stack} {device} netem restore has no monotonic time")
                continue
            dur = float(nxt["mono"]) - float(row["mono"])
            if abs(dur - length) > 1:
                fail(f"{stack} {device} {name} blackout lasted {dur:.1f}s, declared {length:.0f}s")


def blackout(ts, start):
    rel = ts - start
    return periodic(rel, SHORT_AT, SHORT_EVERY, SHORT_SPAN) or periodic(
        rel, LONG_AT, LONG_EVERY, LONG_SPAN
    )


def qos0_hole(rel):
    return periodic(rel, LONG_AT, LONG_EVERY, QOS0_SPAN)


CLIENT_KEEPALIVE = "Keep alive timeout"
BROKER_CLOSED = "Unspecified error"


def collapse_disconnects(pairs):
    """paho records one keepalive close twice. Count that close once."""
    kept = []
    for t, reason in sorted(pairs, key=lambda item: item[0]):
        if kept and reason == kept[-1][1] and abs(t - kept[-1][0]) <= 1:
            continue
        kept.append((t, reason))
    return kept


def due_offsets(now_rel, first, every, ready_after):
    offsets = []
    t = first
    while t + ready_after <= now_rel:
        offsets.append(t)
        t += every
    return offsets


def qos0_near_disconnect(rel, anchors, interval):
    """QoS 0 sent within one publish interval before the disconnect."""
    reach = float(interval)
    return any(anchor - reach <= rel <= anchor + 1 for anchor in anchors)


def stall_counts(device, stall, discs, wills):
    """Count what a short stall did. The counts are printed, not failed.

    A will 13 to 46 s after the stall starts is the broker's drop. The client
    may notice it up to 20 s later, as Unspecified error or Keep alive timeout.
    A Keep alive timeout with no such will is the client closing itself.
    """
    drops = closes = other = 0
    anchors = []
    drop_wills = [w for w in wills if stall + 13 <= w <= stall + 46]
    for t, reason in discs:
        if not (stall - 20 <= t <= stall + 70):
            continue
        if device in ("dispenser", "air"):
            anchors.append(t)
        matched = any(w - 1 <= t <= w + 20 for w in drop_wills)
        if device in ("dispenser", "air") and reason in (BROKER_CLOSED, CLIENT_KEEPALIVE) and matched:
            drops += 1
        elif reason == CLIENT_KEEPALIVE and stall + 20 <= t <= stall + 60:
            closes += 1
        else:
            other += 1
    return drops, closes, other, anchors


def during_long(rel, longs):
    return any(start <= rel <= start + 70 for start in longs)


def reconnect_problems(discs, connects, longs):
    """Every disconnect outside a long blackout needs a reconnect within 10 s."""
    problems = []
    for t, reason in discs:
        if during_long(t, longs):
            continue
        if not any(t < c <= t + 10 for c in connects):
            problems.append(f"no reconnect within 10 s of the disconnect at {t:.1f}s ({reason})")
    return problems


def long_reconnect_problems(blackout, connects):
    """The session comes back just after 70 s, not while the blackout is open."""
    problems = []
    if any(blackout + 30 <= c <= blackout + 65 for c in connects):
        problems.append(f"reconnected during the long blackout at {blackout:.0f}s")
    if not any(blackout + 68 <= c <= blackout + 100 for c in connects):
        problems.append(f"no reconnect just after the long blackout at {blackout:.0f}s")
    return problems


def wills_in_blackout(blackout, wills):
    return sum(1 for w in wills if blackout <= w <= blackout + 50)


def broker_timeout_count(path):
    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except OSError as err:
        return None, err
    count = 0
    with handle:
        for line in handle:
            if "exceeded timeout" in line:
                count += 1
    return count, None


def check_cycle(stack, cid, topics, pubs, start):
    vitals = [p for p in pubs if p.get("kind") == "vital"]
    vitals.sort(key=lambda p: p["seq"])
    cycles = []
    current = []
    for pub in vitals:
        if pub["topic"] == topics[0] and current:
            cycles.append(current)
            current = [pub]
        else:
            current.append(pub)
    if current:
        cycles.append(current)
    clean = [
        cycle for cycle in cycles
        if len(cycle) == len(topics) and not any(blackout(when(p), start) for p in cycle)
    ]
    bad = [cycle for cycle in clean if [p["topic"] for p in cycle] != topics]
    if bad or len(clean) < 5:
        fail(f"{stack} {cid} topic order: {len(bad)} bad cycles, {len(clean)} clean")
        return
    gaps = []
    for cycle in clean[:30]:
        times = [when(p) for p in cycle]
        gaps.extend(b - a for a, b in zip(times, times[1:]))
    if not gaps:
        return
    mean = statistics.fmean(gaps)
    if not 0.02 <= mean <= 0.08:
        fail(f"{stack} {cid} within-cycle gap {mean*1000:.0f} ms, expected about 40")


def main():
    global USE_MONO
    wall, mono0 = clock.read_origin(ROOT / "run_start")
    USE_MONO = mono0 is not None
    if USE_MONO:
        start = mono0
        age_min = (time.monotonic() - mono0) / 60
        now = time.monotonic()
    else:
        start = wall
        age_min = (time.time() - wall) / 60
        now = time.time()
    print(f"run age {age_min:.1f} min")
    if age_min < 60:
        fail("wait until 60 minutes before this check")
    now_rel = now - start
    stalls = due_offsets(now_rel, SHORT_AT, SHORT_EVERY, 80)
    longs = due_offsets(now_rel, LONG_AT, LONG_EVERY, 100)
    for stack in STACKS:
        logdir = ROOT / "logs" / stack
        got_seqs = {}
        will_at = {}
        alarm_at = {}
        status_ok = set()
        first_times = []
        retained_config = False
        last_recv = None
        for row in iter_jsonl(logdir / "recv.jsonl"):
            if USE_MONO and row.get("recv_mono") is not None:
                got = float(row["recv_mono"])
            elif not USE_MONO and row.get("recv_ts") is not None:
                got = float(row["recv_ts"])
            else:
                got = None
            if got is not None:
                last_recv = got if last_recv is None else max(last_recv, got)
            body = row.get("payload")
            if not isinstance(body, dict):
                continue
            if row.get("retain") and body.get("kind") == "config":
                retained_config = True
            cid = body.get("client_id")
            if not cid:
                continue
            seq = body.get("seq")
            if isinstance(seq, int):
                got_seqs.setdefault(cid, set()).add(seq)
            kind = body.get("kind")
            if kind == "will":
                will_at.setdefault(cid, []).append(when(row) - start)
            elif kind == "alarm":
                alarm_at.setdefault(cid, []).append(when(row))
            elif kind == "status" and row.get("retain"):
                status_ok.add(cid)
            elif cid == "cardiac-0" and kind == "vital":
                first_times.append((row.get("topic"), when(row)))

        qos0_holes = 0
        qos0_stall_holes = 0
        qos0_other = 0
        stall_detail = {stall: {device: [0, 0, 0] for device in DEVICES} for stall in stalls}
        versions = set()
        cardiac0_lib = None
        will_tally = {long_at: [0, 0, 0] for long_at in longs}
        for device in DEVICES:
            burst_n = 8 if device == "cardiac" else 4
            burst_span = 14 if device == "cardiac" else 15
            for index in range(10):
                cid = f"{device}-{index}"
                lib = None
                sub = None
                connect_times = []
                disc_raw = []
                cycle_pubs = []
                pending_qos0 = []
                saw_config = False
                saw_blackout_cmd = False
                saw_live_cmd = False
                for event in iter_jsonl(logdir / f"{cid}.jsonl"):
                    kind = event.get("event")
                    if kind == "library" and lib is None:
                        lib = event
                    elif kind == "subscribe" and sub is None:
                        sub = event
                    elif kind == "connect":
                        connect_times.append(when(event) - start)
                    elif kind == "disconnect":
                        disc_raw.append((when(event) - start, str(event.get("reason") or "")))
                    elif kind == "publish_rejected":
                        fail(f"{stack} {cid} seq {event.get('seq')} rejected by the client queue ({event.get('rc_name')})")
                    elif kind == "publish":
                        if index == 0 and event.get("kind") == "vital" and len(cycle_pubs) < 600:
                            # check_cycle reads 30 clean cycles; keep memory flat on a long run.
                            cycle_pubs.append({
                                "seq": event.get("seq"),
                                "topic": event.get("topic"),
                                "kind": "vital",
                                "mono": event.get("mono"),
                                "ts": event.get("ts"),
                            })
                        if lib is None:
                            continue
                        sent = when(event)
                        # 180 s covers a 70 s blackout plus the reconnect and resend,
                        # so a check run during a blackout does not count queued messages as lost.
                        if sent > now - 180:
                            continue
                        if "QUEUE_SIZE" in event.get("rc_name", ""):
                            fail(f"{stack} {cid} seq {event['seq']} rejected ({event['rc_name']})")
                            continue
                        if event.get("seq") in got_seqs.get(cid, ()):
                            continue
                        if last_recv is not None and sent > last_recv:
                            continue
                        rel = sent - start
                        pub_qos = int(event.get("pub_qos", lib["qos"]))
                        if pub_qos == 0:
                            pending_qos0.append(rel)
                        else:
                            fail(f"{stack} {cid} seq {event.get('seq')} absent, rc {event.get('rc_name')}, qos {pub_qos}")
                    elif kind == "recv" and isinstance(event.get("payload"), dict):
                        payload = event["payload"]
                        if (
                            payload.get("kind") == "config"
                            and payload.get("target") == device
                            and payload.get("device_index") in (None, index)
                            and start + 1190 <= when(event) <= start + 1260
                        ):
                            saw_config = True
                        if payload.get("probe") == "blackout" and start + 968 <= when(event) <= start + 1100:
                            saw_blackout_cmd = True
                        if (
                            payload.get("kind") == "command"
                            and not payload.get("probe")
                            and start + 2990 <= when(event) <= start + 3120
                        ):
                            saw_live_cmd = True
                if lib is None:
                    fail(f"{stack} {cid} produced no log")
                    continue
                if cid == "cardiac-0":
                    cardiac0_lib = lib
                versions.add(lib.get("version"))
                offset = float(lib["offset"])
                topics = lib.get("topics") or []
                sub_qos = int(lib.get("sub_qos", -1))
                seed = lib.get("seed")
                SEEDS[stack][cid] = seed
                if seed != 20261014 + 100 * TYPE_CODE[device] + index:
                    fail(f"{stack} {cid} seed {seed}")
                if not sub or any(code >= 128 for code in sub.get("granted", [128])):
                    fail(f"{stack} {cid} subscribe was not acknowledged")
                if index == 0 and topics:
                    check_cycle(stack, cid, topics, cycle_pubs, start)
                disc_pairs = collapse_disconnects(disc_raw)
                will_times = will_at.get(cid, [])
                for problem in reconnect_problems(disc_pairs, connect_times, longs):
                    fail(f"{stack} {cid} {problem}")
                qos0_anchors = []
                for stall in stalls:
                    drops, closes, other, anchors = stall_counts(device, stall, disc_pairs, will_times)
                    bucket = stall_detail[stall][device]
                    bucket[0] += drops
                    bucket[1] += closes
                    bucket[2] += other
                    qos0_anchors.extend(anchors)
                for long_at in longs:
                    for problem in long_reconnect_problems(long_at, connect_times):
                        fail(f"{stack} {cid} {problem}")
                    n_wills = wills_in_blackout(long_at, will_times)
                    will_tally[long_at][0 if n_wills == 0 else 1 if n_wills == 1 else 2] += 1
                interval = float(lib["interval"])
                for rel in pending_qos0:
                    if qos0_hole(rel):
                        qos0_holes += 1
                    elif qos0_near_disconnect(rel, qos0_anchors, interval):
                        qos0_stall_holes += 1
                    else:
                        qos0_other += 1
                alarms = alarm_at.get(cid, [])
                ep_lo = start + 30 * 60 + offset - 5
                ep_hi = ep_lo + burst_span + 30
                iso_at = start + 40 * 60 + offset
                episode = [t for t in alarms if ep_lo <= t <= ep_hi]
                isolated = [t for t in alarms if iso_at - 15 <= t <= iso_at + 30]
                if len(episode) < burst_n:
                    fail(f"{stack} {cid} episode count {len(episode)}, expected {burst_n}")
                if not isolated:
                    fail(f"{stack} {cid} no isolated alarm near minute 40")
                if cid not in status_ok:
                    fail(f"{stack} {cid} no retained status")
                if not saw_config:
                    fail(f"{stack} {cid} did not receive the minute-20 config")
                if not lib.get("command_topics") or sub_qos == 0:
                    pass
                elif not saw_blackout_cmd:
                    fail(f"{stack} {cid} blackout command was not delivered after reconnect")
                if lib.get("command_topics") and not saw_live_cmd:
                    fail(f"{stack} {cid} did not receive the minute-50 command")

        if versions != {"2.1.0"}:
            fail(f"{stack} paho version {versions}, expected 2.1.0")
        drop_n = sum(stall_detail[stall]["dispenser"][0] + stall_detail[stall]["air"][0] for stall in stalls)
        closes = sum(stall_detail[stall][device][1] for stall in stalls for device in DEVICES)
        other = sum(stall_detail[stall][device][2] for stall in stalls for device in DEVICES)
        print(
            f"{stack}: short stalls checked {len(stalls)}; dispenser drops "
            f"{sum(stall_detail[stall]['dispenser'][0] for stall in stalls)}, "
            f"air drops {sum(stall_detail[stall]['air'][0] for stall in stalls)}; "
            f"self-closes {closes}; other {other}"
        )
        for stall in stalls:
            row = stall_detail[stall]
            if not any(sum(row[device]) for device in DEVICES):
                continue
            print(
                f"  {stack} stall {stall:.0f}s: cardiac self-closes {row['cardiac'][1]}, "
                f"dispenser drops {row['dispenser'][0]}, air drops {row['air'][0]}, "
                f"other {sum(row[device][2] for device in DEVICES)}"
            )
        for long_at, counts in will_tally.items():
            print(
                f"{stack} long {long_at:.0f}s: one will for {counts[1]} clients, "
                f"none for {counts[0]}, more than one for {counts[2]}"
            )
        timeouts, err = broker_timeout_count(logdir / "mosquitto.log")
        if err is not None:
            print(f"{stack}: broker log not readable ({err}). rerun with sudo to print the timeout count")
        else:
            print(f"{stack}: broker exceeded-timeout lines {timeouts}, short-stall dispenser and air drops {drop_n}")
        print(f"{stack}: QoS 0 messages missing during the long blackout: {qos0_holes} (counted, not a failure)")
        print(f"{stack}: QoS 0 messages missing at a short-stall disconnect: {qos0_stall_holes} (counted, not a failure)")
        print(f"{stack}: QoS 0 messages missing elsewhere: {qos0_other} (counted, not a failure)")
        if last_recv is None:
            fail(f"{stack} logger has not written")
        else:
            ago = now - last_recv
            print(f"{stack}: logger last wrote {ago:.1f} s ago")
            if ago > 120:
                fail(f"{stack} logger last wrote {ago:.0f} s ago")

        got_vital = False
        published_blackout = False
        for event in iter_jsonl(logdir / "clinical.jsonl"):
            if (
                event.get("event") == "recv"
                and isinstance(event.get("payload"), dict)
                and event["payload"].get("client_id") == "cardiac-0"
            ):
                got_vital = True
            if event.get("event") == "publish" and event.get("probe") == "blackout":
                published_blackout = True
        if not got_vital:
            fail(f"{stack} clinical app received no cardiac-0 vitals")
        if not published_blackout:
            fail(f"{stack} clinical app did not publish the blackout command")
        if not retained_config:
            fail(f"{stack} logger did not observe a retained config")

        first = (cardiac0_lib.get("topics") or [None])[0] if cardiac0_lib else None
        vitals = sorted(t for topic, t in first_times if topic == first)
        gaps = [b - a for a, b in zip(vitals, vitals[1:]) if not blackout(a, start) and not blackout(b, start)]
        if USE_MONO:
            check_blackouts(stack, start)
        else:
            fail(f"{stack} run_start has no monotonic start, so blackout length was not checked")
        if cardiac0_lib is None or len(gaps) < 20:
            fail(f"{stack} cardiac-0 has {len(gaps)} clean gaps")
            continue
        std = statistics.pstdev(gaps)
        mean = statistics.fmean(gaps)
        interval = float(cardiac0_lib["interval"])
        print(f"{stack}: cardiac-0 first-topic gaps, mean {mean*1000:.0f} ms, std {std*1000:.1f} ms, interval {interval*1000:.0f} ms")
        if stack == "typical" and std >= 0.1:
            fail(f"typical gap std is {std*1000:.0f} ms; about 20 ms was the expectation (QoS 2 crosses netem twice)")
        if abs(mean - float(interval)) > max(0.05, 0.05 * float(interval)):
            fail(f"{stack} cardiac-0 mean gap {mean:.3f}s is away from interval {interval}")

    for cid, seed in SEEDS["typical"].items():
        if SEEDS["light"].get(cid) != seed or SEEDS["degraded"].get(cid) != seed:
            fail(f"{cid} seed differs across stacks")

    print()
    if FAILS:
        print(f"{len(FAILS)} failed. fix these, then: docker compose down -v, and start the hour again.")
        return 1
    print("hour passed. leave all three stacks running. do not edit the files and do not start them again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
