"""Prove the engine before trusting it.

  1. Random strategies on real history must fail, and must keep failing when trading is free, which
     leaves only the statistics to stop them.
  2. A strategy that peeks at the future must be caught.
  3. A fake edge planted in synthetic prices must be found, and must vanish when it is not planted.
  4. Buying and holding BTC must reproduce BTC's return minus known costs.

The result goes in the permanent log. The judge refuses to work without a pass for the exact
engine version it is using.
"""

import sys

import numpy as np

from gauntlet.config import MARKET_DB, bar_ms, day_ms, settings
from gauntlet.data.panel import Panel
from gauntlet.engine import causality, segments
from gauntlet.engine import costs as cost_models
from gauntlet.engine.evaluate import evaluate, make_weights
from gauntlet.engine.sandbox import run_strategy
from gauntlet.engine.simulate import simulate
from gauntlet.research import gates, ledger, thresholds

RANDOM_STRATEGIES = 60
FIRST_ATTEMPT = 15         # the first idea judged here already counts the attempts made before this project

PEEKING = """
PARAMS = {"size": 0.1}
def weights(panel, p):
    ahead = np.vstack([panel.close[1:], panel.close[-1:]]) / panel.close - 1
    return np.where(panel.alive, p["size"] * np.sign(np.nan_to_num(ahead)), 0.0)
"""

FOLLOW_PREMIUM = """
PARAMS = {"size": 0.1, "entry": 0.004}
def weights(panel, p):
    premium = np.nan_to_num(panel.premium)
    signal = np.where(premium > p["entry"], -1.0, np.where(premium < -p["entry"], 1.0, 0.0))
    return np.where(panel.alive, p["size"] * signal, 0.0)
"""


def random_weights(panel: Panel, rng: np.random.Generator) -> np.ndarray:
    """Hold random long and short positions for random spells, like a strategy with no idea."""
    out = np.zeros(panel.shape)
    hold = int(rng.integers(2, 40))
    size = float(rng.uniform(0.05, 0.3))
    slots = int(rng.integers(2, 9))
    for i in range(0, len(out), hold):
        alive = np.flatnonzero(panel.alive[i])
        if len(alive) >= slots:
            chosen = rng.choice(alive, slots, replace=False)
            out[i : i + hold, chosen] = size * rng.choice([-1, 1], slots)
    return out


def synthetic_panel(edge: float, bars: int = 3000, coins: int = 40, seed: int = 5) -> Panel:
    """Random-walk prices. After an extreme premium the price moves by `edge` in the next bar."""
    rng = np.random.default_rng(seed)
    premium = np.where(rng.random((bars, coins)) < 0.02, rng.choice([-0.006, 0.006], (bars, coins)), 0.0)
    noise = rng.normal(0, 0.012, (bars, coins))
    drift = np.zeros((bars, coins))
    drift[1:] = -np.sign(premium[:-1]) * edge
    close = 10 * np.exp(np.cumsum(noise + drift, axis=0))
    open_ = np.vstack([np.full(coins, 10.0), close[:-1]])
    wiggle = np.abs(rng.normal(0, 0.004, (bars, coins)))
    high, low = np.maximum(open_, close) * (1 + wiggle), np.minimum(open_, close) * (1 - wiggle)
    names = ("BTC", *(f"C{i}" for i in range(1, coins)))
    start = day_ms(settings()["data"]["history_start"])
    return Panel(
        start + np.arange(bars) * bar_ms(), open_, high, low, close, np.full((bars, coins), 5e6),
        premium, premium, np.zeros((bars, coins)), np.ones((bars, coins), dtype=bool), names,
    )


def check_random(history: list[segments.Segment], costs, attempts: int, allowed: int, about: str) -> dict:
    rng = np.random.default_rng(1)
    passes = 0
    for _ in range(RANDOM_STRATEGIES):
        weights = [random_weights(s.panel, rng) for s in history]
        passes += gates.passed(gates.development(evaluate(weights, history, costs), attempts))
    return {"name": f"random strategies that pass {about}", "value": passes, "of": RANDOM_STRATEGIES,
            "passed": passes <= allowed}


def check_peeking(history: list[segments.Segment]) -> dict:
    panel = history[1].panel
    try:
        causality.check(PEEKING, {"size": 0.1}, panel, run_strategy(PEEKING, {"size": 0.1}, panel))
        caught = False
    except causality.LooksAhead:
        caught = True
    return {"name": "strategy that peeks at the future is caught", "value": caught, "passed": caught}


def check_planted(costs, edge: float, should_pass: bool) -> dict:
    panel = synthetic_panel(edge)
    history = [segments.Segment("synthetic", panel, 6, [MARKET_DB])]
    params = {"size": 0.1, "entry": 0.004}
    result = evaluate(make_weights(FOLLOW_PREMIUM, params, history, check=True), history, costs)
    ok = gates.passed(gates.development(result, attempts=20))
    return {"name": f"planted edge of {edge:.1%} per trade {'found' if should_pass else 'not found'}",
            "value": round(result.metrics.total_return, 4), "passed": ok == should_pass}


def check_buy_and_hold(history: list[segments.Segment], costs) -> dict:
    panel = history[0].panel
    column = panel.coins.index("BTC")
    weights = np.zeros(panel.shape)
    weights[:, column] = 0.5
    result = simulate(panel, weights, costs)
    entry = int(np.flatnonzero(panel.alive[:, column])[0]) + 1
    price = panel.close[-1, column] / panel.open[entry, column] - 1
    expected = 300 * (1 + 0.5 * price) + result.funding - result.costs
    error = abs(result.equity[-1] - expected)
    return {"name": "buy and hold matches by hand (error in dollars)", "value": round(error, 6),
            "passed": error < 0.01 and result.costs > 0}


def run() -> bool:
    history, costs = segments.development(), cost_models.load()
    checks = [
        check_random(history, costs, FIRST_ATTEMPT, allowed=0, about="with real costs"),
        check_random(history, costs.times(0), attempts=10, allowed=2, about="with no costs"),
        check_peeking(history),
        check_planted(costs, edge=0.01, should_pass=True),
        check_planted(costs, edge=0.0, should_pass=False),
        check_buy_and_hold(history, costs),
    ]
    ok = all(c["passed"] for c in checks)
    ledger.append("engine_check", engine=thresholds.engine_hash(), passed=ok, checks=checks)
    for c in checks:
        print("PASS" if c["passed"] else "FAIL", c["name"], c["value"])
    return ok


if __name__ == "__main__":
    sys.exit(0 if run() else 1)
