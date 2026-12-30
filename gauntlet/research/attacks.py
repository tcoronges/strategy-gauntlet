"""Try to break a strategy that looks good on development history."""

from collections import defaultdict
from datetime import UTC, datetime

import numpy as np

from gauntlet.engine.costs import CostModel
from gauntlet.engine.evaluate import Evaluation, evaluate, make_weights
from gauntlet.engine.sandbox import StrategyError
from gauntlet.engine.segments import Segment
from gauntlet.engine.simulate import clean_weights
from gauntlet.research import thresholds
from gauntlet.research.gates import Check, above, at_least, at_most, beats_sp500

HEDGES = ("BTC", "ETH")
REAL_CHANGE = 0.01         # share of all position size that must differ for a setting to matter
CAPACITY_STEPS = (300, 1_000, 3_000, 10_000, 30_000, 100_000, 300_000, 1_000_000)


def is_hedge(coin: str, weights: list[np.ndarray], segments: list[Segment]) -> bool:
    """Whether BTC or ETH is held only to offset the other coins. A BTC/ETH pair is not a hedge."""
    if coin not in HEDGES:
        return False
    own, others = [], []
    for w, segment in zip(weights, segments, strict=True):
        names, w = segment.panel.coins, clean_weights(w, segment.panel)
        own.append(w[:, names.index(coin)])
        others.append(w[:, [c not in HEDGES for c in names]].sum(axis=1))
    a, b = np.concatenate(own), np.concatenate(others)
    size, needed = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    return size <= 1.5 * needed and float(a @ b) <= -0.9 * size * needed


def best_coin(e: Evaluation, weights: list[np.ndarray], segments: list[Segment]) -> str | None:
    """The coin that made the most money, leaving out a coin that is only the hedge."""
    return next((c for c in e.pnl_by_coin() if not is_hedge(c, weights, segments)), None)


def without_coin(
    code: str, params: dict, segments: list[Segment], costs: CostModel, coin: str | None
) -> Evaluation:
    """Run the strategy again without being able to trade that coin, so that its hedge adjusts."""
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


def held(weights: list[np.ndarray], segments: list[Segment]) -> np.ndarray:
    """The positions a strategy really gets, after the hard limits, as one long row."""
    return np.concatenate([clean_weights(w, s.panel).ravel() for w, s in zip(weights, segments, strict=True)])


def differs(a: np.ndarray, b: np.ndarray) -> bool:
    return float(np.abs(a - b).sum()) > REAL_CHANGE * float(np.abs(b).sum())


def only_resizes(a: np.ndarray, b: np.ndarray) -> bool:
    """Whether a is b times one number above zero: the same decisions with more or less money.

    Never trading, or doing the opposite, is a different decision.
    """
    scale = float(a @ b) / max(float(b @ b), 1e-12)
    return scale > 0 and not differs(a, b * scale)


def try_neighbours(
    code: str,
    params: dict,
    weights: list[np.ndarray],
    segments: list[Segment],
    costs: CostModel,
    change: float,
) -> list[dict]:
    """Returns at nearby settings, leaving out those that prove nothing.

    A setting that changes next to nothing proves nothing. Neither does a change of size, unless size is
    all there is to change.
    """
    out, resized, base = [], [], held(weights, segments)
    for candidate in neighbours(params, change):
        name = next(k for k in params if candidate[k] != params[k])
        try:
            nearby = make_weights(code, candidate, segments)
        except StrategyError:  # rules that break when a number moves are as fragile as rules that lose
            out.append({"setting": name, "value": candidate[name], "return": -1.0})
            continue
        now = held(nearby, segments)
        if differs(now, base):
            total = evaluate(nearby, segments, costs).metrics.total_return
            row = {"setting": name, "value": candidate[name], "return": round(total, 4)}
            (resized if only_resizes(now, base) else out).append(row)
    # Size 1 moved down to 0 trades nothing, but it is still a change of size if moving it up is one.
    sizes = {row["setting"] for row in resized}
    fair = [row for row in out if not (row["setting"] in sizes and row["value"] == 0)]
    return fair or resized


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
