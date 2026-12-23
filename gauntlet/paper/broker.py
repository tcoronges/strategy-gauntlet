"""Account bookkeeping: fills, funding and marks. Every dollar moves through here."""

import sqlite3

from gauntlet.config import settings
from gauntlet.paper.book import Fill

DUST = 1e-9                # share of an order; anything smaller is a rounding error


def apply_fill(db: sqlite3.Connection, strategy: str, coin: str, fill: Fill, t: int) -> float:
    """Update cash and the position for one fill. Returns the fee."""
    fee = fill.usd * settings()["costs"]["taker_fee_bps"] / 1e4
    row = db.execute("SELECT * FROM positions WHERE strategy=? AND coin=?", (strategy, coin)).fetchone()
    units = row["units"] if row else 0.0
    if units and (units > 0) != (fill.units > 0) and abs(fill.units) > abs(units) * (1 + DUST):
        # Crossing through zero: close the old position, then open a new one.
        close = Fill(-units, fill.price, fill.mid, fill.age_ms)
        rest = Fill(fill.units + units, fill.price, fill.mid, fill.age_ms)
        return apply_fill(db, strategy, coin, close, t) + apply_fill(db, strategy, coin, rest, t)

    slippage = abs(fill.units) * abs(fill.price - fill.mid)
    db.execute(
        "UPDATE accounts SET cash = cash - ? - ? WHERE strategy=?", (fill.units * fill.price, fee, strategy)
    )
    after = units + fill.units
    if row is None:
        db.execute(
            "INSERT INTO positions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (strategy, coin, after, fill.price, t, 1 if after > 0 else -1, fill.usd, -fee,
             fee + slippage, 0.0, t),
        )
        return fee
    pnl = row["pnl"] + units * (fill.price - row["mark"]) - fee
    costs = row["costs"] + fee + slippage
    if abs(after) <= DUST * abs(units):
        db.execute(
            "INSERT INTO trades(strategy,coin,side,opened,closed,notional,pnl,costs,funding) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (strategy, coin, row["side"], row["opened"], t, row["notional"], pnl, costs, row["funding"]),
        )
        db.execute("DELETE FROM positions WHERE strategy=? AND coin=?", (strategy, coin))
    else:
        notional = max(row["notional"], abs(after) * fill.price)
        db.execute(
            "UPDATE positions SET units=?, mark=?, pnl=?, costs=?, notional=? WHERE strategy=? AND coin=?",
            (after, fill.price, pnl, costs, notional, strategy, coin),
        )
    return fee


def close_everything(db: sqlite3.Connection, strategy: str, t: int) -> None:
    """Make sure that every position of a stopped account has an order to close it."""
    db.execute("DELETE FROM goals WHERE strategy=? AND weight!=0", (strategy,))
    db.execute(
        "INSERT OR IGNORE INTO goals SELECT strategy, coin, 0, 0, ?, 1 FROM positions WHERE strategy=?",
        (t, strategy),
    )
    db.execute("UPDATE goals SET pending=1 WHERE strategy=?", (strategy,))


def stop(db: sqlite3.Connection, account: sqlite3.Row, status: str, reason: str, t: int) -> None:
    """End an account for good. The trader then closes whatever it still holds."""
    name = account["strategy"]
    db.execute("UPDATE accounts SET status=?, reason=?, ended=? WHERE strategy=?", (status, reason, t, name))
    close_everything(db, name, t)


def mark(db: sqlite3.Connection, strategy: str, prices: dict[str, float]) -> None:
    for p in db.execute("SELECT * FROM positions WHERE strategy=?", (strategy,)).fetchall():
        price = prices.get(p["coin"])
        if price:
            db.execute(
                "UPDATE positions SET mark=?, pnl=pnl+? WHERE strategy=? AND coin=?",
                (price, p["units"] * (price - p["mark"]), strategy, p["coin"]),
            )


def pay_funding(db: sqlite3.Connection, position: sqlite3.Row, t: int, rate: float, oracle: float) -> float:
    """Charge one hourly settlement once. Positive rates mean longs pay shorts."""
    amount = -position["units"] * oracle * rate
    key = (position["strategy"], position["coin"])
    row = (*key, t, rate, amount)
    if not db.execute("INSERT OR IGNORE INTO funding_paid VALUES(?,?,?,?,?)", row).rowcount:
        return 0.0
    db.execute("UPDATE accounts SET cash = cash + ? WHERE strategy=?", (amount, key[0]))
    db.execute(
        "UPDATE positions SET pnl=pnl+?, funding=funding+?, last_funding=? WHERE strategy=? AND coin=?",
        (amount, amount, t, *key),
    )
    return amount
