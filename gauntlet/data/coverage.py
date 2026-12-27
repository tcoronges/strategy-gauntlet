"""Is the market history complete? Checked before the locked slice is sealed, and every day.

    python -m gauntlet.data.coverage
"""

import sqlite3

from gauntlet.config import HOUR_MS, bar_ms, day_ms, locked_range, settings
from gauntlet.data import store
from gauntlet.data.vault import is_sealed

MAX_MISSING = 0.01      # share of rows that may be missing between a coin's first and last
MAX_MISSING_PER_COIN = 0.05
ESSENTIAL = ("BTC", "ETH")   # every strategy depends on these two
MIN_FRESH = 0.9         # share of live coins that must reach the end of the period
SOURCES = {"4h candles": ("candles", "bar='4h' AND", bar_ms()), "funding": ("funding", "", HOUR_MS)}


def missing_rows(db: sqlite3.Connection, name: str, start: int, end: int) -> dict[str, tuple[int, int, int]]:
    """For each coin: rows expected between its first and last, rows missing, and its last row.

    Once the locked slice is in the vault, its rows are not expected here.
    """
    table, only, step = SOURCES[name]
    rows = db.execute(f"SELECT coin, MIN(t), MAX(t), COUNT(*) FROM {table} "
                      f"WHERE {only} t>=? AND t<? GROUP BY coin", (start, end)).fetchall()
    lock_start, lock_end = locked_range() if is_sealed() else (0, 0)
    found = {}
    for coin, first, last, count in rows:
        locked = max(min(last, lock_end) - max(first, lock_start), 0) // step
        expected = (last - first) // step + 1 - locked
        found[coin] = (expected, expected - count, last)
    return found


def problems(db: sqlite3.Connection, start: int, end: int) -> list[str]:
    coins = dict(db.execute("SELECT coin, delisted FROM coins"))
    live = {c for c, delisted in coins.items() if not delisted}
    out = [] if coins else ["no coins are known"]
    for name, (_, _, step) in SOURCES.items():
        found = missing_rows(db, name, start, end)
        expected, missing = (sum(v[k] for v in found.values()) for k in (0, 1))
        if missing > MAX_MISSING * expected:
            worst = sorted(found, key=lambda c: -found[c][1])[:5]
            out.append(f"{name}: {missing} of {expected} rows missing, most in {', '.join(worst)}")
        for coin, (rows, gone, last) in sorted(found.items()):
            strict = coin in ESSENTIAL
            if gone > (MAX_MISSING if strict else MAX_MISSING_PER_COIN) * rows:
                out.append(f"{name}: {coin} misses {gone} of {rows} rows")
            if strict and last < end - 2 * step:
                out.append(f"{name}: {coin} is not up to date")
        fresh = {c for c in live if c in found and found[c][2] >= end - 2 * step}
        if len(fresh) < MIN_FRESH * len(live):
            out.append(f"{name}: only {len(fresh)} of {len(live)} live coins reach the end")
        kind = "4h" if name.startswith("4h") else name
        never = [c for c in coins if store.get_progress(db, kind, c) is None]
        if never:
            out.append(f"{name}: {len(never)} coins were never downloaded, such as {never[0]}")
    return out


def whole_history(db: sqlite3.Connection) -> list[str]:
    cfg = settings()
    return problems(db, day_ms(cfg["data"]["history_start"]), day_ms(cfg["locked"]["development_end"]))


if __name__ == "__main__":
    found = whole_history(store.connect())
    print("\n".join(found) or "history is complete")
    raise SystemExit(bool(found))
