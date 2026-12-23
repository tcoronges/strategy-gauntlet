"""The forward test: judge a paper account by the frozen thresholds, and say how long it still needs.

    python -m gauntlet.paper.forward     # judge every active strategy account (run daily)
"""

import sqlite3
from dataclasses import dataclass

import numpy as np

from gauntlet.config import DAY_MS, MARKET_DB, iso
from gauntlet.data import panel as panels
from gauntlet.engine import stats
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE, CANARY
from gauntlet.research import judge, ledger, thresholds
from gauntlet.research.gates import Check, above, at_least, at_most, passed


@dataclass
class Forward:
    days: int
    total_return: float
    sp500_return: float
    max_drawdown: float
    round_trips: int
    mean_trade: float
    expected_trade: float
    without_best: float
    p_value: float
    days_needed: int | None
    dates: list[str]
    curve: list[float]
    sp500_curve: list[float]


def day_end_equity(db: sqlite3.Connection, account: sqlite3.Row) -> tuple[np.ndarray, np.ndarray]:
    """Equity at each midnight UTC since the first full day. Days with missing marks reuse the last one."""
    rows = db.execute(
        "SELECT t,equity FROM equity WHERE strategy=? ORDER BY t", (account["strategy"],)
    ).fetchall()
    if not rows:
        return np.array([], dtype=np.int64), np.array([])
    first = -(-account["started"] // DAY_MS) * DAY_MS
    ends = np.arange(first, rows[-1]["t"] + 1, DAY_MS, dtype=np.int64)
    index = np.searchsorted([r["t"] for r in rows], ends, side="right") - 1
    keep = index >= 0
    return ends[keep], np.array([rows[i]["equity"] for i in index[keep]])


def _daily(values: np.ndarray) -> np.ndarray:
    return values[1:] / values[:-1] - 1


def btc_closes(ends: np.ndarray) -> np.ndarray:
    db = sqlite3.connect(f"file:{MARKET_DB}?mode=ro", uri=True)
    rows = db.execute(
        "SELECT t,c FROM candles WHERE coin='BTC' AND bar='4h' AND t>=? ORDER BY t",
        (int(ends[0]) - 2 * DAY_MS,),
    ).fetchall()
    db.close()
    closes = np.array([r[0] for r in rows]) + DAY_MS // 6
    return np.array([r[1] for r in rows])[np.searchsorted(closes, ends, side="right") - 1]


def measure(db: sqlite3.Connection, account: sqlite3.Row) -> Forward | None:
    """Results so far over whole days, or None before two day ends have passed."""
    ends, equity = day_end_equity(db, account)
    if len(ends) < 2:
        return None
    returns, sp500 = _daily(equity), _daily(panels.benchmark_series([MARKET_DB], ends))
    alpha = stats.market_adjusted(returns, _daily(btc_closes(ends)), sp500)[0]
    trades = db.execute("SELECT pnl,notional FROM trades WHERE strategy=?", (account["strategy"],)).fetchall()
    per_trade = [t["pnl"] / t["notional"] for t in trades if t["notional"] > 0]
    rule, expected = thresholds.load()["forward"], records.expected(account)
    best = sum(sorted((t["pnl"] for t in trades), reverse=True)[: rule["best_trades_removed"]])
    needed = expected.get("days_needed")
    return Forward(
        days=len(returns),
        total_return=float(equity[-1] / equity[0] - 1),
        sp500_return=float(np.prod(1 + sp500) - 1),
        max_drawdown=stats.max_drawdown(returns),
        round_trips=len(trades),
        mean_trade=float(np.mean(per_trade)) if per_trade else 0.0,
        expected_trade=expected.get("mean_trade_return", 0.0),
        without_best=float((equity[-1] - equity[0] - best) / equity[0]),
        p_value=stats.p_value_positive(alpha),
        days_needed=max(rule["min_days"], int(np.ceil(needed))) if needed else None,
        dates=[iso(int(t))[:10] for t in ends],
        curve=[round(float(v / equity[0]), 6) for v in equity],
        sp500_curve=[1.0, *(round(float(v), 6) for v in np.cumprod(1 + sp500))],
    )


def checks(f: Forward) -> list[Check]:
    rule = thresholds.load()["forward"]
    return [
        at_least("days", f.days, rule["min_days"]),
        at_least("round trips", f.round_trips, rule["min_round_trips"]),
        above("return above the S&P 500", f.total_return, round(f.sp500_return, 6)),
        at_most("p-value", f.p_value, rule["max_p_value"]),
        above("return without the best trades", f.without_best, rule["min_return_without_best_trades"]),
        at_least("average trade", f.mean_trade,
                 round(rule["min_share_of_backtest_trade"] * f.expected_trade, 6)),
    ]


def decide(db: sqlite3.Connection, account: sqlite3.Row) -> str | None:
    """Give the final label, give up, or keep waiting (None). Judged once a day."""
    f = measure(db, account)
    if f is None or judge.labels().get(account["strategy"], {}).get("label") != judge.PAPER:
        return None
    result = checks(f)
    identity = {k: account[k] for k in ("strategy", "trial", "code")}
    shown = [c.as_dict() for c in result]
    if passed(result):
        ledger.append("verdict", **identity, label=judge.READY, reason="passed paper trading", checks=shown)
        return judge.READY
    if f.days >= thresholds.load()["forward"]["give_up_after_days"]:
        reason = f"no result after {f.days} days of paper trading"
        ledger.append("verdict", **identity, label=judge.REJECTED, reason=reason, checks=shown)
        return judge.REJECTED
    return None


def run() -> None:
    db = records.connect()
    for account in records.accounts(db, ACTIVE):
        if account["kind"] != CANARY and (label := decide(db, account)):
            print(f"{account['strategy']}: {label}")


if __name__ == "__main__":
    run()
