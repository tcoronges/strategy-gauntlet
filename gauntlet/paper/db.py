"""Paper-trading records. One account per strategy; nothing is ever edited after the fact."""

import json
import sqlite3
from pathlib import Path

from gauntlet import config
from gauntlet.research import ledger

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
    strategy TEXT PRIMARY KEY, trial TEXT, code TEXT, kind TEXT, started INTEGER, bankroll REAL,
    cash REAL, peak REAL, day INTEGER, day_start_equity REAL, status TEXT, reason TEXT, ended INTEGER,
    expected TEXT);
CREATE TABLE IF NOT EXISTS positions(
    strategy TEXT, coin TEXT, units REAL, mark REAL, opened INTEGER, side INTEGER, notional REAL,
    pnl REAL, costs REAL, funding REAL, last_funding INTEGER, PRIMARY KEY(strategy, coin));
CREATE TABLE IF NOT EXISTS goals(
    strategy TEXT, coin TEXT, weight REAL, target_units REAL, decided INTEGER, pending INTEGER,
    PRIMARY KEY(strategy, coin));
CREATE TABLE IF NOT EXISTS decisions(
    strategy TEXT, bar INTEGER, made INTEGER, status TEXT, weights TEXT, PRIMARY KEY(strategy, bar));
CREATE TABLE IF NOT EXISTS orders(
    id INTEGER PRIMARY KEY, strategy TEXT, decided INTEGER, t INTEGER, coin TEXT, side INTEGER,
    wanted_usd REAL, filled_usd REAL, price REAL, mid REAL, slippage_bps REAL, fee REAL,
    quote_age_ms INTEGER, status TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS funding_paid(
    strategy TEXT, coin TEXT, t INTEGER, rate REAL, amount REAL, PRIMARY KEY(strategy, coin, t));
CREATE TABLE IF NOT EXISTS trades(
    id INTEGER PRIMARY KEY, strategy TEXT, coin TEXT, side INTEGER, opened INTEGER, closed INTEGER,
    notional REAL, pnl REAL, costs REAL, funding REAL);
CREATE TABLE IF NOT EXISTS equity(
    strategy TEXT, t INTEGER, equity REAL, gross REAL, net REAL, PRIMARY KEY(strategy, t));
CREATE TABLE IF NOT EXISTS comparisons(
    strategy TEXT, t INTEGER, result TEXT, PRIMARY KEY(strategy, t));
CREATE TABLE IF NOT EXISTS log_queue(id INTEGER PRIMARY KEY, kind TEXT, body TEXT);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.PAPER_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.executescript(SCHEMA)
    return db


def accounts(db: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    rows = db.execute("SELECT * FROM accounts ORDER BY started").fetchall()
    return [r for r in rows if status is None or r["status"] == status]


def positions(db: sqlite3.Connection, strategy: str) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM positions WHERE strategy=? ORDER BY coin", (strategy,)).fetchall()


def equity_of(db: sqlite3.Connection, account: sqlite3.Row) -> float:
    return account["cash"] + sum(p["units"] * p["mark"] for p in positions(db, account["strategy"]))


def queue_log(db: sqlite3.Connection, kind: str, **body) -> None:
    """Remember an entry for the trial log. A damaged log must never stop a kill from happening."""
    db.execute("INSERT INTO log_queue(kind, body) VALUES(?,?)", (kind, json.dumps(body)))


def flush_log(db: sqlite3.Connection) -> None:
    """Write queued entries to the trial log. Those that fail stay queued and are tried again."""
    for row in db.execute("SELECT * FROM log_queue ORDER BY id").fetchall():
        ledger.append(row["kind"], **json.loads(row["body"]))
        with db:
            db.execute("DELETE FROM log_queue WHERE id=?", (row["id"],))


def expected(account: sqlite3.Row) -> dict:
    return json.loads(account["expected"])
