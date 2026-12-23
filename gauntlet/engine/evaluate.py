"""Run one strategy over one or more segments and summarise the result."""

from dataclasses import dataclass, replace

import numpy as np

from gauntlet.config import settings
from gauntlet.engine import causality, stats
from gauntlet.engine.costs import CostModel
from gauntlet.engine.sandbox import run_strategy
from gauntlet.engine.segments import Segment
from gauntlet.engine.simulate import Result, Trade, simulate


@dataclass
class Evaluation:
    metrics: stats.Metrics
    returns: np.ndarray        # daily bankroll returns, segments joined
    day_ends: np.ndarray
    alpha: np.ndarray          # the same with BTC and S&P exposure removed
    trades: list[Trade]
    costs: float               # dollars
    funding: float
    liquidations: int
    pnl: float

    @property
    def coins(self) -> int:
        return len({t.coin for t in self.trades})

    def pnl_by_coin(self) -> dict[str, float]:
        totals: dict[str, float] = {}
        for t in self.trades:
            totals[t.coin] = totals.get(t.coin, 0.0) + t.pnl
        return dict(sorted(totals.items(), key=lambda kv: -kv[1]))

    def trade_returns(self) -> np.ndarray:
        return np.array([t.pnl / t.notional for t in self.trades if t.notional > 0])

    def summary(self) -> dict:
        per_trade = self.trade_returns()
        coins = self.pnl_by_coin()
        best = next(iter(coins.items()), ("none", 0.0))
        return {
            **self.metrics.as_dict(),
            "round_trips": len(self.trades),
            "coins": self.coins,
            "win_rate": round(float((per_trade > 0).mean()), 4) if len(per_trade) else 0.0,
            "mean_trade_return": round(float(per_trade.mean()), 6) if len(per_trade) else 0.0,
            "worst_trade_return": round(float(per_trade.min()), 6) if len(per_trade) else 0.0,
            "pnl_usd": round(self.pnl, 2),
            "costs_usd": round(self.costs, 2),
            "funding_usd": round(self.funding, 2),
            "liquidations": self.liquidations,
            "best_coin": best[0],
            "best_coin_pnl_usd": round(best[1], 2),
        }


def make_weights(code: str, params: dict, segments: list[Segment], check: bool = False) -> list[np.ndarray]:
    out = []
    for segment in segments:
        weights = run_strategy(code, params, segment.panel)
        if check:
            causality.check(code, params, segment.panel, weights)
        out.append(weights)
    return out


def evaluate(
    weights: list[np.ndarray],
    segments: list[Segment],
    costs: CostModel,
    bankroll: float | None = None,
    late: bool = False,
    without_coin: str | None = None,
) -> Evaluation:
    """Simulate each segment in turn; the bankroll carries over from one to the next."""
    start = equity = bankroll or settings()["engine"]["bankroll_usd"]
    parts: list[tuple[Segment, Result, np.ndarray]] = []
    for w, segment in zip(weights, segments, strict=True):
        if without_coin in segment.panel.coins:
            w = w.copy()
            w[:, segment.panel.coins.index(without_coin)] = 0.0
        # A bankroll below $1 is ruin; keep simulating only to get zero returns.
        result = simulate(segment.panel, w, costs, segment.first, max(equity, 1.0), late, segment.stress)
        daily = stats.daily_returns(result.equity[segment.day_index], max(equity, 1.0))
        equity = result.equity[-1]
        parts.append((segment, result, daily))
    returns = np.concatenate([p[2] for p in parts])
    btc = np.concatenate([s.btc for s in segments])
    sp500 = np.concatenate([s.sp500 for s in segments])
    gross = float(np.concatenate([p[1].gross for p in parts]).mean())
    net = float(np.concatenate([p[1].net for p in parts]).mean())
    return Evaluation(
        metrics=stats.measure(returns, btc, sp500, gross, net),
        returns=returns,
        day_ends=np.concatenate([s.day_ends for s in segments]),
        alpha=stats.market_adjusted(returns, btc, sp500)[0],
        trades=[_dated(t, s) for s, r, _ in parts for t in r.trades],
        costs=sum(p[1].costs for p in parts),
        funding=sum(p[1].funding for p in parts),
        liquidations=sum(p[1].liquidations for p in parts),
        pnl=float(equity - start),
    )


def _dated(trade: Trade, segment: Segment) -> Trade:
    """Replace bar indexes with timestamps so trades from different segments can be compared."""
    t = segment.panel.t
    return replace(trade, start=int(t[trade.start]), end=int(t[trade.end]))
