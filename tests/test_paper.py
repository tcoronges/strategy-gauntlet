import json
import time

import numpy as np
import pytest

from gauntlet.config import HOUR_MS, bar_ms
from gauntlet.paper import book as books
from gauntlet.paper import broker, kill, live
from gauntlet.paper import db as records
from gauntlet.paper.trader import ACTIVE, KILLED, Trader
from gauntlet.research import judge, ledger

NOW = 1_800_000_000_000


def make_book(bids, asks, t=NOW):
    def side(levels):
        return [{"px": str(p), "sz": str(s), "n": 1} for p, s in levels]

    return {"time": t, "levels": [side(bids), side(asks)]}


DEEP = [(99.9, 1000)], [(100.1, 1000)]


def fill(book, units, volume=1e7, closing=False, now=NOW):
    return books.fill(book, units, 2, volume, closing, now)


def test_buying_walks_up_the_asks():
    r = fill(make_book([(99.9, 5)], [(100, 1), (102, 100)]), 2)
    assert r.price == pytest.approx(101) and r.units == 2


def test_only_a_quarter_of_the_visible_depth_is_taken():
    r = fill(make_book([(99.9, 4)], [(100.1, 5)]), -4)
    assert r.units == pytest.approx(-1) and r.partial


@pytest.mark.parametrize("book, volume, now, reason", [
    (make_book(*DEEP), 1e7, NOW + 4000, "old"),
    (make_book([], DEEP[1]), 1e7, NOW, "empty"),
    (make_book([(101, 1)], [(100, 1)]), 1e7, NOW, "crossed"),
    (make_book(*DEEP), 100, NOW, "dead"),
    (make_book([(95, 100)], [(105, 100)]), 1e7, NOW, "spread"),
])
def test_impossible_fills_are_refused(book, volume, now, reason):
    r = fill(book, 1, volume, now=now)
    assert isinstance(r, books.Refusal) and reason in r.reason


def test_closing_is_allowed_in_a_dead_market_but_never_on_an_old_quote():
    assert isinstance(fill(make_book(*DEEP), 1, 100, closing=True), books.Fill)
    assert isinstance(fill(make_book(*DEEP), 1, 1e7, closing=True, now=NOW + 60_000), books.Refusal)


def open_account(db, expected=()):
    row = ("s", "trial", "code", "strategy", NOW, 300.0, 300.0, 300.0, NOW // 86_400_000, 300.0, ACTIVE, "",
           None, json.dumps({"trade_returns": list(expected)}))
    with db:
        db.execute(f"INSERT INTO accounts VALUES({','.join('?' * 14)})", row)


def equity(db):
    return records.equity_of(db, records.accounts(db)[0])


def make_fill(units, price, mid=None):
    return books.Fill(units, price, mid or price, 0)


def test_round_trip_and_trade_record_agree_with_cash():
    db = records.connect()
    open_account(db)
    broker.apply_fill(db, "s", "X", make_fill(1, 100), NOW)
    broker.mark(db, "s", {"X": 110})
    assert equity(db) == pytest.approx(310 - 0.045)
    broker.pay_funding(db, records.positions(db, "s")[0], NOW + HOUR_MS, 0.001, 110)
    broker.apply_fill(db, "s", "X", make_fill(-1, 120), NOW + 1)
    trade = db.execute("SELECT * FROM trades").fetchone()
    assert trade["pnl"] == pytest.approx(20 - 0.045 - 0.054 - 0.11)
    assert equity(db) == pytest.approx(300 + trade["pnl"])


def test_crossing_zero_closes_one_trade_and_opens_another():
    db = records.connect()
    open_account(db)
    broker.apply_fill(db, "s", "X", make_fill(1, 100), NOW)
    broker.apply_fill(db, "s", "X", make_fill(-3, 110), NOW + 1)
    assert records.positions(db, "s")[0]["units"] == pytest.approx(-2)
    assert db.execute("SELECT pnl FROM trades").fetchone()[0] == pytest.approx(10 - 0.045 - 0.0495)
    assert equity(db) == pytest.approx(310 - 0.045 - 3 * 110 * 4.5e-4)


def test_funding_is_paid_once_even_after_a_restart():
    db = records.connect()
    open_account(db)
    broker.apply_fill(db, "s", "X", make_fill(-1, 100), NOW)
    p = records.positions(db, "s")[0]
    assert broker.pay_funding(db, p, NOW + HOUR_MS, 0.001, 100) == pytest.approx(0.1)
    assert broker.pay_funding(db, p, NOW + HOUR_MS, 0.001, 100) == 0.0


class FakeApi:
    """One coin, a fresh deep book around a price the test controls."""

    price = 100.0
    stale = False

    def contexts(self, dex=""):
        context = {"markPx": self.price, "oraclePx": self.price, "dayNtlVlm": 1e7}
        return [{"name": "X", "szDecimals": 3}], [context]

    def book(self, coin):
        t = int(time.time() * 1000) - (60_000 if self.stale else 0)
        return make_book([(self.price * 0.999, 1e5)], [(self.price * 1.001, 1e5)], t)

    def funding(self, coin, start, end):
        return []


@pytest.fixture
def trader(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    t = Trader(records.connect(), FakeApi())
    open_account(t.db)
    t.mark()
    return t


def decide(trader, targets, age_ms=60_000):
    made = trader.db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    bar = int(time.time() * 1000) - bar_ms() - age_ms - 1000 * made  # every decision needs its own bar
    trader.set_goals(records.accounts(trader.db)[0], bar, targets)
    trader.work_orders()


def test_targets_become_positions_and_unchanged_targets_do_nothing(trader):
    decide(trader, {"X": 0.5})
    units = records.positions(trader.db, "s")[0]["units"]
    assert units == pytest.approx(1.5, abs=0.001)
    trader.api.price = 120.0
    trader.mark()
    decide(trader, {"X": 0.5}, age_ms=50_000)
    assert records.positions(trader.db, "s")[0]["units"] == units


def test_stale_quotes_are_never_filled(trader):
    trader.api.stale = True
    decide(trader, {"X": 0.5})
    assert not records.positions(trader.db, "s")
    order = trader.db.execute("SELECT status, reason FROM orders").fetchone()
    assert order["status"] == "refused" and "old" in order["reason"]


def test_late_decision_may_close_but_not_open(trader):
    decide(trader, {"X": 0.5}, age_ms=HOUR_MS)
    assert not records.positions(trader.db, "s")
    decide(trader, {"X": 0.5})
    decide(trader, {}, age_ms=HOUR_MS)
    assert not records.positions(trader.db, "s")


def test_drawdown_kill_closes_everything_and_is_permanent(trader):
    decide(trader, {"X": 0.5})
    trader.api.price = 45.0
    trader.mark()
    account = records.accounts(trader.db)[0]
    assert account["status"] == KILLED and "peak" in account["reason"]
    records.flush_log(trader.db)
    trader.work_orders()
    assert not records.positions(trader.db, "s")
    trader.api.price = 500.0
    trader.mark()
    assert records.accounts(trader.db)[0]["status"] == KILLED
    assert trader.undecided(0) == []
    assert judge.labels(ledger.read()) == {"s": judge.labels()["s"]}
    assert judge.labels()["s"]["label"] == judge.REJECTED


def test_shortfall_kill_needs_enough_trades_and_a_bad_result():
    expected = list(np.random.default_rng(0).normal(0.01, 0.03, 200))
    assert kill.reason_to_stop(300, 300, 300, [-0.02] * 19, expected) is None
    assert "backtest" in kill.reason_to_stop(300, 300, 300, [-0.02] * 20, expected)
    assert kill.reason_to_stop(300, 300, 300, [0.01] * 20, expected) is None


def test_a_dead_edge_is_noticed_in_the_latest_trades():
    expected = list(np.random.default_rng(0).normal(0.01, 0.02, 200))
    good_then_bad = [0.02] * 100 + [-0.01] * 40
    assert "the last 40" in kill.reason_to_stop(300, 300, 300, good_then_bad, expected)


def test_a_damaged_log_does_not_prevent_a_kill(trader):
    decide(trader, {"X": 0.5})
    ledger.append("note", x=1)
    good = ledger.config.LEDGER.read_text()
    ledger.config.LEDGER.write_text(good.replace('"x": 1', '"x": 2'))
    trader.api.price = 45.0
    trader.mark()
    trader.work_orders()
    assert records.accounts(trader.db)[0]["status"] == KILLED and not records.positions(trader.db, "s")
    with pytest.raises(ledger.Tampered):
        records.flush_log(trader.db)
    ledger.config.LEDGER.write_text(good)
    records.flush_log(trader.db)
    assert judge.labels()["s"]["label"] == judge.REJECTED


def test_missing_last_bar_is_an_error_not_a_decision(monkeypatch):
    from helpers import make_panel

    panel = make_panel(np.array([[1.0, 1.0], [1.0, np.nan]]), coins=("A", "B"))
    monkeypatch.setattr(live.panels, "build", lambda *a: panel)
    with pytest.raises(live.IncompleteData):
        live.recent_panel(0, ["A", "B"])
