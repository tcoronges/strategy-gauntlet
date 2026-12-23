import numpy as np
import pytest
from helpers import FREE, make_panel

from gauntlet.engine.costs import CostModel
from gauntlet.engine.simulate import simulate

FEE_ONLY = CostModel(fee_bps=10, spread_at_1m=0, spread_power=0, impact_scale=0, impact_power=1, floor_bps=0)


def hold(panel, value, start=0, stop=None):
    w = np.zeros(panel.shape)
    w[start:stop] = value
    return w


def test_long_earns_the_price_move_from_the_next_open():
    panel = make_panel([100, 100, 110, 121])
    r = simulate(panel, hold(panel, 0.5), FREE, bankroll=1000)
    # Decided at the first close, filled at the next open (100), marked at 121.
    assert r.equity[-1] == pytest.approx(1000 + 500 * 0.21)


def test_decision_does_not_earn_the_bar_it_was_made_in():
    panel = make_panel([100, 150, 150, 150])
    r = simulate(panel, hold(panel, 0.5, start=1), FREE, bankroll=1000)
    assert r.equity[-1] == pytest.approx(1000)


def test_short_gains_when_price_falls():
    panel = make_panel([100, 100, 90, 90])
    r = simulate(panel, hold(panel, -0.5), FREE, bankroll=1000)
    assert r.equity[-1] == pytest.approx(1050)


def test_fee_is_charged_on_both_sides():
    panel = make_panel([100.0] * 5)
    r = simulate(panel, hold(panel, 0.5, stop=2), FEE_ONLY, bankroll=1000)
    assert r.equity[-1] == pytest.approx(1000 - 0.5 - 0.5)
    assert r.costs == pytest.approx(1.0)


def test_position_open_at_the_end_pays_to_close():
    panel = make_panel([100.0] * 5)
    r = simulate(panel, hold(panel, 0.5), FEE_ONLY, bankroll=1000)
    assert r.costs == pytest.approx(1.0)
    assert len(r.trades) == 1


def test_longs_pay_positive_funding_and_shorts_receive_it():
    funding = [0, 0.001, 0.001, 0.001]
    panel = make_panel([100.0] * 4, funding=funding)
    long = simulate(panel, hold(panel, 0.5), FREE, bankroll=1000)
    short = simulate(panel, hold(panel, -0.5), FREE, bankroll=1000)
    assert long.funding == pytest.approx(-1.5)
    assert short.funding == pytest.approx(1.5)


def test_trade_results_add_up_to_the_account():
    rng = np.random.default_rng(0)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, (300, 6)), axis=0))
    panel = make_panel(close, funding=rng.normal(0, 1e-4, (300, 6)))
    w = np.repeat(rng.choice([-0.2, 0, 0.2], (60, 6)), 5, axis=0)
    r = simulate(panel, w, CostModel(4.5, 3, 0.4, 10, 0.4, 0.5), bankroll=300)
    assert sum(t.pnl for t in r.trades) == pytest.approx(r.equity[-1] - 300)
    assert sum(t.costs for t in r.trades) == pytest.approx(r.costs)
    assert sum(t.funding for t in r.trades) == pytest.approx(r.funding)


def test_flipping_from_long_to_short_makes_two_trades():
    panel = make_panel([100, 100, 110, 110, 99, 99])
    w = hold(panel, 0.5)
    w[2:] = -0.5
    r = simulate(panel, w, FREE, bankroll=1000)
    assert [t.side for t in r.trades] == [1, -1]
    assert r.trades[0].pnl == pytest.approx(50)
    assert r.trades[1].pnl == pytest.approx(52.5)


def test_order_below_venue_minimum_is_not_sent():
    panel = make_panel([100, 100, 200, 200])
    r = simulate(panel, hold(panel, 0.02), FREE, bankroll=300)
    assert not r.trades


def test_liquidation_uses_the_worst_price_inside_the_bar():
    # The short closes flat but doubles against us inside the bar.
    panel = make_panel([100.0] * 4, high=[100, 100, 300, 100])
    r = simulate(panel, hold(panel, -0.5), FREE, bankroll=1000)
    assert r.liquidations == 1
    assert r.equity[-1] < 100


def test_delisted_coin_is_closed_at_its_last_price_with_a_penalty():
    close = np.full((12, 2), 100.0)
    close[4:, 1] = np.nan
    panel = make_panel(close)
    w = np.zeros(panel.shape)
    w[:4, 1] = 0.5
    r = simulate(panel, w, FREE, bankroll=1000)
    assert r.equity[-1] == pytest.approx(1000 - 5)


def test_large_orders_fill_over_several_bars():
    panel = make_panel([100.0] * 6, volume=2000.0)
    r = simulate(panel, hold(panel, 0.5), FREE, bankroll=1000)
    assert r.gross[0] == pytest.approx(0.1)   # 5% of $2,000 is $100
    assert r.gross[1] == pytest.approx(0.2)


def test_weights_cannot_exceed_the_hard_limits():
    panel = make_panel(np.full((4, 10), 100.0))
    r = simulate(panel, np.full(panel.shape, 5.0), FREE, bankroll=1000)
    assert r.gross.max() <= 2.0 + 1e-9


def test_late_entry_uses_the_average_price_of_the_bar():
    panel = make_panel([100, 109, 109], open_=[100, 100, 109], high=[100, 112, 109], low=[100, 100, 109])
    r = simulate(panel, hold(panel, 0.5), FREE, bankroll=1000, late=True)
    average = (112 + 100 + 109) / 3
    assert r.equity[-1] == pytest.approx(1000 + 500 * (109 / average - 1))
