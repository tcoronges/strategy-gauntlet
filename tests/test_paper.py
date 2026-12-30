import sqlite3
import time
import types

import numpy as np
import pytest
from helpers import make_panel, open_account

from gauntlet.config import DAY_MS, HOUR_MS, bar_ms
from gauntlet.data.client import ApiError, Hyperliquid, RateBudget
from gauntlet.paper import book as books
from gauntlet.paper import broker, kill, live
from gauntlet.paper import db as records
from gauntlet.paper import trader as traders
from gauntlet.paper.trader import KILLED, Trader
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
    """A few coins, each with a fresh deep book around a price the test controls."""

    def __init__(self, coins=("X",)):
        self.prices = dict.fromkeys(coins, 100.0)
        self.stale, self.broken = False, set()

    def contexts(self, dex=""):
        contexts = [{"markPx": p, "oraclePx": p, "dayNtlVlm": 1e7} for p in self.prices.values()]
        return [{"name": c, "szDecimals": 3} for c in self.prices], contexts

    def book(self, coin, retries=2):
        if coin in self.broken:
            raise ApiError("HTTP 500")
        t, p = int(time.time() * 1000) - (60_000 if self.stale else 0), self.prices[coin]
        return make_book([(p * 0.999, 1e5)], [(p * 1.001, 1e5)], t)

    def funding(self, coin, start, end, retries=None):
        return []


@pytest.fixture
def trader(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(Trader, "owes_funding", lambda self, position: False)
    t = Trader(records.connect(), FakeApi(("X", "Y", "Z")))
    open_account(t.db)
    t.look()
    t.mark()
    return t


def decide(trader, targets, age_ms=60_000, name="s"):
    made = trader.db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    bar = int(time.time() * 1000) - bar_ms() - age_ms - 1000 * made  # every decision needs its own bar
    trader.set_goals(name, bar, targets)
    trader.tried.clear()  # as every round does; orders made in the same millisecond look alike
    trader.close_positions()
    trader.open_positions()


def set_price(trader, price, coin="X"):
    trader.api.prices[coin] = price
    trader.look()
    trader.mark()


def held(trader, name="s"):
    return {p["coin"]: p["units"] for p in records.positions(trader.db, name)}


def test_targets_become_positions_and_unchanged_targets_do_nothing(trader):
    decide(trader, {"X": 0.5})
    units = records.positions(trader.db, "s")[0]["units"]
    assert units == pytest.approx(1.5, abs=0.001)
    set_price(trader, 120.0)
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
    set_price(trader, 45.0)
    account = records.accounts(trader.db)[0]
    assert account["status"] == KILLED and "peak" in account["reason"]
    records.flush_log(trader.db)
    trader.close_positions()
    assert not records.positions(trader.db, "s")
    set_price(trader, 500.0)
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
    set_price(trader, 45.0)
    trader.close_positions()
    assert records.accounts(trader.db)[0]["status"] == KILLED and not records.positions(trader.db, "s")
    with pytest.raises(ledger.Tampered):
        records.flush_log(trader.db)
    ledger.config.LEDGER.write_text(good)
    records.flush_log(trader.db)
    assert judge.labels()["s"]["label"] == judge.REJECTED


def test_missing_last_bar_is_an_error_not_a_decision(monkeypatch):
    panel = make_panel(np.array([[1.0, 1.0], [1.0, np.nan]]), coins=("A", "B"))
    monkeypatch.setattr(live.panels, "build", lambda *a: panel)
    with pytest.raises(live.IncompleteData):
        live.recent_panel(0, ["A", "B"])


# --- one failure must never keep the rest from working ---------------------------------------------


def test_a_coin_without_a_book_does_not_block_the_other_closes(trader):
    decide(trader, {"X": 0.5, "Y": 0.5, "Z": 0.5})
    trader.api.broken = {"X"}
    for coin in "XYZ":
        trader.api.prices[coin] = 60.0
    trader.round()
    assert records.accounts(trader.db)[0]["status"] == KILLED and set(held(trader)) == {"X"}
    trader.api.broken = set()
    trader.round()
    assert not held(trader)


def test_a_crashing_strategy_or_missing_data_does_not_block_a_kill(trader, monkeypatch):
    open_account(trader.db, "other")
    decide(trader, {"X": 0.5})
    trader.api.prices["X"] = 45.0
    monkeypatch.setattr(trader, "decide", lambda: 1 / 0)
    assert "ZeroDivisionError" in trader.round()[0]
    assert not held(trader)


def test_every_account_decides_even_if_one_strategy_fails(trader, monkeypatch):
    open_account(trader.db, "broken", started=0)
    with trader.db:
        trader.db.execute("UPDATE accounts SET started=1")
    panel = make_panel(np.ones((3, 3)) * 100, coins=("X", "Y", "Z"))
    made = []
    monkeypatch.setattr(live, "refresh_history", lambda *a: [])
    monkeypatch.setattr(live, "recent_panel", lambda *a: panel)

    def decide_account(account, bar, panel):
        if account["strategy"] == "broken":
            raise ValueError("bad strategy")
        made.append(account["strategy"])

    monkeypatch.setattr(trader, "decide_account", decide_account)
    trader.round()
    assert made == ["s"] and any("broken" in e for e in trader.errors)


def test_incomplete_data_is_downloaded_again(trader, monkeypatch):
    with trader.db:
        trader.db.execute("UPDATE accounts SET started=1")
    downloads = []
    monkeypatch.setattr(live, "refresh_history", lambda api, coins, deadline: downloads.append(coins) or [])
    monkeypatch.setattr(live, "recent_panel", lambda *a: (_ for _ in ()).throw(live.IncompleteData("no")))
    trader.round()
    trader.round()
    assert len(downloads) == 2 and downloads[1] == ["X", "Y", "Z"]


def test_an_order_in_flight_when_the_account_is_stopped_is_dropped(trader):
    real = trader.api.book

    def stop_meanwhile(coin, retries):
        other = records.connect()
        with records.writing(other):
            broker.stop(other, records.account(other, "s"), "finished", "done", NOW)
        return real(coin)

    trader.api.book = stop_meanwhile
    decide(trader, {"X": 0.5})
    assert not held(trader)
    decide(trader, {"X": 0.5})
    assert not held(trader) and not records.position(trader.db, "s", "X")


def test_a_stopped_account_always_gets_closing_orders(trader):
    decide(trader, {"X": 0.5})
    with trader.db:
        trader.db.execute("UPDATE accounts SET status='finished'")
        trader.db.execute("DELETE FROM goals")
    trader.round()
    assert not held(trader)


def test_a_late_flip_only_closes_and_a_late_change_never_adds(trader):
    decide(trader, {"X": 0.5})
    set_price(trader, 82.0)
    before = held(trader)["X"]
    decide(trader, {"X": 0.49}, age_ms=HOUR_MS)
    assert held(trader)["X"] == before
    decide(trader, {"X": -0.5}, age_ms=HOUR_MS)
    assert not held(trader)
    decide(trader, {"X": -0.5})
    assert held(trader)["X"] < 0


def test_a_coin_whose_last_bar_is_unknown_keeps_its_position(trader):
    decide(trader, {"X": 0.5})
    trader.set_goals("s", 0, {}, unknown={"X"})
    assert not trader.db.execute("SELECT 1 FROM goals WHERE pending=1").fetchone()


def test_day_loss_counts_from_the_last_equity_before_midnight(trader):
    decide(trader, {"X": 0.5})
    midnight = trader.market.t // DAY_MS * DAY_MS
    with trader.db:
        trader.db.execute("UPDATE accounts SET day=?", (midnight // DAY_MS - 1,))
        trader.db.execute("DELETE FROM equity")
        trader.db.execute("INSERT INTO equity VALUES('s',?,300,0,0)", (midnight - 1,))
    set_price(trader, 70.0)
    assert "one day" in records.accounts(trader.db)[0]["reason"]


def test_a_frozen_feed_is_noticed(trader, monkeypatch):
    clock = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: clock + 400)
    seen = trader.market
    with pytest.raises(traders.FrozenFeed):
        trader.look()
    assert trader.market is seen  # so old prices are not logged under a new time
    trader.api.prices["X"] = 101.0
    trader.look()


def test_no_equity_is_logged_at_old_prices(trader, monkeypatch):
    before = [tuple(r) for r in trader.db.execute("SELECT * FROM equity")]
    trader.next_equity = 0.0
    monkeypatch.setattr(traders.live, "snapshot", lambda api: 1 / 0)
    trader.db.execute("UPDATE accounts SET cash=cash-3")  # such as funding paid after midnight
    trader.db.commit()
    assert trader.round() and not trader.fresh
    assert [tuple(r) for r in trader.db.execute("SELECT * FROM equity")] == before


def test_orders_below_the_minimum_are_refused_unless_they_close_everything():
    thin = make_book([(99.9, 0.3)], [(100.1, 0.3)])
    assert "minimum" in fill(thin, 0.2).reason
    assert isinstance(fill(make_book(*DEEP), -0.05, closing=True), books.Fill)
    assert "minimum" in fill(thin, -0.2, closing=True).reason


def test_a_coin_with_large_lots_is_rounded_to_the_nearest_lot(trader):
    trader.api.contexts = lambda dex="": ([{"name": "X", "szDecimals": 2}],
                                          [{"markPx": 760.0, "oraclePx": 760.0, "dayNtlVlm": 1e7}])
    trader.api.prices["X"] = 760.0
    trader.look()
    decide(trader, {"X": 0.05})  # $15 is 0.0197 coins; one lot is $7.60, below the minimum of $10
    assert held(trader) == {"X": 0.02}
    decide(trader, {})
    assert held(trader) == {}


def test_an_order_that_can_never_work_is_tried_once_per_decision(trader):
    trader.api.contexts = lambda dex="": ([{"name": "X", "szDecimals": 0}],
                                          [{"markPx": 9.0, "oraclePx": 9.0, "dayNtlVlm": 1e7}])
    trader.api.prices["X"] = 9.0
    trader.look()
    decide(trader, {"X": 0.035})  # $10.50 is 1.17 coins; one coin is only $9
    trader.tried.clear()
    trader.open_positions()
    orders = trader.db.execute("SELECT status, reason FROM orders").fetchall()
    assert len(orders) == 1 and "minimum" in orders[0]["reason"] and not held(trader)


def test_rounding_dust_still_closes_the_trade():
    db = records.connect()
    open_account(db)
    broker.apply_fill(db, "s", "X", make_fill(9000.1, 0.01), NOW)
    broker.apply_fill(db, "s", "X", make_fill(-9000.100000000002, 0.01), NOW + 1)
    assert not records.positions(db, "s") and db.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1


def test_the_shortfall_rule_needs_little_memory():
    import tracemalloc

    tracemalloc.start()
    kill.shortfall_limit((0.01, -0.02, 0.03), 3000, 0.005)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 100e6


def test_a_change_is_all_or_nothing():
    db = records.connect()
    with pytest.raises(sqlite3.OperationalError), records.writing(db):
        db.execute("INSERT INTO log_queue(kind, body) VALUES('a','{}')")
        db.execute("INSERT INTO nowhere VALUES(1)")
    assert not db.execute("SELECT 1 FROM log_queue").fetchone()


# --- a slow or failing venue ------------------------------------------------------------------------


def test_failing_calls_do_not_hold_up_a_kill(trader, monkeypatch):
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    monkeypatch.setattr("gauntlet.data.client.post_json", lambda *a: (_ for _ in ()).throw(TimeoutError()))
    client = Hyperliquid(budget=RateBudget(limit=10**6), retries=2)
    with pytest.raises(ApiError):
        client.funding("X", 0, 1)
    assert sum(slept) <= 5
    decide(trader, {"X": 0.5})
    trader.db.execute("UPDATE positions SET last_funding=0")
    trader.db.commit()
    monkeypatch.setattr(trader.api, "funding", client.funding)
    trader.api.prices["X"] = 40.0
    trader.round()
    assert not held(trader)


def test_funding_is_asked_for_at_a_calm_pace(trader, monkeypatch):
    decide(trader, {"X": 0.5})
    trader.db.execute("UPDATE positions SET last_funding=0")
    trader.db.commit()
    calls = []
    monkeypatch.setattr(trader.api, "funding", lambda *a: calls.append(a) or [])
    for _ in range(5):
        trader.settle_funding()
    assert len(calls) == 1


def test_a_stopped_account_closes_at_the_estimated_funding_rate(trader, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(time, "sleep", lambda s: None)
    decide(trader, {"X": 0.5})
    hour = int(time.time() * 1000) // HOUR_MS * HOUR_MS
    with trader.db:
        trader.db.execute("UPDATE positions SET last_funding=?", (hour - 1,))
        trader.db.execute("UPDATE accounts SET status='killed'")
    trader.market.funding["X"] = 0.001
    trader.mark()
    trader.close_positions()
    paid = trader.db.execute("SELECT t, amount FROM funding_paid").fetchall()
    assert not held(trader) and [p["t"] for p in paid] == [hour]
    assert paid[0]["amount"] == pytest.approx(-0.15, rel=0.01)


def test_positions_kept_for_unknown_coins_leave_less_room_for_the_others(trader):
    decide(trader, {"X": 0.5, "Y": 0.5})
    bar = int(time.time() * 1000) - bar_ms()
    trader.set_goals("s", bar, {"X": 0.5, "Z": 2.0}, unknown={"Y"})
    weights = {g["coin"]: g["weight"] for g in trader.db.execute("SELECT * FROM goals")}
    assert weights["X"] + weights["Z"] == pytest.approx(1.5, abs=0.01)


def test_a_loss_over_several_days_off_is_not_a_day_loss(trader):
    decide(trader, {"X": 0.5})
    midnight = trader.market.t // DAY_MS * DAY_MS
    with trader.db:
        trader.db.execute("UPDATE accounts SET day=?", (midnight // DAY_MS - 3,))
        trader.db.execute("DELETE FROM equity")
        trader.db.execute("INSERT INTO equity VALUES('s',?,300,0,0)", (midnight - 2 * DAY_MS,))
    set_price(trader, 70.0)
    assert records.accounts(trader.db)[0]["status"] == traders.ACTIVE


def test_a_refused_order_is_tried_once_per_round(trader):
    decide(trader, {"X": 0.5})
    trader.api.broken = {"X"}
    set_price(trader, 40.0)
    before = trader.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    trader.round()
    assert trader.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == before + 1


def test_a_held_coin_without_a_mark_price_can_still_be_closed(trader, monkeypatch):
    decide(trader, {"X": 0.5})
    contexts = trader.api.contexts

    def no_mark(dex=""):
        universe, rows = contexts()
        rows[0]["markPx"] = None
        return universe, rows

    monkeypatch.setattr(trader.api, "contexts", no_mark)
    with trader.db:
        trader.db.execute("UPDATE accounts SET status='killed'")
    trader.round()
    assert not held(trader)


def test_an_entry_already_in_the_log_is_not_written_again():
    db = records.connect()
    with db:
        records.queue_log(db, "note", about="x")
    row = tuple(db.execute("SELECT * FROM log_queue").fetchone())
    records.flush_log(db)
    with db:
        db.execute("INSERT INTO log_queue VALUES(?,?,?)", row)  # as if the crash came before the commit
    records.flush_log(db)
    assert len(ledger.of_kind("note")) == 1


def delist(trader, coin):
    before = trader.api.contexts
    trader.api.contexts = lambda dex="": (
        [{**u, "isDelisted": u["name"] == coin} for u in before()[0]], before()[1])


def test_a_killed_account_does_not_buy_back_a_delisted_coin(trader):
    decide(trader, {"X": 0.3, "Y": 0.3})
    delist(trader, "X")
    trader.look()
    trader.mark()
    assert set(held(trader)) == {"Y"}
    trader.api.prices["Y"] = 1.0
    for _ in range(3):
        trader.round()
    assert records.account(trader.db, "s")["status"] == traders.KILLED and not held(trader)
    assert not trader.db.execute("SELECT * FROM goals").fetchall()


def test_no_order_is_sent_for_a_delisted_coin(trader):
    delist(trader, "X")
    trader.look()
    decide(trader, {"X": 0.3, "Y": 0.3})
    assert set(held(trader)) == {"Y"}


def test_a_late_funding_record_is_no_reason_to_sell(trader, monkeypatch):
    decide(trader, {"X": 0.3})
    rows = np.full((1, 1), 100.0)
    late = types.SimpleNamespace(coins=("X",), close=rows, premium=np.full((1, 1), np.nan))
    rules = types.SimpleNamespace(code="", params={}, fingerprint=records.account(trader.db, "s")["code"])
    monkeypatch.setattr(traders.strategies, "load", lambda name: rules)
    monkeypatch.setattr(traders, "run_strategy", lambda *a: np.zeros((1, 1)))
    monkeypatch.setattr(traders, "clean_weights", lambda w, panel: w)
    bar = trader.last_closed_bar() + bar_ms()
    trader.decide_account(records.account(trader.db, "s"), bar, late)
    trader.close_positions()
    assert set(held(trader)) == {"X"}


def test_after_a_pause_a_killed_account_pays_the_real_rates(trader):
    now = int(time.time() * 1000)
    open_account(trader.db, "k")
    with records.writing(trader.db):
        broker.apply_fill(trader.db, "k", "X", books.Fill(3.0, 100, 100, 0), now - 10 * HOUR_MS)

    def published(coin, start, end, retries=None):
        hours = range(-(-start // HOUR_MS) * HOUR_MS, end - HOUR_MS, HOUR_MS)
        return [{"time": t, "fundingRate": "0.002"} for t in hours]

    trader.api.funding = published
    trader.look()
    trader.estimate_funding(records.position(trader.db, "k", "X"))
    paid = trader.db.execute("SELECT rate FROM funding_paid ORDER BY t").fetchall()
    assert len(paid) >= 9 and sum(r["rate"] == 0.002 for r in paid) >= len(paid) - 2
    assert records.position(trader.db, "k", "X")["last_funding"] == now // HOUR_MS * HOUR_MS
