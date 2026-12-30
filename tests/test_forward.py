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


def account_with(daily, trades=60, trade_return=0.01, days_off=()):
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
    marks = [(START + d * DAY_MS + k * 600_000, v) for d, v in enumerate(equity) if d not in days_off
             for k in range(144 if d < days else 1)]
    db.executemany("INSERT INTO equity VALUES('s',?,?,0,0)", marks)
    db.executemany("INSERT INTO trades(strategy,coin,side,opened,closed,notional,pnl,costs,funding) "
                   "VALUES('s','X',1,0,?,60,?,0,0)", [(START + DAY_MS, 60 * trade_return)] * trades)
    db.commit()
    ledger.append("verdict", strategy="s", trial="t", label=judge.PAPER, reason="")
    return db, records.accounts(db)[0]


def good(days, seed=0):
    return np.random.default_rng(seed).normal(0.004, 0.008, days)


def test_a_real_edge_earns_the_label_on_its_judging_day():
    db, account = account_with(good(121))
    f = forward.measure(db, account)
    assert f.days == f.judged_after == 121 and len(f.curve) == len(f.dates) == 122
    assert f.sp500_return == pytest.approx(1.0003**121 - 1, rel=0.02)
    assert forward.decide(db, account) == judge.READY
    assert judge.labels()["s"]["label"] == judge.READY


def test_nothing_is_judged_before_its_day_however_good_it_looks():
    db, account = account_with(good(120))
    assert forward.decide(db, account) is None


def test_days_without_marks_do_not_count():
    db, account = account_with(good(121), days_off=range(20, 60))
    f = forward.measure(db, account)
    assert f.days == 81 and f.days_off == 40
    assert forward.decide(db, account) is None


def test_trades_far_worse_than_the_backtest_end_in_rejection_and_a_closed_account():
    db, account = account_with(good(121), trade_return=0.004)
    assert forward.decide(db, account) == judge.REJECTED
    assert "average trade" in judge.labels()["s"]["reason"]
    assert records.accounts(db)[0]["status"] == "finished"


def test_too_few_trades_postpone_the_judgement_but_not_for_ever():
    db, account = account_with(good(121), trades=10)
    assert forward.decide(db, account) is None
    assert forward.judging_day({"days_needed": 5000}) == 365 and forward.judging_day({"days_needed": 3}) == 90


def test_no_edge_is_rejected_after_a_year():
    db, account = account_with(np.random.default_rng(1).normal(-0.0002, 0.01, 366), trades=10)
    assert forward.decide(db, account) == judge.REJECTED


def test_an_account_killed_during_the_judgement_stays_rejected(monkeypatch):
    db, account = account_with(good(121))
    real = forward.measure

    def killed_meanwhile(db, account):
        result = real(db, account)
        with db:
            db.execute("UPDATE accounts SET status='killed'")
        return result

    monkeypatch.setattr(forward, "measure", killed_meanwhile)
    assert forward.decide(db, account) is None


def test_trades_outside_the_judged_days_do_not_count():
    db, account = account_with(good(121))
    before = forward.measure(db, account)
    for closed in (START - 1, START + 121 * DAY_MS):
        db.execute("INSERT INTO trades(strategy,coin,side,opened,closed,notional,pnl,costs,funding) "
                   "VALUES('s','X',1,0,?,60,1000,0,0)", (closed,))
    after = forward.measure(db, account)
    assert (after.round_trips, after.without_best) == (before.round_trips, before.without_best)
