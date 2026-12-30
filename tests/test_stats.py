import math

import numpy as np
import pytest

from gauntlet.engine import stats


def test_drawdown():
    assert stats.max_drawdown(np.array([0.1, -0.5, 0.2])) == pytest.approx(0.5)
    assert stats.max_drawdown(np.array([0.1, 0.1])) == 0


def test_market_exposure_is_removed():
    rng = np.random.default_rng(0)
    btc, sp = rng.normal(0, 0.03, 400), rng.normal(0, 0.01, 400)
    alpha, betas = stats.market_adjusted(0.001 + 0.5 * btc + 0.2 * sp, np.column_stack([btc, sp]))
    assert betas == pytest.approx([0.5, 0.2])
    assert alpha == pytest.approx(np.full(400, 0.001))


def test_p_value_separates_skill_from_noise():
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 0.01, 400)
    assert stats.p_value_positive(noise - noise.mean()) > 0.4
    assert stats.p_value_positive(noise - noise.mean() + 0.003) < 0.01


def test_p_value_is_honest_about_noise():
    rng = np.random.default_rng(2)
    p = [stats.p_value_positive(rng.normal(0, 0.01, 200)) for _ in range(200)]
    assert np.mean(np.array(p) < 0.05) < 0.11


def test_more_attempts_raise_the_bar():
    rng = np.random.default_rng(3)
    returns = rng.normal(0.0012, 0.01, 500)
    scores = [stats.deflated_sharpe(returns, n) for n in (1, 10, 100)]
    assert scores[0] > scores[1] > scores[2]


def test_deflated_sharpe_for_one_attempt_matches_the_normal_formula():
    rng = np.random.default_rng(4)
    r = rng.normal(0.0005, 0.01, 2000)
    assert stats.deflated_sharpe(r, 1) == pytest.approx(
        stats.NORMAL.cdf(stats.sharpe(r) * math.sqrt(1999)), abs=0.01
    )


def test_days_needed_grows_as_the_edge_shrinks():
    assert stats.days_needed(0.2, 0.05) < stats.days_needed(0.1, 0.05)
    assert stats.days_needed(-0.1, 0.05) == math.inf


def test_small_wins_with_a_rare_crash_do_not_pass_as_skill():
    rng = np.random.default_rng(5)
    passes = 0
    for _ in range(200):
        active, wins = rng.random(230) < 0.3, rng.random(230) < 0.85
        returns = np.where(active, np.where(wins, 0.01, -0.0567), 0.0)  # zero on average
        passes += stats.p_value_positive(returns) <= 0.0167
    assert passes / 200 < 0.05


def test_a_late_look_can_still_be_passed():
    returns = np.random.default_rng(6).normal(0.01, 0.01, 230)
    limit = 0.10 / (30 * 31)
    assert stats.p_value_positive(returns) > limit
    assert stats.p_value_positive(returns, stats.draws_for(limit)) <= limit


def test_a_lost_bankroll_stays_lost():
    for path in ([300, 0, 0, 0], [300, -60, -60, -60], [300, -60, -60], [300, -60, 40]):
        returns = stats.daily_returns(np.array(path, dtype=float), 300.0)
        assert np.prod(1 + returns) - 1 == -1 and np.all(np.abs(returns) <= 1)
