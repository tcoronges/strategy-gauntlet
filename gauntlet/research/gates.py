"""Turn results into named pass/fail checks, using only the frozen thresholds."""

from dataclasses import dataclass

from gauntlet.engine import stats
from gauntlet.engine.evaluate import Evaluation
from gauntlet.research import thresholds


@dataclass
class Check:
    name: str
    value: float
    limit: float
    passed: bool

    def as_dict(self) -> dict:
        return {"name": self.name, "value": round(float(self.value), 6), "limit": self.limit,
                "passed": bool(self.passed)}


def at_least(name: str, value: float, limit: float) -> Check:
    return Check(name, value, limit, value >= limit)


def above(name: str, value: float, limit: float) -> Check:
    return Check(name, value, limit, value > limit)


def at_most(name: str, value: float, limit: float) -> Check:
    return Check(name, value, limit, value <= limit)


def beats_sp500(e: Evaluation, name: str = "return above the S&P 500") -> Check:
    return above(name, e.metrics.total_return, round(e.metrics.sp500_return, 6))


def development(e: Evaluation, attempts: int, similarity: float = 0.0) -> list[Check]:
    rule, m = thresholds.load()["development"], e.metrics
    return [
        at_least("round trips", len(e.trades), rule["min_round_trips"]),
        at_least("different coins", e.coins, rule["min_coins"]),
        beats_sp500(e),
        at_most("worst drawdown", m.max_drawdown, rule["max_drawdown"]),
        at_most("exposure to BTC", abs(m.beta_btc), rule["max_abs_beta_btc"]),
        at_most("exposure to the S&P 500", abs(m.beta_sp500), rule["max_abs_beta_sp500"]),
        at_most("exposure to altcoins", abs(m.beta_alts), rule["max_abs_beta_alts"]),
        at_most("similarity to an idea that had its turn", similarity, rule["max_similarity"]),
        at_least(
            f"deflated Sharpe after {attempts} attempts",
            stats.deflated_sharpe(e.alpha, attempts),
            rule["min_deflated_sharpe"],
        ),
    ]


def locked_p_limit(look: int) -> float:
    """The significance the k-th look at the locked slice must reach."""
    return thresholds.load()["locked"]["family_error"] / (look * (look + 1))


def locked(e: Evaluation, no_best_coin: Evaluation, double_cost: Evaluation, look: int) -> list[Check]:
    rule, m, limit = thresholds.load()["locked"], e.metrics, locked_p_limit(look)
    p = stats.p_value_positive(e.alpha, stats.draws_for(limit))
    return [
        at_least("round trips", len(e.trades), rule["min_round_trips"]),
        beats_sp500(e),
        at_most("worst drawdown", m.max_drawdown, rule["max_drawdown"]),
        above("return without the best coin", no_best_coin.metrics.total_return,
              rule["min_return_without_best_coin"]),
        above("return at double cost", double_cost.metrics.total_return, rule["min_return_double_cost"]),
        at_most(f"p-value (look number {look})", p, round(limit, 6)),
    ]


def passed(checks: list[Check]) -> bool:
    return all(c.passed for c in checks)
