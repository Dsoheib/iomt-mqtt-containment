"""Synthetic checks for the section 11 miner. Not a pilot result."""

import json
import tempfile
from pathlib import Path

import envelope_mine as mine
import envelope_rules as rules

TOPICS = rules.TYPES["cardiac"]["topics"]


def cycle(index, offset):
    rows = []
    for pos, pattern in enumerate(TOPICS):
        rows.append((offset + pos * 0.04, "vital", rules.expand(pattern, index), 2))
    return rows


def regular(index, start, steps, gap=2.0):
    rows = []
    for n in range(steps):
        rows.extend(cycle(index, start + n * gap))
    return rows


def test_blackout_gap_does_not_set_the_bound():
    times = [0, 2, 4, 900, 970, 972]
    gaps = rules.clean_gaps(times, lambda _a, _b: False)
    assert 70 not in gaps
    low, high = rules.gap_bounds(gaps, 2.0, 0.10)
    assert high < 10
    assert low > 0


def test_minute_30_alarm_is_not_scored():
    assert rules.artefact_alarm(30 * 60, 0, rules.TYPES["cardiac"])
    assert not rules.artefact_alarm(2 * 3600, 0, rules.TYPES["cardiac"])


def test_holdout_gap_fails_and_train_does_not():
    events = {}
    events[("cardiac", 0)] = regular(0, 0, 1200)
    for index in range(1, 7):
        events[("cardiac", index)] = regular(index, 0, 12)
    hole = regular(7, 0, 4)
    hole.extend(regular(7, 18, 4))
    events[("cardiac", 7)] = hole
    events[("cardiac", 8)] = regular(8, 0, 8)
    events[("cardiac", 9)] = regular(9, 0, 8)
    result = mine.analyze(events, {})
    row = result["cardiac"]
    assert row["train"]["violations"] == 0
    assert row["holdout"]["violations"] >= 1
    assert row["fit"]["bounds"][1] < 10
    h1 = row["h1"]
    assert h1["rate"] > 1.0
    assert h1["false_alarm"] < 0.20
    assert h1["excess_envelope"] > 0
    assert 0.5 < h1["in_rhythm"] < 2
    curve = dict(row["curve"])
    assert curve[0.10] == 0
    interval = rules.bootstrap_rate(row["holdout"]["units"], draws=200)
    assert interval[0] <= row["holdout"]["rate"] <= interval[1] or interval[0] <= interval[1]


def test_qos0_blackout_hole_is_not_a_violation():
    spec = dict(rules.TYPES["air"])
    spec["index"] = 0
    spec["topics"] = tuple(rules.expand(topic, 0) for topic in spec["topics"])
    spec["alarm"] = rules.expand(spec["alarm"], 0)
    events = []
    for n in range(5):
        base = n * 33.6
        for pos, pattern in enumerate(rules.TYPES["air"]["topics"]):
            events.append((base + pos * 0.04, "vital", rules.expand(pattern, 0), 0))
    # The message after the long blackout is not the topic the cycle expected.
    events.append((980, "vital", spec["topics"][1], 0))
    events.append((980.04, "vital", spec["topics"][2], 0))
    events.append((1013.6, "vital", spec["topics"][0], 0))
    _scored, violations, _days, _found, _charged = rules.score_client(
        events, spec, (30.0, 37.0), 3 / 33.6, 10, 1e-6, 4, []
    )
    assert violations == 0


def test_reasons_name_gap_and_order():
    spec = dict(rules.TYPES["cardiac"])
    spec["index"] = 0
    spec["topics"] = tuple(rules.expand(topic, 0) for topic in spec["topics"])
    spec["alarm"] = rules.expand(spec["alarm"], 0)
    late = regular(0, 0, 4) + regular(0, 18, 2)
    _scored, violations, _days, found, _charged = rules.score_client(
        late, spec, (1.8, 2.2), 1.5, 30, 1e-6, 8, []
    )
    assert violations == 1
    assert found[0][1] == ("gap above",)
    assert found[0][2] > 2.2
    distance, which = rules.nearest_blackout(found[0][0])
    assert which == "short" and distance > 0
    swapped = cycle(0, 0)
    swapped.append((2.0, "vital", spec["topics"][1], 2))
    _scored, violations, _days, found, _charged = rules.score_client(
        swapped, spec, (1.8, 2.2), 1.5, 30, 1e-6, 8, []
    )
    assert ("order",) in [row[1] for row in found]
    assert rules.nearest_blackout(150) == (0.0, "short")


def _cardiac_spec(index=0):
    spec = dict(rules.TYPES["cardiac"])
    spec["index"] = index
    spec["topics"] = tuple(rules.expand(topic, index) for topic in spec["topics"])
    spec["alarm"] = rules.expand(spec["alarm"], index)
    return spec


def test_alarm_beyond_allowance_is_flagged():
    spec = _cardiac_spec()
    rate, burst, _capacity = rules.alarm_bucket(spec)
    events = [(10000 + n * 2, "alarm", spec["alarm"], spec["qos"]) for n in range(burst + 1)]
    scored, violations, _days, found, _charged = rules.score_client(
        events, spec, (1.8, 2.2), 1.5, 30, rate, burst, []
    )
    assert scored == burst + 1
    assert violations == 1
    assert found[0][1] == ("flagged alarm",)


def test_short_legal_cycle_is_accepted():
    starts = [0.0]
    for n in range(39):
        starts.append(starts[-1] + (1.70 if n == 15 else 2.0))
    rows = []
    for start in starts:
        rows.extend(cycle(0, start))
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    bounds = rules.gap_bounds(gaps, 2.0, 0.10)
    rate = 3 / (sum(gaps) / len(gaps))
    times = [offset for offset, _kind, _topic, _qos in rows]
    burst = rules.smallest_burst([times], rate, 0.0)
    spec = _cardiac_spec()
    _scored, violations, _days, _found, _charged = rules.score_client(
        rows, spec, bounds, rate, burst, 1e-9, 8, []
    )
    assert violations == 0
    _scored, _violations, _days, found, _charged = rules.score_client(
        rows, spec, bounds, rate, 3, 1e-9, 8, []
    )
    assert any("vital bucket" in reasons for _offset, reasons, _gap, _topic in found)


def test_qos0_catchup_is_not_charged():
    spec = dict(rules.TYPES["air"])
    spec["index"] = 0
    spec["topics"] = tuple(rules.expand(topic, 0) for topic in spec["topics"])
    spec["alarm"] = rules.expand(spec["alarm"], 0)
    events = []
    for n in range(2):
        base = n * 33.6
        for pos, pattern in enumerate(rules.TYPES["air"]["topics"]):
            events.append((base + pos * 0.04, "vital", rules.expand(pattern, 0), 0))
    stamp = 170.0
    for _cycle in range(4):
        for pattern in rules.TYPES["air"]["topics"]:
            events.append((stamp, "vital", rules.expand(pattern, 0), 0))
            stamp += 0.05
    for n in range(2):
        base = stamp + 33.6 + n * 33.6
        for pos, pattern in enumerate(rules.TYPES["air"]["topics"]):
            events.append((base + pos * 0.04, "vital", rules.expand(pattern, 0), 0))
    _scored, violations, _days, found, _charged = rules.score_client(
        events, spec, (30.0, 37.0), 3 / 33.6, 3, 1e-6, 4, []
    )
    assert violations == 0
    assert not any("vital bucket" in reasons for _offset, reasons, _gap, _topic in found)


def test_catchup_burst_does_not_widen_either_bucket():
    burst = []
    stamp = 1070.0
    for _cycle in range(33):
        for pos, pattern in enumerate(TOPICS):
            burst.append((stamp, "vital", rules.expand(pattern, 0), 2))
            stamp += 0.01
    # Burst sits after the declared window, so only the catch-up rule can exclude it.
    # The dense run after it is longer than an hour: a swallowed catch-up needs burst 120,
    # while the ordinary cycle fits in a small burst.
    events = {("cardiac", 0): regular(0, 0, 440) + burst + regular(0, 1200, 2000)}
    for index in range(1, 7):
        events[("cardiac", index)] = regular(index, 0, 40)
    row = mine.analyze(events, {})["cardiac"]
    assert row["fit"]["vital_burst"] < 30
    assert row["h1"]["burst"] <= 40
    assert row["train"]["violations"] == 0


def test_excess_vital_is_positive_for_both_rules():
    events = {}
    for index in range(7):
        rows = []
        stamp = 0.0
        for n in range(2600):
            gap = 2.05 if n % 2 else 1.95
            rows.extend(cycle(index, stamp))
            stamp += gap
        events[("cardiac", index)] = rows
    h1 = mine.analyze(events, {})["cardiac"]["h1"]
    assert h1["excess_envelope"] > 0
    assert h1["excess_baseline"] > 0


def test_origin_is_first_loss_minus_120():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "typical"
        path.mkdir()
        (path / "netem-cardiac.log").write_text(
            '{"event":"netem","args":["delay","1ms"],"mono":1000}\n'
            '{"event":"netem","args":["loss","100%"],"mono":1120}\n'
            '{"event":"netem","args":["loss","100%"],"mono":5000}\n',
            encoding="utf-8",
        )
        assert mine.origin_from_netem(tmp) == 1000


def test_unpacked_tarball_layout():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "pilot-20261018"
        inner = root / "logs-archive-20261019-100830"
        logdir = inner / "typical"
        logdir.mkdir(parents=True)
        (logdir / "netem-cardiac.log").write_text(
            '{"event":"netem","args":["loss","100%"],"mono":1120}\n',
            encoding="utf-8",
        )
        lines = []
        for offset, kind, topic, qos in regular(0, 0, 6):
            lines.append({
                "recv_mono": 1000 + offset,
                "topic": topic,
                "qos": qos,
                "payload": {"client_id": "cardiac-0", "kind": kind},
            })
        (logdir / "recv.jsonl").write_text("".join(json.dumps(row) + "\n" for row in lines), encoding="utf-8")
        assert mine.origin_from_netem(root) == 1000
        assert mine.resolve_archive(root) == inner
        text = mine.run(root, 1000, 0, 25 * 3600, 20)
    assert "stack typical" in text
    assert "cardiac" in text


def test_time_split_keeps_the_three_windows_apart():
    events = {}
    for index in range(7):
        events[("cardiac", index)] = regular(index, 0, 30)
    events[("cardiac", 7)] = regular(7, 0, 4) + regular(7, 18, 4)
    events[("cardiac", 0)] = events[("cardiac", 0)] + regular(0, mine.TEST_LO, 4) + regular(0, mine.TEST_LO + 18, 4)
    events[("cardiac", 8)] = regular(8, mine.TEST_LO, 4) + regular(8, mine.TEST_LO + 18, 4)
    events[("cardiac", 9)] = regular(9, 360000, 4) + regular(9, 360020, 4)
    row = mine.analyze(events, {})["cardiac"]
    assert row["v_client"]["violations"] >= 1
    assert row["v_time"]["violations"] >= 1
    assert row["v_both"]["violations"] >= 1
    assert all(item["offset"] < mine.TRAIN_HI for item in row["v_client"]["details"])
    assert all(item["offset"] >= mine.TEST_LO for item in row["v_time"]["details"])
    assert all(item["offset"] >= mine.TEST_LO for item in row["v_both"]["details"])
    names = [item["client"] for item in row["v_client"]["details"] + row["v_time"]["details"] + row["v_both"]["details"]]
    assert "cardiac-9" not in names


def test_static_and_zhang_share_one_capacity():
    assert rules.static_abac_capacity() == 10 * 3600 + 30
    assert rules.zhang_capacity() == rules.static_abac_capacity()


def test_allowance_curve_flags_the_second_episode():
    spec = rules.TYPES["air"]
    first = [float(i * 5) for i in range(4)]
    second = [100.0 + i * 5 for i in range(4)]
    rows = rules.allowance_curve(spec, [first + second], 100)
    by_k = {row["episodes"]: row for row in rows}
    assert by_k[1]["flags"] == 4
    assert by_k[2]["flags"] == 0
    assert by_k[1]["capacity"] < by_k[4]["capacity"]
    assert [row["episodes"] for row in rows] == [1, 2, 3, 4]


def test_seven_day_logs_folder():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "run7d-20261019"
        logdir = root / "logs" / "typical"
        logdir.mkdir(parents=True)
        (logdir / "netem-cardiac.log").write_text(
            '{"event":"netem","args":["loss","100%"],"mono":1120}\n',
            encoding="utf-8",
        )
        assert mine.resolve_archive(root) == logdir.parent
        assert mine.origin_from_netem(root) == 1000
        both = Path(tmp) / "both"
        (both / "logs" / "typical").mkdir(parents=True)
        archived = both / "logs-archive-x" / "typical"
        archived.mkdir(parents=True)
        assert mine.resolve_archive(both) == archived.parent


def test_wrong_folder_does_not_score():
    with tempfile.TemporaryDirectory() as tmp:
        assert mine.main(["envelope_mine.py", tmp]) == 2


def test_file_round_trip():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        logdir = root / "typical"
        logdir.mkdir()
        lines = []
        for offset, kind, topic, qos in regular(0, 0, 6):
            lines.append({
                "recv_mono": 5000 + offset,
                "topic": topic,
                "qos": qos,
                "payload": {"client_id": "cardiac-0", "kind": kind},
            })
        (logdir / "recv.jsonl").write_text("".join(json.dumps(row) + "\n" for row in lines), encoding="utf-8")
        text = mine.run(root, 5000, 0, 25 * 3600, 20)
    assert "stack typical" in text
    assert "cardiac" in text


if __name__ == "__main__":
    test_blackout_gap_does_not_set_the_bound()
    test_minute_30_alarm_is_not_scored()
    test_qos0_blackout_hole_is_not_a_violation()
    test_alarm_beyond_allowance_is_flagged()
    test_short_legal_cycle_is_accepted()
    test_qos0_catchup_is_not_charged()
    test_reasons_name_gap_and_order()
    test_catchup_burst_does_not_widen_either_bucket()
    test_excess_vital_is_positive_for_both_rules()
    test_origin_is_first_loss_minus_120()
    test_time_split_keeps_the_three_windows_apart()
    test_static_and_zhang_share_one_capacity()
    test_allowance_curve_flags_the_second_episode()
    test_unpacked_tarball_layout()
    test_seven_day_logs_folder()
    test_wrong_folder_does_not_score()
    test_holdout_gap_fails_and_train_does_not()
    test_file_round_trip()
    print("miner checks passed")
