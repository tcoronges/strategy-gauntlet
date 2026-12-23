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
    alpha, beta_btc, beta_sp = stats.market_adjusted(0.001 + 0.5 * btc + 0.2 * sp, btc, sp)
    assert (beta_btc, beta_sp) == (pytest.approx(0.5), pytest.approx(0.2))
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
