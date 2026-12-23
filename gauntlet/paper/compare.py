"""Replay the backtester over the days a paper account has been live and compare the two.

If paper trading does worse than the replay on the same days, the backtester is too kind.

    python -m gauntlet.paper.compare     # run daily, after the market data update
"""

import json
import sqlite3
import time

from gauntlet.config import MARKET_DB, bar_ms, settings
from gauntlet.data import panel as panels
from gauntlet.engine import costs as cost_models
from gauntlet.engine.sandbox import run_strategy
from gauntlet.engine.simulate import simulate
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE
from gauntlet.research import strategies


def replay(account: sqlite3.Row, now: int) -> dict | None:
    """What the backtester would have made since the account opened."""
    strategy = strategies.load(account["strategy"])
    if strategy.fingerprint != account["code"]:
        return None
    step, lookback = bar_ms(), settings()["engine"]["lookback_bars"]
    first_decision = account["started"] // step * step - step  # last bar closed when the account opened
    end = now // step * step
    panel = panels.build([MARKET_DB], first_decision - lookback * step, end)
    first = lookback + 1
    if panel.shape[0] <= first:
        return None
    weights = run_strategy(strategy.code, strategy.params, panel)
    result = simulate(panel, weights, cost_models.load(), first, account["bankroll"])
    return {
        "bars": panel.shape[0] - first,
        "return": round(float(result.equity[-1] / account["bankroll"] - 1), 6),
        "round_trips": len(result.trades),
        "costs_usd": round(result.costs, 4),
        "funding_usd": round(result.funding, 4),
    }


def actual(db: sqlite3.Connection, account: sqlite3.Row) -> dict:
    name = account["strategy"]
    orders = db.execute("SELECT * FROM orders WHERE strategy=?", (name,)).fetchall()
    filled = [o for o in orders if o["filled_usd"]]
    traded = sum(o["filled_usd"] for o in filled)
    trades = db.execute("SELECT COUNT(*) FROM trades WHERE strategy=?", (name,)).fetchone()[0]
    funding = db.execute(
        "SELECT COALESCE(SUM(amount),0) FROM funding_paid WHERE strategy=?", (name,)
    ).fetchone()[0]
    return {
        "return": round(records.equity_of(db, account) / account["bankroll"] - 1, 6),
        "round_trips": trades,
        "fills": len(filled),
        "refused": sum(o["status"] == "refused" for o in orders),
        "costs_usd": round(sum(o["fee"] + o["filled_usd"] * o["slippage_bps"] / 1e4 for o in filled), 4),
        "slippage_bps": round(sum(o["filled_usd"] * o["slippage_bps"] for o in filled) / traded, 3)
        if traded else None,
        "median_quote_age_ms": sorted(o["quote_age_ms"] for o in filled)[len(filled) // 2]
        if filled else None,
        "funding_usd": round(funding, 4),
        "open_positions": len(records.positions(db, name)),
    }


def run() -> None:
    db, now = records.connect(), int(time.time() * 1000)
    for account in records.accounts(db, ACTIVE):
        result = {"paper": actual(db, account), "backtest": replay(account, now)}
        with db:
            db.execute("INSERT OR REPLACE INTO comparisons VALUES(?,?,?)",
                       (account["strategy"], now, json.dumps(result)))
        print(account["strategy"], json.dumps(result))


def latest(db: sqlite3.Connection, strategy: str) -> dict | None:
    row = db.execute(
        "SELECT * FROM comparisons WHERE strategy=? ORDER BY t DESC LIMIT 1", (strategy,)
    ).fetchone()
    return {"t": row["t"], **json.loads(row["result"])} if row else None


if __name__ == "__main__":
    run()
