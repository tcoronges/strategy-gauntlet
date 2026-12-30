"""The paper trader: frozen rules, live order books, no real money.

Once a minute it marks every account, enforces the kill rules, closes whatever has to be closed and
settles funding. When a 4-hour bar closes it asks each strategy for its targets and works the
resulting orders against fresh order books. All state is in SQLite, so it can stop and restart at any
point. A failure in one step, account or coin never keeps the others from running.
"""

import contextlib
import json
import math
import sqlite3
import time
import traceback
from contextlib import contextmanager

import numpy as np

from gauntlet.config import DAY_MS, HOUR_MS, bar_ms, settings
from gauntlet.data.client import ApiError, Hyperliquid, single_instance
from gauntlet.data.panel import Panel
from gauntlet.engine.sandbox import run_strategy
from gauntlet.engine.simulate import clean_weights
from gauntlet.paper import book as books
from gauntlet.paper import broker, kill, live
from gauntlet.paper import db as records
from gauntlet.report.status import beat
from gauntlet.research import judge, strategies

ACTIVE, KILLED, FINISHED = "active", "killed", "finished"
CANARY = "canary"
MARK_SECONDS = 60
REFRESH_SECONDS = 45       # longest stretch of downloading between two marks
ORDER_SECONDS = 45         # longest stretch of trading between two marks
EQUITY_SECONDS = 600
SETTLE_SECONDS = 20        # let the venue publish a closed bar and its funding first
FUNDING_SECONDS = 20       # longest stretch of asking for funding, and the pause before asking again
FUNDING_WAIT_SECONDS = 300 # how long an order waits for a due funding settlement
STRATEGY_SECONDS = 120     # a strategy that takes longer than this on one live decision has failed
FROZEN_SECONDS = 300       # a feed in which no price has moved for this long is dead
WEIGHT_TOLERANCE = 1e-9


class FrozenFeed(RuntimeError):
    pass


class Trader:
    def __init__(self, db: sqlite3.Connection, api: Hyperliquid):
        self.db, self.api = db, api
        self.market: live.Snapshot | None = None
        self.fresh = False                                # whether the last look at the market worked
        self.moved = 0.0                                  # when any price last changed
        self.next_equity = 0.0
        self.refreshing: tuple[int, list[str]] = (0, [])  # bar, coins still to download
        self.errors: list[str] = []                       # what went wrong in this round
        self.pause = 0.0                                  # seconds until the next round
        self.asked: dict[str, float] = {}                 # when each coin's funding was last asked for
        self.tried: set[tuple] = set()                    # orders tried in this round
        self.failed: dict[str, int] = {}                  # the bar on which a strategy last crashed

    # --- once a minute -------------------------------------------------------------------------

    def look(self) -> None:
        """Fetch the state of every market."""
        self.fresh = False
        fresh = live.snapshot(self.api)
        if self.market is None or fresh.mark != self.market.mark:
            self.moved = time.monotonic()
        if time.monotonic() - self.moved > FROZEN_SECONDS:
            raise FrozenFeed("no price has changed for minutes")
        self.market, self.fresh = fresh, True

    def mark(self) -> None:
        """Mark every account to the venue's mark price and stop any that broke a kill rule."""
        for account in records.accounts(self.db):
            with self.only("mark", account["strategy"]), records.writing(self.db):
                self.mark_account(account["strategy"])
        # Equity at old prices would be written over an earlier moment, perhaps over yesterday's last one.
        if self.fresh and time.monotonic() >= self.next_equity:
            self.next_equity = time.monotonic() + EQUITY_SECONDS
            self.log_equity(self.market.t)

    def mark_account(self, name: str) -> None:
        broker.mark(self.db, name, self.market.mark)
        self.settle_delisted(name)
        account = records.account(self.db, name)
        if account["status"] != ACTIVE:
            broker.close_everything(self.db, name, self.market.t)
            return
        equity, today = records.equity_of(self.db, account), self.market.t // DAY_MS
        peak = max(account["peak"], equity)
        day_start = account["day_start_equity"]
        if account["day"] != today:
            # Yesterday's last equity, so a loss made while the machine was off over midnight counts too.
            midnight = today * DAY_MS
            day_start = records.equity_before(self.db, name, midnight, midnight - DAY_MS) or equity
        self.db.execute(
            "UPDATE accounts SET peak=?, day=?, day_start_equity=? WHERE strategy=?",
            (peak, today, day_start, name),
        )
        backtest = records.expected(account)["trade_returns"]
        if reason := kill.reason_to_stop(equity, peak, day_start, self.trade_returns(name), backtest):
            self.stop(account, reason)

    def log_equity(self, now: int) -> None:
        with records.writing(self.db):
            for account in records.accounts(self.db):
                held = records.positions(self.db, account["strategy"])
                if account["status"] != ACTIVE and not held:
                    continue
                equity = records.equity_of(self.db, account)
                values = [p["units"] * p["mark"] for p in held]
                scale = max(equity, 1e-9)
                self.db.execute(
                    "INSERT OR REPLACE INTO equity VALUES(?,?,?,?,?)",
                    (account["strategy"], now, equity, sum(map(abs, values)) / scale, sum(values) / scale),
                )

    def trade_returns(self, strategy: str) -> list[float]:
        rows = self.db.execute("SELECT pnl, notional FROM trades WHERE strategy=?", (strategy,)).fetchall()
        return [r["pnl"] / r["notional"] for r in rows if r["notional"] > 0]

    def settle_delisted(self, strategy: str) -> None:
        """The venue closes positions in a delisted coin itself, near the oracle price."""
        for p in records.positions(self.db, strategy):
            if p["coin"] in self.market.delisted:
                penalty = 0.99 if p["units"] > 0 else 1.01
                fill = books.Fill(-p["units"], p["mark"] * penalty, p["mark"], 0)
                broker.apply_fill(self.db, strategy, p["coin"], fill, self.market.t)
                self.db.execute("DELETE FROM goals WHERE strategy=? AND coin=?", (strategy, p["coin"]))

    def stop(self, account: sqlite3.Row, reason: str) -> None:
        """Kill a strategy for good: no new orders, and every position is closed."""
        name, now = account["strategy"], int(time.time() * 1000)
        broker.stop(self.db, account, KILLED, reason, now)
        identity = {"strategy": name, "trial": account["trial"], "code": account["code"]}
        records.queue_log(self.db, "kill", **identity, reason=reason)
        if account["kind"] != CANARY:
            reason = f"paper trading: {reason}"
            records.queue_log(self.db, "verdict", **identity, label=judge.REJECTED, reason=reason)
        print(f"KILLED {name}: {reason}", flush=True)

    # --- every hour ----------------------------------------------------------------------------

    def settle_funding(self) -> None:
        """Pay every hourly settlement that happened while a position was open, exactly once."""
        now = int(time.time() * 1000)
        hour = (now - SETTLE_SECONDS * 1000) // HOUR_MS * HOUR_MS
        due: dict[str, list[sqlite3.Row]] = {}
        for account in records.accounts(self.db):
            for p in records.positions(self.db, account["strategy"]):
                if p["last_funding"] < hour:
                    due.setdefault(p["coin"], []).append(p)
        started = time.monotonic()
        for coin, held in sorted(due.items(), key=lambda item: self.asked.get(item[0], -math.inf)):
            if started - self.asked.get(coin, -math.inf) < FUNDING_SECONDS:
                continue
            if time.monotonic() - started > FUNDING_SECONDS:
                self.soon()
                return
            with self.only("funding", coin):
                self.pay_official(coin, held)

    def pay_official(self, coin: str, held: list[sqlite3.Row], retries: int | None = None) -> None:
        """Pay the rates that the venue has published."""
        self.asked[coin] = time.monotonic()
        since, now = min(p["last_funding"] for p in held), int(time.time() * 1000)
        rates = live.funding_records(self.api, coin, since, now, retries)
        with records.writing(self.db):
            for t, rate in rates:
                for p in held:
                    if p["last_funding"] < t:
                        oracle = self.market.oracle.get(coin, p["mark"])
                        broker.pay_funding(self.db, p, t, rate, oracle)

    def estimate_funding(self, position: sqlite3.Row) -> None:
        """Pay everything due now, for an order that cannot wait for the last official rate."""
        name, coin, now = position["strategy"], position["coin"], int(time.time() * 1000)
        if now - position["last_funding"] > 2 * HOUR_MS:  # after a pause most rates are known: ask once
            with contextlib.suppress(ApiError):
                self.pay_official(coin, [position], retries=1)
            position = records.position(self.db, name, coin)
        oracle = self.market.oracle.get(coin, position["mark"])
        with records.writing(self.db):
            for t in range((position["last_funding"] // HOUR_MS + 1) * HOUR_MS, now + 1, HOUR_MS):
                broker.pay_funding(self.db, position, t, self.market.funding.get(coin, 0.0), oracle)

    def soon(self, seconds: float = 1.0) -> None:
        """Work is left that should not wait a whole minute."""
        self.pause = min(self.pause, seconds)

    @contextmanager
    def only(self, step: str, about: str = ""):
        """Report a failure and carry on: one broken coin or strategy must not stop the rest."""
        try:
            yield
        except Exception as e:
            traceback.print_exc()
            self.errors.append(f"{step} {about}".strip() + f": {type(e).__name__}: {e}"[:200])

    # --- when a bar closes ---------------------------------------------------------------------

    def last_closed_bar(self) -> int:
        now = int(time.time() * 1000) - SETTLE_SECONDS * 1000
        return now // bar_ms() * bar_ms() - bar_ms()

    def undecided(self, bar: int) -> list[sqlite3.Row]:
        done = {r[0] for r in self.db.execute("SELECT strategy FROM decisions WHERE bar=?", (bar,))}
        return [a for a in records.accounts(self.db, ACTIVE) if a["strategy"] not in done]

    def decide(self) -> None:
        bar = self.last_closed_bar()
        waiting = [a for a in self.undecided(bar) if a["started"] < bar + bar_ms()]
        if not waiting:
            return
        if self.refreshing[0] != bar:
            self.refreshing = (bar, self.market.live)
        left = live.refresh_history(self.api, self.refreshing[1], time.monotonic() + REFRESH_SECONDS)
        self.refreshing = (bar, left)
        if left:
            self.soon()
            return
        try:
            panel = live.recent_panel(bar, self.market.live)
        except live.IncompleteData:
            self.refreshing = (0, [])  # download everything again
            raise
        self.look()
        started = time.monotonic()
        for account in sorted(waiting, key=lambda a: self.failed.get(a["strategy"]) == bar):
            if time.monotonic() - started > REFRESH_SECONDS:  # a slow strategy must not delay the marks
                self.soon()
                return
            with self.only("decision", account["strategy"]):
                self.decide_account(account, bar, panel)

    def decide_account(self, account: sqlite3.Row, bar: int, panel: Panel) -> None:
        strategy = strategies.load(account["strategy"])
        if strategy.fingerprint != account["code"]:
            with records.writing(self.db):
                self.stop(account, "the rules changed; a changed strategy needs a new name and record")
            return
        try:
            weights = run_strategy(strategy.code, strategy.params, panel, STRATEGY_SECONDS)
            weights = clean_weights(weights, panel)[-1]
        except Exception:
            self.failed[account["strategy"]] = bar
            if self.is_late(bar + bar_ms()):  # tried for long enough; the next bar is a new chance
                with records.writing(self.db):
                    self.log_decision(account["strategy"], bar, "failed", {})
            raise
        targets = {c: float(w) for c, w in zip(panel.coins, weights, strict=True) if w}
        # A bar or funding record we failed to download is no reason to sell. A coin that is really gone
        # is delisted.
        missing = np.isnan(panel.close[-1]) | np.isnan(panel.premium[-1])
        unknown = {c for c, gone in zip(panel.coins, missing, strict=True) if gone}
        self.set_goals(account["strategy"], bar, targets, unknown)

    def is_late(self, since: int) -> bool:
        return time.time() * 1000 - since > settings()["paper"]["signal_grace_seconds"] * 1000

    def log_decision(self, name: str, bar: int, status: str, targets: dict[str, float]) -> None:
        self.db.execute("INSERT INTO decisions VALUES(?,?,?,?,?)",
                        (name, bar, int(time.time() * 1000), status, json.dumps(targets)))

    def set_goals(self, name: str, bar: int, targets: dict[str, float],
                  unknown: set[str] | frozenset[str] = frozenset()) -> None:
        """Turn changed targets into orders. A late decision may only make positions smaller."""
        late = self.is_late(bar + bar_ms())
        with records.writing(self.db):
            account = records.account(self.db, name)
            if account["status"] != ACTIVE:
                return
            equity = records.equity_of(self.db, account)
            rows = self.db.execute("SELECT * FROM goals WHERE strategy=?", (name,)).fetchall()
            old = {g["coin"]: g for g in rows}
            held = {p["coin"]: p["units"] for p in records.positions(self.db, name)}
            kept = sum(abs(units) * self.market.mark.get(coin, 0.0) for coin, units in held.items()
                       if coin in unknown)
            wanted = sum(abs(w) for coin, w in targets.items() if coin not in unknown)
            room = max(settings()["engine"]["max_gross"] - kept / max(equity, 1e-9), 0.0)
            scale = min(1.0, room / wanted) if wanted else 1.0
            for coin in sorted((set(targets) | set(old)) - unknown):
                weight = targets.get(coin, 0.0) * scale
                before = old[coin]["weight"] if coin in old else 0.0
                unfinished = coin in old and old[coin]["pending"]
                if abs(weight - before) <= WEIGHT_TOLERANCE and not unfinished:
                    continue
                if coin not in self.market.live:
                    continue
                units = weight * equity / self.market.mark[coin]
                if late:
                    now_held = held.get(coin, 0.0)
                    if units * now_held <= 0:
                        weight = units = 0.0  # a late change of direction only closes
                    elif abs(units) >= abs(now_held):
                        continue
                self.db.execute(
                    "INSERT OR REPLACE INTO goals VALUES(?,?,?,?,?,1)",
                    (name, coin, weight, units, int(time.time() * 1000)),
                )
            self.log_decision(name, bar, "late" if late else "on time", targets)

    # --- orders --------------------------------------------------------------------------------

    def close_positions(self) -> None:
        self.work_orders("weight=0")

    def open_positions(self) -> None:
        self.work_orders("weight!=0")

    def work_orders(self, which: str) -> None:
        """Try pending orders for a while; the rest waits until every account has been marked again."""
        deadline = time.monotonic() + ORDER_SECONDS
        # Whatever was tried longest ago comes first, so an order that keeps failing cannot starve others.
        # Among the rest, accounts take turns.
        goals = self.db.execute(
            f"SELECT * FROM goals g WHERE pending=1 AND {which} ORDER BY (SELECT MAX(t) FROM orders o "
            "WHERE o.strategy=g.strategy AND o.coin=g.coin), "
            "ROW_NUMBER() OVER (PARTITION BY strategy ORDER BY coin), strategy").fetchall()
        for goal in goals:
            if time.monotonic() > deadline:
                self.soon()
                return
            if tuple(goal) in self.tried:
                continue
            self.tried.add(tuple(goal))
            if goal["weight"] == 0 or not self.is_late(goal["decided"]):
                with self.only("order", f"{goal['strategy']} {goal['coin']}"):
                    self.try_order(goal)

    def try_order(self, goal: sqlite3.Row) -> None:
        name, coin = goal["strategy"], goal["coin"]
        held = records.position(self.db, name, coin)
        if held and self.owes_funding(held):
            if self.may_wait(name):
                self.soon(10)
                return
            self.estimate_funding(held)
        delta = goal["target_units"] - (held["units"] if held else 0.0)
        price = self.market.mark.get(coin) or (held["mark"] if held else 0.0)
        wanted, closing = abs(delta) * price, goal["weight"] == 0
        if delta == 0 or (wanted < settings()["costs"]["min_order_usd"] and not closing):
            with records.writing(self.db):
                self.finish(name, coin)
            return
        time.sleep(settings()["paper"]["order_delay_seconds"])
        try:
            result = books.fill(self.api.book(coin, retries=1), delta, self.market.decimals[coin],
                                self.market.day_volume.get(coin, 0.0), closing)
        except ApiError as e:
            result = books.Refusal(f"no order book: {e}"[:200])
        with records.writing(self.db):
            now_wanted = self.db.execute(
                "SELECT * FROM goals WHERE strategy=? AND coin=?", (name, coin)).fetchone()
            if now_wanted is None or tuple(now_wanted) != tuple(goal):
                return  # the account was stopped, or changed its mind, while this order was on its way
            self.record(goal, 1 if delta > 0 else -1, wanted, result)

    def record(self, goal: sqlite3.Row, side: int, wanted: float, result: books.Fill | books.Refusal) -> None:
        name, coin, now = goal["strategy"], goal["coin"], int(time.time() * 1000)
        if isinstance(result, books.Refusal):
            order = (0.0, None, None, None, 0.0, result.age_ms, "refused", result.reason)
            if result.hopeless:
                self.finish(name, coin)  # the next decision is a new chance
        else:
            fee = broker.apply_fill(self.db, name, coin, result, now)
            status = "partial" if result.partial else "filled"
            order = (result.usd, result.price, result.mid, result.slippage_bps, fee, result.age_ms,
                     status, "")
            if not result.partial:
                self.finish(name, coin)
        self.db.execute(
            "INSERT INTO orders(strategy,decided,t,coin,side,wanted_usd,filled_usd,price,mid,"
            "slippage_bps,fee,quote_age_ms,status,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, goal["decided"], now, coin, side, wanted, *order),
        )

    def owes_funding(self, position: sqlite3.Row) -> bool:
        """Whoever holds at the full hour pays that hour, so the settlement comes before the order."""
        return position["last_funding"] < int(time.time() * 1000) // HOUR_MS * HOUR_MS

    def may_wait(self, name: str) -> bool:
        """Wait a few minutes for the official rate, unless the account has been stopped."""
        into_the_hour = time.time() % 3600
        return records.account(self.db, name)["status"] == ACTIVE and into_the_hour < FUNDING_WAIT_SECONDS

    def finish(self, strategy: str, coin: str) -> None:
        self.db.execute("UPDATE goals SET pending=0 WHERE strategy=? AND coin=?", (strategy, coin))
        self.db.execute("DELETE FROM goals WHERE strategy=? AND coin=? AND weight=0", (strategy, coin))

    # --- the loop --------------------------------------------------------------------------------

    def round(self) -> list[str]:
        """Do everything once. Closing comes before anything that can take long or go wrong."""
        self.errors, self.pause, self.tried = [], MARK_SECONDS, set()
        with self.only("prices"):
            self.look()
        if self.market:
            steps = [self.mark, self.close_positions, self.settle_funding]
            if self.fresh:
                steps += [self.decide, self.close_positions, self.open_positions]
            for step in steps:
                with self.only(step.__name__.replace("_", " ")):
                    step()
        with self.only("trial log"):
            records.flush_log(self.db)
        return self.errors


def run() -> None:
    trader = Trader(records.connect(), Hyperliquid(retries=2, timeout=8.0))
    while True:
        started = time.monotonic()
        errors = trader.round()
        if errors:  # the last good heartbeat gets old and turns health red if this goes on
            beat("paper_error", "; ".join(errors)[:500], ok=False)
        else:
            beat("paper", f"{len(records.accounts(trader.db, ACTIVE))} active accounts")
        time.sleep(max(1.0, trader.pause - (time.monotonic() - started)))


if __name__ == "__main__":
    with single_instance("paper"):
        run()
