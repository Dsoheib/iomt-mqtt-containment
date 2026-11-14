"""Checks for attacker_capacity. Separate from the hashed miner tests."""

import attacker_capacity as attack
import envelope_rules as rules


def test_one_episode_matches_the_rule():
    for device in rules.TYPES:
        cap = attack.allowance_capacities(device)
        _rate, _burst, declared = rules.alarm_bucket(rules.TYPES[device])
        assert cap[0]["episodes"] == 1
        assert cap[0]["unflagged_per_hour"] == declared
        assert cap[3]["unflagged_per_hour"] == declared + 3 * rules.TYPES[device]["episode_n"]


def test_air_curve_adds_four_alarms_an_hour_per_episode():
    rows = attack.allowance_capacities("air")
    assert abs(rows[0]["unflagged_per_hour"] - 4.25) < 1e-9
    assert rows[1]["unflagged_per_hour"] - rows[0]["unflagged_per_hour"] == 4
    assert rows[3]["unflagged_per_hour"] - rows[2]["unflagged_per_hour"] == 4


def test_vector_uses_the_fit_and_closes_the_acl():
    fit = {
        "bounds": (1.8, 2.2),
        "vital_rate": 1.5,
        "vital_burst": 4,
        "legitimate_rate": 1.5,
    }
    row = attack.vector("cardiac", fit, baseline_capacity=15.5 + 1.5 * 3600)
    assert row["false_alarm_unflagged_per_hour"] == rules.alarm_bucket(rules.TYPES["cardiac"])[2]
    assert row["actuation_per_hour"] == 0
    assert row["disclosure_per_hour"] == 0
    assert row["static_per_hour"] == 36030
    assert row["zhang_per_hour"] == row["static_per_hour"]
    assert row["excess_vital_envelope"] > 0
    assert row["excess_vital_ratio"] < 1


def test_c1p_hour_admits_the_declared_rate_plus_slack():
    one = attack.admitted_per_topic(2.0, [3599.180])
    two = attack.admitted_per_topic(2.0, [7198.360])
    assert one == 1801
    assert two == 3601
    assert two - one == 1800
    assert attack.admitted_per_topic(2.0, [3600.0, 3600.0]) == 3602


def test_c1p_alarm_is_two_episodes():
    for device in rules.TYPES:
        rows = attack.allowance_capacities(device)
        two = [row for row in rows if row["episodes"] == 2][0]
        assert attack.c1p_alarm_capacity(device) == two["unflagged_per_hour"]


def test_c1p_vector_keeps_the_acl_closed():
    fit = {
        "bounds": (1.651, 2.359),
        "vital_rate": 1.5,
        "vital_burst": 4,
        "legitimate_rate": 1.5,
    }
    row = attack.c1p_vector("cardiac", fit, baseline_capacity=5413.8, lo=1060.0, hi=1060.0 + 3599.180)
    assert row["admitted_per_topic"] == 1801
    assert row["stretches"] == 1
    assert row["slack_per_topic_per_stretch"] == 2
    assert row["alarm_episodes"] == 2
    assert row["actuation_per_hour"] == 0
    assert row["disclosure_per_hour"] == 0
    assert row["excess_vital_ratio"] is not None


def test_the_hugger_spends_two_events_per_window():
    assert attack.EVIDENCE_K == 3
    assert attack.EVIDENCE_WINDOW_S == 600.0
    assert attack.evidence_budget_per_hour() == 12
    fit = {
        "bounds": (1.651, 2.359),
        "vital_rate": 1.5,
        "vital_burst": 4,
        "legitimate_rate": 1.5,
    }
    row = attack.escalation("cardiac", fit, 1060.0, 1060.0 + 3599.180)
    assert row["hugger"]["evidence_per_hour"] == 12
    assert row["hugger"]["becomes_suspect"] is False
    assert row["hugger"]["admitted_per_topic"] == 1801
    assert row["hugger"]["floor_refused"] is False
    assert row["hugger"]["actuation_per_hour"] == 0
    assert row["allowance"]["alarms_are_evidence"] is False
    assert row["allowance"]["becomes_suspect"] is False
    assert row["flood"]["evidence_until_suspect"] == 3
    assert row["flood"]["floor_after_suspect"] == "delivered"
    assert row["flood"]["command_read_after_suspect"] == "denied"
    assert row["catchup"]["free_publishes_per_hour"] == 72
    assert row["catchup"]["hugger_publishes_per_hour"] == 216
    assert row["catchup"]["becomes_suspect"] is False


def test_catchup_budget_matches_the_plugin():
    assert attack.catchup_budget(70.0, 2.0) == 36
    assert attack.catchup_budget(0.052, 2.0) == 2
    assert attack.catchup_budget(0.001, 2.0) == 2
    assert attack.catchup_budget(0.0, 2.0) == 1
    for device in rules.TYPES:
        row = attack.catchup_abuser(device, 1e-3)
        assert row["budget_cycles"] == 2
        assert row["reconnects_per_window"] == 3
        assert row["evidence_events"] == 2
        assert row["becomes_suspect"] is False
        assert row["catchup_publishes_per_reconnect"] == 6
        assert row["slack_publishes_per_reconnect"] == 6
        assert row["publishes_per_reconnect"] == 12
        assert row["free_reconnects_per_hour"] == 6
        assert row["free_publishes_per_hour"] == 72
        assert row["hugger_reconnects_per_hour"] == 18
        assert row["hugger_publishes_per_hour"] == 216
        assert row["actuation_per_hour"] == 0
        assert row["disclosure_per_hour"] == 0


def test_a_path_is_not_a_fit():
    try:
        attack.vector("air", "run7d-20261019", 10)
    except TypeError:
        pass
    else:
        raise AssertionError("a log path must not be accepted")
    try:
        attack.c1p_vector("air", "run7d-20261019", 10, 0, 1)
    except TypeError:
        return
    raise AssertionError("a log path must not be accepted")


if __name__ == "__main__":
    test_one_episode_matches_the_rule()
    test_air_curve_adds_four_alarms_an_hour_per_episode()
    test_vector_uses_the_fit_and_closes_the_acl()
    test_c1p_hour_admits_the_declared_rate_plus_slack()
    test_c1p_alarm_is_two_episodes()
    test_c1p_vector_keeps_the_acl_closed()
    test_the_hugger_spends_two_events_per_window()
    test_catchup_budget_matches_the_plugin()
    test_a_path_is_not_a_fit()
    print("attacker checks passed")
