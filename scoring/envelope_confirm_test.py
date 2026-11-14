"""Checks for the confirmation scorer. The pilot is not a result.

Does not open the seven-day archive.
"""

import envelope_confirm as confirm
import envelope_mine as mine
import envelope_rules as rules


PILOT = "pilot-20261018"


def _fit():
    return {
        "bounds": (1.651, 2.359),
        "vital_rate": 1.5,
        "vital_burst": 4,
        "legitimate_rate": 1.5,
        "alarm_rate": 0.01,
        "alarm_burst": 8,
        "gaps": [2.0],
    }


def _h1():
    return {
        "excess_envelope": 4.0,
        "excess_ratio": 4.0 / 13.8,
        "excess_baseline": 13.8,
    }


def _cycles(topics, qos, base):
    return [(base + i * 0.01, "vital", topics[i], qos) for i in range(3)]


def test_confirmation_constants():
    params = confirm.confirmation_parameters()
    assert params["origin"] == 299276.152731
    assert params["lo"] == 604800.0
    assert params["hi"] == 864000.0
    assert params["excludes"] == ((657105.0, 664538.0),)


def test_verdict_table():
    assert confirm.decide(0.29, 0.10, 0.001, 0.001) == "better"
    assert confirm.decide(0.29, 0.10, 0.001, 0.001 + 1e-4) == "better"
    assert confirm.decide(0.29, 0.10, 0.001, 0.001 + 1e-4 + 1e-9) == "mixed"
    assert confirm.decide(0.29, 0.29, 0.0, 0.0) == "worse"
    assert confirm.decide(0.29, 0.30, 0.0, 0.0) == "worse"
    assert confirm.decide(None, 0.1, 0.0, 0.0) == "undefined"


def test_exclusion_is_an_outage_and_not_a_notice():
    spec = mine._spec_for("cardiac", 7)
    topics = spec["topics"]
    rows = _cycles(topics, spec["qos"], 1.0) + _cycles(topics, spec["qos"], 5.0)
    rows += _cycles(topics, spec["qos"], 10.0)
    events = {("cardiac", 7): rows}
    punched, discs = confirm.apply_exclusions(events, {}, ((4.0, 6.0),))
    offsets = [row[0] for row in punched[("cardiac", 7)]]
    assert 5.0 not in offsets
    assert any(4.0 < stamp < 6.0 for stamp in discs[("cardiac", 7)])
    stalls, others = confirm._silence(punched, discs, "cardiac", [7], 2.359)
    assert stalls == 0
    assert others == 0


def test_a_declared_stall_is_a_notice_and_not_a_flag():
    spec = mine._spec_for("cardiac", 7)
    topics = spec["topics"]
    events = {("cardiac", 7): _cycles(topics, spec["qos"], 100.0) + _cycles(topics, spec["qos"], 200.0)}
    stalls, others = confirm._silence(events, {}, "cardiac", [7], spec["interval"])
    assert stalls == 1
    assert others == 0
    row = confirm.evaluate_device(
        events, {}, "cardiac", _fit(), _h1(), [7], 0.0, 300.0, ()
    )
    assert row["stall_notices"] == 1
    assert row["other_notices"] == 0
    assert all("telemetry" not in reason for _off, reasons, _gap, _topic in row["c1p"]["flags"] for reason in reasons)
    assert row["verdict"] in ("better", "worse", "mixed")


def test_a_later_snapshot_can_be_excluded_without_editing():
    holes = confirm.extra_excludes(["--exclude", "700000:707200", "--exclude", "800000:807200"])
    assert holes == ((700000.0, 707200.0), (800000.0, 807200.0))
    params = confirm.confirmation_parameters()
    combined = params["excludes"] + holes
    assert combined[0] == (657105.0, 664538.0)
    assert len(combined) == 3


def test_run7d_is_refused_without_confirmation():
    try:
        confirm.main([
            "envelope_confirm.py", "run7d-20261019",
            "--origin", "1", "--from-hour", "0", "--to-hour", "1",
        ])
    except SystemExit as exc:
        assert "refusing" in str(exc)
        return
    raise AssertionError("the seven-day archive was opened")


def test_pilot_prints_the_three_numbers():
    origin = mine.origin_from_netem(PILOT)
    assert origin is not None
    assert origin != confirm.RUN_START
    text = confirm.run(PILOT, origin, 0.0, 25 * rules.HOUR, (), False)
    assert text.startswith("pilot, not a confirmation result")
    assert f"origin {origin:.6f}" in text
    assert "run7d" not in text
    for device in rules.TYPES:
        assert f"{device}" in text
    assert text.count("held-out flags:") == 6
    assert text.count("excess-vital capacity:") == 6
    assert text.count("silence notices during declared stalls:") == 6
    for word in ("better", "worse", "mixed"):
        if f"verdict: {word}" in text:
            break
    else:
        raise AssertionError(text[-500:])


if __name__ == "__main__":
    test_confirmation_constants()
    test_verdict_table()
    test_a_later_snapshot_can_be_excluded_without_editing()
    test_exclusion_is_an_outage_and_not_a_notice()
    test_a_declared_stall_is_a_notice_and_not_a_flag()
    test_run7d_is_refused_without_confirmation()
    test_pilot_prints_the_three_numbers()
    print("confirm checks passed")
