"""The forward test: judge a paper account by the frozen thresholds, and say how long it still needs.

    python -m gauntlet.paper.forward     # judge every active strategy account (run daily)
"""

import sqlite3
import time
from dataclasses import dataclass

import numpy as np

from gauntlet.config import DAY_MS, MARKET_DB, bar_ms, iso
from gauntlet.data import panel as panels
from gauntlet.engine import stats
from gauntlet.paper import broker
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE, CANARY, EQUITY_SECONDS, FINISHED
from gauntlet.research import judge, thresholds
from gauntlet.research.gates import Check, above, at_least, at_most, passed

MARKS_PER_DAY = 86_400 / EQUITY_SECONDS


class MissingData(RuntimeError):
    pass


@dataclass
class Forward:
    days: int                  # days on which the machine was really watching
    days_off: int
    total_return: float
    sp500_return: float
    max_drawdown: float
    round_trips: int
    mean_trade: float
    expected_trade: float
    without_best: float
    p_value: float
    judged_after: int          # days; fixed when the account opened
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


def watched_days(db: sqlite3.Connection, account: sqlite3.Row, ends: np.ndarray) -> int:
    """Days between those midnights with at least half of the expected marks. Days off prove nothing."""
    marks = db.execute("SELECT t/?, COUNT(*) FROM equity WHERE strategy=? AND t>=? AND t<? GROUP BY 1",
                       (DAY_MS, account["strategy"], int(ends[0]), int(ends[-1]))).fetchall()
    return sum(count >= MARKS_PER_DAY / 2 for _, count in marks)


def _daily(values: np.ndarray) -> np.ndarray:
    return values[1:] / values[:-1] - 1


def market_returns(ends: np.ndarray) -> np.ndarray:
    """Daily returns of BTC, the S&P 500 and an equal-weight altcoin index between those midnights."""
    db = sqlite3.connect(f"file:{MARKET_DB}?mode=ro", uri=True)
    rows = db.execute("SELECT coin, t+?, c FROM candles WHERE bar='4h' AND t>=? AND (t+?)%?=0",
                      (bar_ms(), int(ends[0]) - bar_ms(), bar_ms(), DAY_MS)).fetchall()
    db.close()
    coins = {c: i for i, c in enumerate(sorted({r[0] for r in rows} | {"BTC"}))}
    closes = np.full((len(ends), len(coins)), np.nan)
    for coin, t, close in rows:
        day = (t - int(ends[0])) // DAY_MS
        if day < len(ends):
            closes[day, coins[coin]] = close
    if not np.isfinite(closes[:, coins["BTC"]]).all():
        raise MissingData("BTC prices are missing for some of these days")
    btc = closes[:, coins["BTC"]]
    others = np.delete(closes, coins["BTC"], axis=1)
    sp500 = panels.benchmark_series([MARKET_DB], ends)
    return np.column_stack([_daily(btc), _daily(sp500), panels.index_returns(others, others)])


def measure(db: sqlite3.Connection, account: sqlite3.Row) -> Forward | None:
    """Results so far over whole days, or None before two day ends have passed."""
    ends, equity = day_end_equity(db, account)
    if len(ends) < 2:
        return None
    try:
        factors = market_returns(ends)
    except MissingData:  # just after midnight, before the daily download
        ends, equity = ends[:-1], equity[:-1]
        if len(ends) < 2:
            return None
        factors = market_returns(ends)
    returns, sp500 = _daily(equity), factors[:, 1]
    alpha = stats.market_adjusted(returns, factors)[0]
    trades = db.execute("SELECT pnl,notional FROM trades WHERE strategy=? AND closed>=? AND closed<?",
                        (account["strategy"], int(ends[0]), int(ends[-1]))).fetchall()  # the same days
    per_trade = [t["pnl"] / t["notional"] for t in trades if t["notional"] > 0]
    rule, expected = thresholds.load()["forward"], records.expected(account)
    best = sum(sorted((t["pnl"] for t in trades), reverse=True)[: rule["best_trades_removed"]])
    watched = watched_days(db, account, ends)
    return Forward(
        days=watched,
        days_off=len(returns) - watched,
        total_return=float(equity[-1] / equity[0] - 1),
        sp500_return=float(np.prod(1 + sp500) - 1),
        max_drawdown=stats.max_drawdown(returns),
        round_trips=len(trades),
        mean_trade=float(np.mean(per_trade)) if per_trade else 0.0,
        expected_trade=expected.get("mean_trade_return", 0.0),
        without_best=float((equity[-1] - equity[0] - best) / equity[0]),
        p_value=stats.p_value_positive(alpha),
        judged_after=judging_day(expected),
        dates=[iso(int(t))[:10] for t in ends],
        curve=[round(float(v / equity[0]), 6) for v in equity],
        sp500_curve=[1.0, *(round(float(v), 6) for v in np.cumprod(1 + sp500))],
    )


def judging_day(expected: dict) -> int:
    """How many days this strategy must run before its one judgement."""
    rule, needed = thresholds.load()["forward"], expected.get("days_needed")
    return int(np.clip(np.ceil(needed or rule["max_days"]), rule["min_days"], rule["max_days"]))


def checks(f: Forward) -> list[Check]:
    rule = thresholds.load()["forward"]
    return [
        at_least("days", f.days, f.judged_after),
        at_least("round trips", f.round_trips, rule["min_round_trips"]),
        above("return above the S&P 500", f.total_return, round(f.sp500_return, 6)),
        at_most("p-value", f.p_value, rule["max_p_value"]),
        above("return without the best trades", f.without_best, rule["min_return_without_best_trades"]),
        at_least("average trade", f.mean_trade,
                 round(rule["min_share_of_backtest_trade"] * f.expected_trade, 6)),
    ]


def decide(db: sqlite3.Connection, account: sqlite3.Row) -> str | None:
    """Judge an account once, on its fixed day, or later if it still has too few trades by then."""
    f = measure(db, account)
    if f is None or judge.labels().get(account["strategy"], {}).get("label") != judge.PAPER:
        return None
    rule, result = thresholds.load()["forward"], checks(f)
    if f.days < f.judged_after or (f.round_trips < rule["min_round_trips"] and f.days < rule["max_days"]):
        return None
    identity = {k: account[k] for k in ("strategy", "trial", "code")}
    shown = [c.as_dict() for c in result]
    label = judge.READY if passed(result) else judge.REJECTED
    missed = "; ".join(c.name for c in result if not c.passed)
    reason = f"paper trading for {f.days} days: " + (f"failed on {missed}" if missed else "passed")
    with records.writing(db):
        if records.account(db, account["strategy"])["status"] != ACTIVE:
            return None  # the trader stopped it in the meantime, and that is final
        records.queue_log(db, "verdict", **identity, label=label, reason=reason, checks=shown)
        if label == judge.REJECTED:
            broker.stop(db, account, FINISHED, reason, int(time.time() * 1000))
    records.flush_log(db)
    return label


def run() -> None:
    db, failed = records.connect(), []
    records.flush_log(db)
    for account in records.accounts(db, ACTIVE):
        if account["kind"] == CANARY:
            continue
        try:
            if label := decide(db, account):
                print(f"{account['strategy']}: {label}")
        except Exception as e:  # the other accounts are still judged
            failed.append(f"{account['strategy']}: {type(e).__name__}: {e}")
    if failed:
        raise RuntimeError("; ".join(failed))


if __name__ == "__main__":
    run()
