"""Try to break a strategy that looks good on development history."""

from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from gauntlet.engine.costs import CostModel
from gauntlet.engine.evaluate import Evaluation, evaluate, make_weights
from gauntlet.engine.segments import Segment
from gauntlet.research import thresholds
from gauntlet.research.gates import Check, above, at_least, beats_sp500

CAPACITY_STEPS = (300, 1_000, 3_000, 10_000, 30_000, 100_000, 300_000, 1_000_000)


def best_coin(e: Evaluation) -> str | None:
    return next(iter(e.pnl_by_coin()), None)


def return_without_best_trades(e: Evaluation, count: int, bankroll: float) -> float:
    best = sorted((t.pnl for t in e.trades), reverse=True)[:count]
    return (e.pnl - sum(best)) / bankroll


def positive_quarters(e: Evaluation) -> float:
    """Share of calendar quarters with a positive return, among quarters with any trading."""
    quarters = defaultdict(list)
    for end, r in zip(e.day_ends, e.returns, strict=True):
        day = datetime.fromtimestamp(end / 1000 - 1, UTC)
        quarters[(day.year, (day.month - 1) // 3)].append(r)
    totals = [np.prod(1 + np.array(rs)) - 1 for rs in quarters.values() if np.any(rs)]
    return float(np.mean([t > 0 for t in totals])) if totals else 0.0


def neighbours(params: dict, change: float) -> list[dict]:
    """Each parameter moved up and down on its own; whole numbers move by at least one."""
    out = []
    for name, value in params.items():
        for sign in (-1, 1):
            if isinstance(value, int):
                moved = value + sign * max(1, round(abs(value) * change))
            else:
                moved = value * (1 + sign * change)
            if moved != value:
                out.append({**params, name: moved})
    return out


def capacity(weights: list[np.ndarray], segments: list[Segment], costs: CostModel) -> list[dict]:
    """How the result changes as the bankroll grows."""
    out = []
    for size in CAPACITY_STEPS:
        m = evaluate(weights, segments, costs, bankroll=size).metrics
        out.append({"bankroll": size, "return": round(m.total_return, 4), "beats_sp500": m.beats_sp500})
    return out


def run(
    code: str,
    params: dict,
    weights: list[np.ndarray],
    segments: list[Segment],
    costs: CostModel,
    base: Evaluation,
    bankroll: float,
) -> tuple[list[Check], dict]:
    rule = thresholds.load()["attacks"]
    no_best = evaluate(weights, segments, costs, without_coin=best_coin(base))
    late = evaluate(weights, segments, costs, late=True)
    double = evaluate(weights, segments, costs.times(rule["cost_multiplier"]))
    larger = evaluate(weights, segments, costs, bankroll=rule["capacity_bankroll_usd"])
    moved = []
    for candidate in neighbours(params, rule["neighbour_change"]):
        nearby = make_weights(code, candidate, segments)
        moved.append((candidate, evaluate(nearby, segments, costs).metrics.total_return))
    share_moved = float(np.mean([r > 0 for _, r in moved])) if moved else 1.0
    count = rule["best_trades_removed"]
    checks = [
        above(f"return without the best coin ({best_coin(base)})", no_best.metrics.total_return,
              rule["min_return_without_best_coin"]),
        above(f"return without the best {count} trades", return_without_best_trades(base, count, bankroll),
              rule["min_return_without_best_trades"]),
        above("return with late entry", late.metrics.total_return, rule["min_return_late_entry"]),
        above("return at double cost", double.metrics.total_return, rule["min_return_double_cost"]),
        at_least("share of quarters positive", positive_quarters(base), rule["min_share_positive_quarters"]),
        at_least("share of nearby settings positive", share_moved, rule["min_share_positive_neighbours"]),
        beats_sp500(larger, f"return above the S&P 500 with ${rule['capacity_bankroll_usd']:,.0f}"),
    ]
    details = {
        "neighbours": [
            {"changed": {k: v for k, v in c.items() if v != params[k]}, "return": round(r, 4)}
            for c, r in moved
        ],
        "capacity": capacity(weights, segments, costs),
    }
    return checks, details
