"""Try to break a strategy that looks good on development history."""

from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from gauntlet.engine.costs import CostModel
from gauntlet.engine.evaluate import Evaluation, evaluate, make_weights
from gauntlet.engine.sandbox import StrategyError
from gauntlet.engine.segments import Segment
from gauntlet.research import thresholds
from gauntlet.research.gates import Check, above, at_least, at_most, beats_sp500

CAPACITY_STEPS = (300, 1_000, 3_000, 10_000, 30_000, 100_000, 300_000, 1_000_000)


def is_hedge(coin: str, weights: list[np.ndarray], segments: list[Segment]) -> bool:
    """Whether BTC or ETH is held only to offset everything else."""
    if coin not in ("BTC", "ETH"):
        return False
    own, rest = [], []
    for w, segment in zip(weights, segments, strict=True):
        column = segment.panel.coins.index(coin)
        own.append(w[:, column])
        rest.append(np.nansum(w, axis=1) - w[:, column])
    a, b = np.nan_to_num(np.concatenate(own)), np.nan_to_num(np.concatenate(rest))
    return float(a @ b) <= -0.9 * float(np.linalg.norm(a) * np.linalg.norm(b))


def best_coin(e: Evaluation, weights: list[np.ndarray], segments: list[Segment]) -> str | None:
    """The coin that made the most money, leaving out a coin that is only the hedge."""
    return next((c for c in e.pnl_by_coin() if not is_hedge(c, weights, segments)), None)


def without_coin(
    code: str, params: dict, segments: list[Segment], costs: CostModel, coin: str | None
) -> Evaluation:
    """Run the strategy again in a world without that coin, so that its hedge and its slots adjust."""
    smaller = [s.without(coin) for s in segments]
    return evaluate(make_weights(code, params, smaller), smaller, costs)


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


def try_neighbours(
    code: str,
    params: dict,
    weights: list[np.ndarray],
    segments: list[Segment],
    costs: CostModel,
    change: float,
) -> list[dict]:
    """Returns at nearby settings. A setting that changes no decision says nothing and is left out."""
    out = []
    for candidate in neighbours(params, change):
        name = next(k for k in params if candidate[k] != params[k])
        try:
            nearby = make_weights(code, candidate, segments)
        except StrategyError:  # rules that break when a number moves are as fragile as rules that lose
            out.append({"setting": name, "value": candidate[name], "return": -1.0})
            continue
        if any(not np.array_equal(a, b, equal_nan=True) for a, b in zip(nearby, weights, strict=True)):
            total = evaluate(nearby, segments, costs).metrics.total_return
            out.append({"setting": name, "value": candidate[name], "return": round(total, 4)})
    return out


def knife_edges(moved: list[dict]) -> int:
    """How many settings lose money whichever way they are moved."""
    best: dict[str, float] = {}
    for m in moved:
        best[m["setting"]] = max(m["return"], best.get(m["setting"], -1.0))
    return sum(r <= 0 for r in best.values())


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
    best = best_coin(base, weights, segments)
    no_best = without_coin(code, params, segments, costs, best)
    late = evaluate(weights, segments, costs, late=True)
    double = evaluate(weights, segments, costs.times(rule["cost_multiplier"]))
    larger = evaluate(weights, segments, costs, bankroll=rule["capacity_bankroll_usd"])
    moved = try_neighbours(code, params, weights, segments, costs, rule["neighbour_change"])
    share_moved = float(np.mean([m["return"] > 0 for m in moved])) if moved else 0.0
    count = rule["best_trades_removed"]
    checks = [
        above(f"return without the best coin ({best})", no_best.metrics.total_return,
              rule["min_return_without_best_coin"]),
        above(f"return without the best {count} trades", return_without_best_trades(base, count, bankroll),
              rule["min_return_without_best_trades"]),
        above("return with late entry", late.metrics.total_return, rule["min_return_late_entry"]),
        above("return at double cost", double.metrics.total_return, rule["min_return_double_cost"]),
        at_least("share of quarters positive", positive_quarters(base), rule["min_share_positive_quarters"]),
        at_least("nearby settings that change anything", len(moved), rule["min_neighbours"]),
        at_least("share of nearby settings positive", share_moved, rule["min_share_positive_neighbours"]),
        at_most("settings that lose whichever way they move", knife_edges(moved), rule["max_knife_edges"]),
        beats_sp500(larger, f"return above the S&P 500 with ${rule['capacity_bankroll_usd']:,.0f}"),
    ]
    details = {
        "neighbours": moved,
        "capacity": capacity(weights, segments, costs),
    }
    return checks, details
