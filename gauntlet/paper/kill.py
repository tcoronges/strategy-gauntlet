"""Kill rules. The trader calls `reason_to_stop` every minute and obeys it."""

import numpy as np

from gauntlet.research import thresholds


def shortfall_limit(expected_returns: list[float], trades: int, seed: int = 3) -> float:
    """The total return per unit traded that only a few percent of backtest-like runs fall below."""
    rng = np.random.default_rng(seed)
    draws = rng.choice(np.array(expected_returns), size=(4000, trades)).sum(axis=1)
    return float(np.quantile(draws, thresholds.load()["kill"]["shortfall_percentile"]))


def reason_to_stop(
    equity: float, peak: float, day_start: float, trade_returns: list[float], expected_returns: list[float]
) -> str | None:
    rule = thresholds.load()["kill"]
    drawdown = 1 - equity / peak
    if drawdown >= rule["max_drawdown"]:
        return f"lost {drawdown:.1%} from its peak (limit {rule['max_drawdown']:.0%})"
    day_loss = 1 - equity / day_start
    if day_loss >= rule["max_day_loss"]:
        return f"lost {day_loss:.1%} in one day (limit {rule['max_day_loss']:.0%})"
    n = len(trade_returns)
    if n >= rule["min_round_trips_for_shortfall"] and expected_returns:
        limit, total = shortfall_limit(expected_returns, n), sum(trade_returns)
        if total < limit:
            return f"{n} trades returned {total:+.1%} in total; backtest's worst 5% starts at {limit:+.1%}"
    return None
