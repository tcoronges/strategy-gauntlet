"""Download history. Resumable: progress is stored per coin, so it can be stopped at any time.

    python -m gauntlet.data.backfill               # bring everything up to date
    python -m gauntlet.data.backfill --shard 0/3   # only a third of the coins (first download)
"""

import argparse
import sqlite3
import time

from gauntlet.config import HOUR_MS, day_ms, locked_range, settings
from gauntlet.data import store
from gauntlet.data.client import ApiError, Hyperliquid, post_json
from gauntlet.data.vault import is_sealed

BARS = {"4h": 4 * HOUR_MS, "1h": HOUR_MS, "1d": 24 * HOUR_MS}
RESERVE = 250  # request weight per minute left free for the recorder and the paper trader


def skip_locked(t: int) -> int:
    """Once the vault is sealed, do not ask for the locked slice again (the database would drop it)."""
    start, end = locked_range()
    return end if start <= t < end and is_sealed() else t


def update_candles(db: sqlite3.Connection, api: Hyperliquid, coin: str, bar: str, now: int) -> None:
    step = BARS[bar]
    since = store.get_progress(db, bar, coin) or day_ms(settings()["data"]["history_start"])
    since = skip_locked(since)
    last_complete = now // step * step - step
    if since > last_complete:
        return
    rows = [r for r in api.candles(coin, bar, since, now) if r["t"] <= last_complete]
    store.save_candles(db, coin, bar, rows)
    # Continue after the last bar received, not the last one expected: the venue can lag.
    store.set_progress(db, bar, coin, rows[-1]["t"] + step if rows else since)
    db.commit()


def update_funding(db: sqlite3.Connection, api: Hyperliquid, coin: str, now: int) -> None:
    since = store.get_progress(db, "funding", coin) or day_ms(settings()["data"]["history_start"])
    while (since := skip_locked(since)) < now - HOUR_MS:
        rows = api.funding(coin, since, now)
        store.save_funding(db, coin, rows)
        since = rows[-1]["time"] + 1 if rows else since
        store.set_progress(db, "funding", coin, since)
        db.commit()
        if len(rows) < 500:
            return


def update_benchmark(db: sqlite3.Connection, now: int) -> None:
    """Daily closes of the S&P 500 total return index, stamped at midnight UTC of their date."""
    symbol = settings()["data"]["benchmark_symbol"].replace("^", "%5E")
    start = day_ms(settings()["data"]["history_start"]) // 1000 - 40 * 86400
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    url += f"?period1={start}&period2={now // 1000}&interval=1d"
    result = post_json(url, None)["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    day = 24 * HOUR_MS
    rows = [(t * 1000 // day * day, c) for t, c in zip(result["timestamp"], closes, strict=True) if c]
    today = now // day * day
    db.executemany("INSERT OR REPLACE INTO benchmark VALUES(?,?)", [r for r in rows if r[0] < today])
    db.commit()


def each(coins: list[str], update, failed: list[str], about: str) -> None:
    """One coin that cannot be downloaded must not keep the others from being updated."""
    for coin in coins:
        try:
            update(coin, int(time.time() * 1000))
        except ApiError as e:
            failed.append(f"{coin} {about}: {e}")
    print(f"{about} up to date for {len(coins)} coins, failures so far: {len(failed)}", flush=True)


def run(shard: tuple[int, int] = (0, 1)) -> None:
    db = store.connect()
    api = Hyperliquid(reserve=RESERVE)
    universe, _ = api.contexts()
    gone = {coin for (coin,) in db.execute("SELECT coin FROM coins WHERE delisted=1")}
    store.save_coins(db, universe)
    db.commit()
    update_benchmark(db, int(time.time() * 1000))
    # Keep asking for two weeks after a coin's last row: its last bar may still have been open,
    # and the next few downloads may fail.
    old = int(time.time() * 1000) - 14 * 24 * HOUR_MS
    finished = {c for c in gone if all(0 < (store.get_progress(db, k, c) or 0) < old
                                       for k in (*BARS, "funding"))}
    coins = [u["name"] for i, u in enumerate(universe) if i % shard[1] == shard[0]]
    coins = [c for c in coins if c not in finished]
    failed: list[str] = []
    for bar in BARS:
        each(coins, lambda c, now, bar=bar: update_candles(db, api, c, bar, now), failed, f"{bar} candles")
    each(coins, lambda c, now: update_funding(db, api, c, now), failed, "funding")
    if failed:
        raise ApiError(f"{len(failed)} downloads failed, such as {failed[0]}")
    print("backfill complete", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shard", default="0/1")
    args = parser.parse_args()
    index, count = map(int, args.shard.split("/"))
    run((index, count))
