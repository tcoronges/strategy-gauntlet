"""The forward test, on accounts whose results are known in advance."""

import json

import numpy as np
import pytest

from gauntlet.config import DAY_MS, bar_ms, day_ms
from gauntlet.data import store
from gauntlet.paper import db as records
from gauntlet.paper import forward
from gauntlet.research import judge, ledger

START = day_ms("2027-01-04")


def account_with(daily, trades=60, trade_return=0.01):
    """An account that made `daily` returns, next to a flat BTC and an S&P 500 rising 0.03% a day."""
    market = store.connect()
    days = len(daily)
    bars = range(START - 5 * DAY_MS, START + days * DAY_MS, bar_ms())
    market.executemany("INSERT INTO candles VALUES('BTC','4h',?,1,1,1,?,1,1)",
                       [(t, 100 + (i % 7)) for i, t in enumerate(bars)])
    market.executemany("INSERT INTO benchmark VALUES(?,?)",
                       [(START + d * DAY_MS, 100 * 1.0003**d) for d in range(-5, days)])
    market.commit()
    db = records.connect()
    expected = json.dumps({"trade_returns": [], "mean_trade_return": 0.01, "days_needed": 120.2})
    db.execute("INSERT INTO accounts VALUES('s','t','c','strategy',?,300,300,300,0,300,'active','',NULL,?)",
               (START, expected))
    equity = 300 * np.cumprod(np.concatenate([[1], 1 + np.asarray(daily)]))
    db.executemany("INSERT INTO equity VALUES('s',?,?,0,0)",
                   [(START + d * DAY_MS, v) for d, v in enumerate(equity)])
    db.executemany("INSERT INTO trades(strategy,coin,side,opened,closed,notional,pnl,costs,funding) "
                   "VALUES('s','X',1,0,1,60,?,0,0)", [(60 * trade_return,)] * trades)
    db.commit()
    ledger.append("verdict", strategy="s", trial="t", label=judge.PAPER, reason="")
    return db, records.accounts(db)[0]


def good(days, seed=0):
    return np.random.default_rng(seed).normal(0.004, 0.008, days)


def test_a_real_edge_earns_the_label_after_enough_days():
    db, account = account_with(good(120))
    f = forward.measure(db, account)
    assert f.days == 120 and f.days_needed == 121 and len(f.curve) == len(f.dates) == 121
    assert f.sp500_return == pytest.approx(1.0003**120 - 1, rel=0.02)
    assert forward.decide(db, account) == judge.READY
    assert judge.labels()["s"]["label"] == judge.READY


def test_the_same_edge_is_not_enough_after_a_month():
    db, account = account_with(good(30))
    assert forward.decide(db, account) is None


def test_trades_far_worse_than_the_backtest_block_the_label():
    db, account = account_with(good(120), trade_return=0.004)
    assert forward.decide(db, account) is None


def test_no_edge_is_given_up_after_a_year():
    db, account = account_with(np.random.default_rng(1).normal(-0.0002, 0.01, 366))
    assert forward.decide(db, account) == judge.REJECTED
