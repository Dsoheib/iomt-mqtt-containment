"""Checks for the H5 scorer. The pilot is not a result.

Does not open the seven-day archive.
"""

import envelope_c1p as c1p
import envelope_h5 as h5
import envelope_mine as mine
import envelope_rules as rules


PILOT = "pilot-20261018"


def _bounds():
    return (1.651, 2.359)


def test_three_inside_the_window_restrict_once():
    assert h5.restriction_offset([0, 100, 200]) == 200
    assert h5.restriction_offset([0, 300, 600]) == 600
    assert h5.restriction_offset([0, 100, 701]) is None
    assert h5.restriction_offset([0, 100, 400, 1000, 1100, 1200]) == 400
    assert h5.K == 3
    assert h5.WINDOW_S == 600.0


def test_two_events_do_not_restrict():
    assert h5.restriction_offset([0, 10]) is None
    assert h5.restriction_offset([0, 599]) is None


def test_a_flagged_alarm_is_not_evidence():
    spec = mine._spec_for("cardiac", 7)
    rows = c1p.walk_client(
        [(i, "alarm", spec["alarm"], spec["qos"]) for i in range(40)],
        spec,
        _bounds(),
        [],
    )
    flagged = [offset for offset, _k, _c, reasons, _g, _t in rows if "flagged alarm" in reasons]
    assert flagged
    assert h5.restriction_offset(
        [offset for offset, _k, _c, reasons, _g, _t in rows if h5.is_evidence(reasons)]
    ) is None


def test_a_gap_across_a_blackout_is_not_evidence():
    spec = mine._spec_for("cardiac", 7)
    topics = spec["topics"]

    def cycle(base):
        return [(base + step * 0.01, "vital", topics[step], spec["qos"]) for step in range(3)]

    rows = c1p.walk_client(cycle(100.0) + cycle(200.0), spec, _bounds(), [])
    assert not any(h5.is_evidence(reasons) for _o, _k, _c, reasons, _g, _t in rows)


def test_three_cycle_flags_restrict():
    spec = mine._spec_for("cardiac", 7)
    topic = spec["topics"][0]
    rows = c1p.walk_client(
        [(i * 0.05, "vital", topic, spec["qos"]) for i in range(6)],
        spec,
        (0.0, 1e9),
        [],
    )
    times = [offset for offset, _k, _c, reasons, _g, _t in rows if h5.is_evidence(reasons)]
    assert len(times) >= 3
    assert h5.restriction_offset(times) is not None


def test_one_publish_with_two_reasons_is_one_event():
    assert h5.is_evidence(("order", "gap below"))
    assert h5.restriction_offset([10, 20]) is None


def test_bars():
    # 26 device-days cannot show a hold: 3/26 is above 1/10.
    assert h5.verdict(0, 26) == "between"
    assert h5.upper_rate(0, 26) > 0.1
    # The widened pool can. 3/79 is about 0.038.
    assert h5.verdict(0, 79) == "holds"
    assert abs(h5.upper_rate(0, 79) - (3 / 79)) < 0.001
    assert h5.verdict(7, 79) == "between"
    assert h5.verdict(8, 79) == "refuted"
    assert h5.verdict(0, 0) == "undefined"
    assert abs(h5.poisson_upper_mean(0) - 2.9957) < 0.001


def test_exclusion_leaves_the_denominator():
    assert h5.observed_seconds(0, 100, ((40, 60),)) == 80
    assert h5.observed_seconds(0, 100, ((90, 200),)) == 90


def test_run7d_is_refused_without_confirmation():
    try:
        h5.main([
            "envelope_h5.py", "run7d-20261019",
            "--origin", "1", "--from-hour", "0", "--to-hour", "1",
        ])
    except SystemExit as exc:
        assert "refusing" in str(exc)
        return
    raise AssertionError("the seven-day archive was opened")


def test_pilot_prints_a_verdict():
    origin = mine.origin_from_netem(PILOT)
    assert origin is not None
    assert origin != h5.confirm.RUN_START
    text = h5.run(PILOT, origin, 0.0, 25 * rules.HOUR, (), False)
    assert text.startswith("pilot, not an H5 result")
    assert "confirmation window" not in text.splitlines()[0]
    assert "decides: typical clients 0-9" in text
    assert "reported, not the decision" in text
    assert "rule of three" in text
    assert "seven-day window" not in text
    for word in ("holds", "between", "refuted"):
        if word in text:
            break
    else:
        raise AssertionError(text[-500:])


if __name__ == "__main__":
    test_three_inside_the_window_restrict_once()
    test_two_events_do_not_restrict()
    test_a_flagged_alarm_is_not_evidence()
    test_a_gap_across_a_blackout_is_not_evidence()
    test_three_cycle_flags_restrict()
    test_one_publish_with_two_reasons_is_one_event()
    test_bars()
    test_exclusion_leaves_the_denominator()
    test_run7d_is_refused_without_confirmation()
    test_pilot_prints_a_verdict()
    print("h5 checks passed")
