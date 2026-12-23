"""The machine may use a fifth of the account's Claude limits, however much the owner uses."""

import pytest

from gauntlet.research import usage
from gauntlet.research.usage import LimitReached, Meter


def full(five_hour, seven_day, resets=(10_000, 500_000)):
    return {"five_hour": {"used": five_hour, "resets": resets[0]},
            "seven_day": {"used": seven_day, "resets": resets[1]}}


def test_only_the_rise_since_the_run_began_counts():
    meter = Meter(full(0.50, 0.50))  # the owner has already used half of both
    meter.require_room()
    meter.update(full(0.60, 0.52))
    meter.require_room()
    assert meter.share("five_hour") == pytest.approx(0.10)
    meter.update(full(0.66, 0.53))
    with pytest.raises(LimitReached, match="16% of the 5-hour"):  # one more question could pass 20%
        meter.require_room()


def test_earlier_runs_in_the_same_week_count_and_older_ones_do_not():
    earlier = Meter(full(0.0, 0.1, (1, 500_000)))
    earlier.update(full(0.1, 0.295, (1, 500_000)))
    old = {"seven_day": {"share": 0.2, "resets": -100_000}}
    Meter(full(0.0, 0.3), [old]).require_room()
    with pytest.raises(LimitReached, match="weekly"):
        Meter(full(0.0, 0.3), [old, earlier.as_dict()]).require_room()


def test_a_window_that_starts_during_the_run_counts_in_full():
    meter = Meter(full(0.80, 0.1))
    meter.update(full(0.04, 0.1, (28_000, 500_000)))
    assert meter.share("five_hour") == pytest.approx(0.04)


def test_the_last_part_of_a_limit_is_left_to_the_owner():
    with pytest.raises(LimitReached, match="kept for the owner"):
        Meter(full(0.88, 0.1)).require_room()
    with pytest.raises(LimitReached, match="kept for the owner"):
        Meter(full(0.1, 0.95)).require_room()


def test_reports_are_read_and_anything_unknown_is_refused():
    windows = {"five_hour": {"utilization": 0.63, "resetsAt": 5},
               "seven_day": {"utilization": 0.28, "resetsAt": 9}}
    event = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": windows}}
    assert usage.read([event])["seven_day"] == {"used": 0.28, "resets": 9}
    for events in ([], [{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}]):
        with pytest.raises(usage.Unreadable):
            usage.read(events)
    event["rate_limit_info"]["isUsingOverage"] = True
    with pytest.raises(LimitReached, match="paid extra usage"):
        usage.read([event])
