"""Kill rules. The trader calls `reason_to_stop` every minute and obeys it."""

from functools import lru_cache

import numpy as np

from gauntlet.research import thresholds

TRADES_IN_A_ROW = 5        # trades close together share their luck, so they are drawn together
DRAWS = 20_000
NUMBERS_AT_ONCE = 2_000_000  # keeps memory small however many trades there are


@lru_cache(maxsize=64)
def shortfall_limit(expected_returns: tuple[float, ...], trades: int, share: float, seed: int = 3) -> float:
    """The total return per unit traded that only `share` of backtest-like runs fall below."""
    rng = np.random.default_rng(seed)
    expected = np.array(expected_returns)
    blocks = -(-trades // TRADES_IN_A_ROW)
    batch, totals = max(1, NUMBERS_AT_ONCE // (blocks * TRADES_IN_A_ROW)), []
    for done in range(0, DRAWS, batch):
        starts = rng.integers(0, len(expected), size=(min(batch, DRAWS - done), blocks))
        index = (starts[:, :, None] + np.arange(TRADES_IN_A_ROW)) % len(expected)
        totals.append(expected[index.reshape(len(starts), -1)[:, :trades]].sum(axis=1))
    return float(np.quantile(np.concatenate(totals), share))


def shortfall(trade_returns: list[float], expected_returns: list[float]) -> str | None:
    """Whether all trades together, or the latest ones, are far worse than the backtest allows."""
    rule = thresholds.load()["kill"]
    recent = rule["recent_round_trips"]
    windows = [(trade_returns, "all", rule["shortfall_share"])]
    if len(trade_returns) > recent:
        windows.append((trade_returns[-recent:], "the last", rule["recent_shortfall_share"]))
    for trades, which, share in windows:
        limit = shortfall_limit(tuple(expected_returns), len(trades), share)
        if sum(trades) < limit:
            return (f"{which} {len(trades)} trades returned {sum(trades):+.1%} in total; "
                    f"the backtest's worst {share:.2%} starts at {limit:+.1%}")
    return None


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
    if len(trade_returns) >= rule["min_round_trips_for_shortfall"] and expected_returns:
        return shortfall(trade_returns, expected_returns)
    return None
