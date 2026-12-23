"""Open a paper account for a strategy that earned one.

    python -m gauntlet.paper.accounts start NAME     # needs a "passed history" verdict
    python -m gauntlet.paper.accounts canary         # opens the pipeline check, which is not a strategy
"""

import json
import sys
import time

from gauntlet.config import DAY_MS, settings
from gauntlet.engine import costs as cost_models
from gauntlet.engine import segments
from gauntlet.engine.evaluate import evaluate, make_weights
from gauntlet.engine.stats import days_needed
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE, CANARY
from gauntlet.research import judge, strategies, thresholds

CANARY_NAME = "pipeline_canary"


class NotAllowed(RuntimeError):
    pass


def expectation(strategy: strategies.Strategy) -> dict:
    """What the backtest says paper trading should look like."""
    history = segments.development()
    e = evaluate(make_weights(strategy.code, strategy.params, history), history, cost_models.load())
    needed = days_needed(e.metrics.alpha_sharpe, thresholds.load()["forward"]["max_p_value"])
    return {
        "trade_returns": [round(float(r), 6) for r in e.trade_returns()],
        "mean_trade_return": float(e.trade_returns().mean()) if len(e.trades) else 0.0,
        "trades_per_day": len(e.trades) / e.metrics.days,
        "daily_return": float(e.returns.mean()),
        "daily_deviation": float(e.returns.std()),
        "days_needed": needed if needed != float("inf") else None,
    }


def open_account(strategy: strategies.Strategy, kind: str, expected: dict) -> None:
    now, bankroll = int(time.time() * 1000), settings()["paper"]["bankroll_usd"]
    trial = strategies.trial_id(strategy)
    identity = {"strategy": strategy.name, "trial": trial, "code": strategy.fingerprint}
    db = records.connect()
    if existing := records.account(db, strategy.name):
        if (existing["code"], existing["status"]) != (strategy.fingerprint, ACTIVE):
            raise NotAllowed(f"{strategy.name} already has a record; a new attempt needs a new name")
        records.flush_log(db)  # opened before, but a crash came before the log entry
        return
    summary = {k: v for k, v in expected.items() if k != "trade_returns"}
    with records.writing(db):
        db.execute(
            "INSERT INTO accounts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (strategy.name, trial, strategy.fingerprint, kind, now, bankroll, bankroll, bankroll,
             now // DAY_MS, bankroll, ACTIVE, "", None, json.dumps(expected)),
        )
        records.queue_log(db, "paper_start", **identity, account=kind, bankroll=bankroll, expected=summary)
        if kind != CANARY:
            records.queue_log(db, "verdict", **identity, label=judge.PAPER, reason="paper trading started")
    records.flush_log(db)


def start(name: str) -> None:
    strategy = strategies.load(name)
    label = judge.labels().get(name, {})
    if label.get("label") != judge.PASSED_HISTORY or label["trial"] != strategies.trial_id(strategy):
        raise NotAllowed(f"{name} has not passed history: {label.get('label', 'never tested')}")
    open_account(strategy, "strategy", expectation(strategy))


def start_canary() -> None:
    open_account(strategies.load(CANARY_NAME), CANARY, {"trade_returns": []})


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["start", name]:
            start(name)
        case ["canary"]:
            start_canary()
        case _:
            raise SystemExit(__doc__)
