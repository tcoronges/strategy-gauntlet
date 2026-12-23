import pytest

from gauntlet.engine.calibrate import walk
from gauntlet.engine.costs import CostModel, load


def test_fee_plus_spread_plus_impact():
    model = CostModel(4.5, 3.0, 0.5, 10.0, 0.5, 0.5)
    # $1m a day: 3 bps half spread. $10,000 is 1% of the day: 10 bps of impact.
    assert model.rate(10_000, 1e6) == pytest.approx((4.5 + 3 + 10) / 1e4)


def test_costs_rise_with_size_and_stress_and_fall_with_volume():
    model = load()
    assert model.rate(1000, 1e6) > model.rate(100, 1e6)
    assert model.rate(100, 1e6, 3.0) > model.rate(100, 1e6)
    assert model.rate(100, 1e8) < model.rate(100, 1e6)


def test_double_cost_doubles_everything():
    model = load()
    assert model.times(2).rate(100, 1e6) == pytest.approx(2 * model.rate(100, 1e6))


def test_walking_a_book_averages_the_levels():
    levels = [["100", "1"], ["110", "10"]]
    assert walk(levels, 100) == pytest.approx(100)
    assert walk(levels, 210) == pytest.approx(210 / 2)
    assert walk(levels, 1e6) is None
