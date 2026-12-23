"""SQLite storage for candles, funding, coins and the benchmark."""

import sqlite3
from pathlib import Path

from gauntlet import config
from gauntlet.config import HOUR_MS, locked_range

SCHEMA = """
CREATE TABLE IF NOT EXISTS candles(
    coin TEXT, bar TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, n INTEGER,
    PRIMARY KEY(coin, bar, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS funding(
    coin TEXT, t INTEGER, rate REAL, premium REAL, PRIMARY KEY(coin, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS coins(
    coin TEXT PRIMARY KEY, delisted INTEGER, max_leverage INTEGER, sz_decimals INTEGER);
CREATE TABLE IF NOT EXISTS benchmark(t INTEGER PRIMARY KEY, close REAL);
CREATE TABLE IF NOT EXISTS progress(kind TEXT, coin TEXT, next_t INTEGER, PRIMARY KEY(kind, coin));
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.MARKET_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.executescript(SCHEMA)
    return db


def locked_condition(table: str, column: str = "t") -> str:
    """SQL that selects the locked rows. A settlement on the hour belongs to the bar it closes."""
    start, end = locked_range()
    if table == "funding":
        return f"{column} > {start} AND {column} <= {end}"
    return f"{column} >= {start} AND {column} < {end}"


def refuse_locked_rows(db: sqlite3.Connection) -> None:
    """From now on, silently drop rows of the locked slice, whoever writes them."""
    for table in ("candles", "funding"):
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS locked_{table} BEFORE INSERT ON {table} "
            f"WHEN {locked_condition(table, 'NEW.t')} BEGIN SELECT RAISE(IGNORE); END"
        )


def locked_rows(db: sqlite3.Connection) -> int:
    return sum(
        db.execute(f"SELECT COUNT(*) FROM {table} WHERE {locked_condition(table)}").fetchone()[0]
        for table in ("candles", "funding")
    )


def save_candles(db: sqlite3.Connection, coin: str, bar: str, rows: list[dict]) -> None:
    db.executemany(
        "INSERT OR REPLACE INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
        [(coin, bar, r["t"], *(float(r[k]) for k in "ohlcv"), r["n"]) for r in rows],
    )


def save_funding(db: sqlite3.Connection, coin: str, rows: list[dict]) -> None:
    """Records are stamped a few ms after the hour they settle; store the exact hour."""
    db.executemany(
        "INSERT OR REPLACE INTO funding VALUES(?,?,?,?)",
        [
            (coin, round(r["time"] / HOUR_MS) * HOUR_MS, float(r["fundingRate"]), float(r["premium"]))
            for r in rows
        ],
    )


def save_coins(db: sqlite3.Connection, universe: list[dict]) -> None:
    db.executemany(
        "INSERT OR REPLACE INTO coins VALUES(?,?,?,?)",
        [(u["name"], int(bool(u.get("isDelisted"))), u["maxLeverage"], u["szDecimals"]) for u in universe],
    )


def get_progress(db: sqlite3.Connection, kind: str, coin: str) -> int | None:
    row = db.execute("SELECT next_t FROM progress WHERE kind=? AND coin=?", (kind, coin)).fetchone()
    return row[0] if row else None


def set_progress(db: sqlite3.Connection, kind: str, coin: str, next_t: int) -> None:
    db.execute("INSERT OR REPLACE INTO progress VALUES(?,?,?)", (kind, coin, next_t))


def merge(db: sqlite3.Connection, other: Path) -> None:
    """Copy every row of another market database into this one."""
    db.execute("ATTACH ? AS other", (str(other),))
    for table in ("candles", "funding", "coins", "benchmark"):
        db.execute(f"INSERT OR REPLACE INTO {table} SELECT * FROM other.{table}")
    db.execute("INSERT INTO progress SELECT * FROM other.progress WHERE true "
               "ON CONFLICT(kind, coin) DO UPDATE SET next_t=MAX(next_t, excluded.next_t)")
    db.commit()
    db.execute("DETACH other")
