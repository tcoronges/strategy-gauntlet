"""The paper trader: frozen rules, live order books, no real money.

Once a minute it marks every account and enforces the kill rules. Every hour it settles funding.
When a 4-hour bar closes it asks each strategy for its targets and works the resulting orders
against fresh order books. All state is in SQLite, so it can stop and restart at any point.
"""

import json
import sqlite3
import time

from gauntlet.config import DAY_MS, HOUR_MS, bar_ms, settings
from gauntlet.data.client import ApiError, Hyperliquid, single_instance
from gauntlet.engine.sandbox import run_strategy
from gauntlet.engine.simulate import clean_weights
from gauntlet.paper import book as books
from gauntlet.paper import broker, kill, live
from gauntlet.paper import db as records
from gauntlet.report.status import beat
from gauntlet.research import judge, ledger, strategies

ACTIVE, KILLED = "active", "killed"
CANARY = "canary"
MARK_SECONDS = 60
REFRESH_SECONDS = 45       # longest stretch of downloading between two marks
EQUITY_SECONDS = 600
SETTLE_SECONDS = 20        # let the venue publish a closed bar and its funding first
WEIGHT_TOLERANCE = 1e-9


class Trader:
    def __init__(self, db: sqlite3.Connection, api: Hyperliquid):
        self.db, self.api = db, api
        self.market: live.Snapshot | None = None
        self.next_equity = 0.0
        self.refreshing: tuple[int, list[str]] = (0, [])  # bar, coins still to download

    # --- once a minute -------------------------------------------------------------------------

    def mark(self) -> None:
        """Mark every account to the venue's mark price and stop any that broke a kill rule."""
        self.market = live.snapshot(self.api)
        now = self.market.t
        with self.db:
            for account in records.accounts(self.db):
                name = account["strategy"]
                broker.mark(self.db, name, self.market.mark)
                self.settle_delisted(name)
                if account["status"] != ACTIVE:
                    continue
                account = self.db.execute("SELECT * FROM accounts WHERE strategy=?", (name,)).fetchone()
                equity = records.equity_of(self.db, account)
                today = now // DAY_MS
                day_start = account["day_start_equity"] if account["day"] == today else equity
                peak = max(account["peak"], equity)
                self.db.execute(
                    "UPDATE accounts SET peak=?, day=?, day_start_equity=? WHERE strategy=?",
                    (peak, today, day_start, name),
                )
                backtest = records.expected(account)["trade_returns"]
                reason = kill.reason_to_stop(equity, peak, day_start, self.trade_returns(name), backtest)
                if reason:
                    self.stop(account, reason)
        if time.time() >= self.next_equity:
            self.next_equity = time.time() + EQUITY_SECONDS
            self.log_equity(now)

    def log_equity(self, now: int) -> None:
        with self.db:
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
                self.db.execute(
                    "UPDATE goals SET weight=0, pending=0 WHERE strategy=? AND coin=?", (strategy, p["coin"])
                )

    def stop(self, account: sqlite3.Row, reason: str) -> None:
        """Kill a strategy for good: no new orders, and every position is closed."""
        name, now = account["strategy"], int(time.time() * 1000)
        self.db.execute(
            "UPDATE accounts SET status=?, reason=?, ended=? WHERE strategy=?", (KILLED, reason, now, name)
        )
        self.db.execute(
            "UPDATE goals SET weight=0, target_units=0, pending=1, decided=? WHERE strategy=?", (now, name)
        )
        identity = {"strategy": name, "trial": account["trial"], "code": account["code"]}
        ledger.append("kill", **identity, reason=reason)
        if account["kind"] != CANARY:
            ledger.append("verdict", **identity, label=judge.REJECTED, reason=f"paper trading: {reason}")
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
        for coin, held in due.items():
            rates = live.funding_records(self.api, coin, min(p["last_funding"] for p in held), now)
            with self.db:
                for t, rate in rates:
                    for p in held:
                        if p["last_funding"] < t:
                            broker.pay_funding(self.db, p, t, rate, self.market.oracle[coin])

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
        left = live.refresh_history(self.api, self.refreshing[1], time.time() + REFRESH_SECONDS)
        self.refreshing = (bar, left)
        if left:
            return
        panel = live.recent_panel(bar, self.market.live)
        self.market = live.snapshot(self.api)
        for account in waiting:
            strategy = strategies.load(account["strategy"])
            if strategy.fingerprint != account["code"]:
                with self.db:
                    self.stop(account, "the rules changed; a changed strategy needs a new name and record")
                continue
            weights = clean_weights(run_strategy(strategy.code, strategy.params, panel), panel)[-1]
            targets = {c: float(w) for c, w in zip(panel.coins, weights, strict=True) if w}
            self.set_goals(account, bar, targets)

    def set_goals(self, account: sqlite3.Row, bar: int, targets: dict[str, float]) -> None:
        """Turn changed targets into orders. A late decision may only reduce risk."""
        name, now = account["strategy"], int(time.time() * 1000)
        grace = settings()["paper"]["signal_grace_seconds"] * 1000
        late = now - (bar + bar_ms()) > grace
        with self.db:
            equity = records.equity_of(self.db, account)
            rows = self.db.execute("SELECT * FROM goals WHERE strategy=?", (name,)).fetchall()
            old = {g["coin"]: g for g in rows}
            for coin in sorted(set(targets) | set(old)):
                weight = targets.get(coin, 0.0)
                before = old[coin]["weight"] if coin in old else 0.0
                unfinished = coin in old and old[coin]["pending"]
                if abs(weight - before) <= WEIGHT_TOLERANCE and not unfinished:
                    continue
                reduces = weight == 0 or (weight * before > 0 and abs(weight) < abs(before))
                if (late and not reduces) or coin not in self.market.mark:
                    continue
                units = weight * equity / self.market.mark[coin]
                self.db.execute(
                    "INSERT OR REPLACE INTO goals VALUES(?,?,?,?,?,1)", (name, coin, weight, units, now)
                )
            self.db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?)",
                (name, bar, now, "late" if late else "on time", json.dumps(targets)),
            )

    # --- orders --------------------------------------------------------------------------------

    def work_orders(self) -> None:
        now = int(time.time() * 1000)
        grace = settings()["paper"]["signal_grace_seconds"] * 1000
        for goal in self.db.execute("SELECT * FROM goals WHERE pending=1").fetchall():
            if goal["weight"] == 0 or now - goal["decided"] <= grace:
                self.try_order(goal)

    def try_order(self, goal: sqlite3.Row) -> None:
        name, coin = goal["strategy"], goal["coin"]
        held = self.db.execute(
            "SELECT units FROM positions WHERE strategy=? AND coin=?", (name, coin)
        ).fetchone()
        delta = goal["target_units"] - (held["units"] if held else 0.0)
        wanted = abs(delta) * self.market.mark.get(coin, 0.0)
        closing = goal["weight"] == 0
        if delta == 0 or (wanted < settings()["costs"]["min_order_usd"] and not closing):
            with self.db:
                self.finish(name, coin)
            return
        time.sleep(settings()["paper"]["order_delay_seconds"])
        result = books.fill(
            self.api.book(coin), delta, self.market.decimals[coin], self.market.day_volume[coin], closing
        )
        now = int(time.time() * 1000)
        with self.db:
            if isinstance(result, books.Refusal):
                order = (0.0, None, None, None, 0.0, result.age_ms, "refused", result.reason)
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
                (name, goal["decided"], now, coin, 1 if delta > 0 else -1, wanted, *order),
            )

    def finish(self, strategy: str, coin: str) -> None:
        self.db.execute("UPDATE goals SET pending=0 WHERE strategy=? AND coin=?", (strategy, coin))
        self.db.execute("DELETE FROM goals WHERE strategy=? AND coin=? AND weight=0", (strategy, coin))


def run() -> None:
    trader = Trader(records.connect(), Hyperliquid())
    while True:
        started = time.time()
        try:
            trader.mark()
            trader.settle_funding()
            trader.decide()
            trader.work_orders()
            beat("paper", f"{len(records.accounts(trader.db, ACTIVE))} active accounts")
        except (ApiError, live.IncompleteData, OSError, ValueError, KeyError) as e:
            print(f"paper trader: {type(e).__name__}: {e}", flush=True)
            beat("paper_error", f"{type(e).__name__}: {e}", ok=False)
        busy = trader.refreshing[1]
        time.sleep(1.0 if busy else max(1.0, MARK_SECONDS - (time.time() - started)))


if __name__ == "__main__":
    with single_instance("paper"):
        run()
