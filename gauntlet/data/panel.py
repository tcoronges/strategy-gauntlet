"""Market history as aligned arrays: one row per 4-hour bar, one column per coin.

Row i describes the bar that opens at t[i]. Everything in it is known when that bar closes.
Coins appear when Hyperliquid starts settling funding on them (earlier candles are copied from
other venues) and stay in the panel after delisting, so there is no survivorship bias.
"""

import sqlite3
from dataclasses import dataclass, fields, replace
from pathlib import Path

import numpy as np

from gauntlet.config import HOUR_MS, bar_ms

BARS_PER_DAY = 6
SETTLE_IN_MS = 24 * HOUR_MS  # ignore a coin for its first day on the venue


@dataclass(frozen=True)
class Panel:
    t: np.ndarray             # bar open time, ms
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray        # US dollars traded in the bar
    premium: np.ndarray       # perp price over oracle price - 1, average of the bar's last hour
    premium_mean: np.ndarray  # the same, averaged over the whole bar
    funding: np.ndarray       # sum of funding rates settled in the bar; positive means longs pay
    alive: np.ndarray         # tradable at the bar's close
    coins: tuple[str, ...]

    @property
    def shape(self) -> tuple[int, int]:
        return self.close.shape

    def rows(self, start: int, stop: int) -> "Panel":
        cut = {f.name: getattr(self, f.name)[start:stop] for f in fields(self) if f.name != "coins"}
        return replace(self, **cut)

    def day_volume(self) -> np.ndarray:
        """Dollar volume over the trailing 24 hours, including the current bar."""
        total = np.cumsum(np.vstack([np.zeros(self.shape[1]), np.nan_to_num(self.volume)]), axis=0)
        first = np.maximum(np.arange(1, len(total)) - BARS_PER_DAY, 0)
        return total[1:] - total[first]


def build(paths: list[Path], start: int, end: int) -> Panel:
    """Panel for bars opening in [start, end), reading rows from one or more market databases."""
    step = bar_ms()
    times = np.arange(start, end, step, dtype=np.int64)
    candles, funding, first_funding = [], [], {}
    for path in paths:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        candles += db.execute(
            "SELECT coin,t,o,h,l,c,v FROM candles WHERE bar='4h' AND t>=? AND t<?", (start, end)
        ).fetchall()
        funding += db.execute(
            "SELECT coin,t,rate,premium FROM funding WHERE t>? AND t<=?", (start, end)
        ).fetchall()
        for coin, t in db.execute("SELECT coin,MIN(t) FROM funding GROUP BY coin"):
            first_funding[coin] = min(t, first_funding.get(coin, t))
        db.close()
    coins = tuple(sorted({r[0] for r in candles} & set(first_funding)))
    column = {c: i for i, c in enumerate(coins)}
    shape = (len(times), len(coins))

    prices = np.full((5, *shape), np.nan)
    rows = [r for r in candles if r[0] in column]
    ti = np.array([(r[1] - start) // step for r in rows], dtype=int)
    ci = np.array([column[r[0]] for r in rows], dtype=int)
    if rows:
        prices[:, ti, ci] = np.array([r[2:] for r in rows], dtype=float).T
    open_, high, low, close, base_volume = prices
    volume = base_volume * (high + low + close) / 3

    # A settlement at hour T belongs to the bar whose close is at or after T: (open, open + 4h].
    total, premium_sum, count = np.zeros(shape), np.zeros(shape), np.zeros(shape)
    last = np.full(shape, np.nan)
    rows = sorted((r for r in funding if r[0] in column), key=lambda r: r[1])
    if rows:
        fi = np.array([(r[1] - start - 1) // step for r in rows], dtype=int)
        ci = np.array([column[r[0]] for r in rows], dtype=int)
        rate, premium = (np.array([r[k] for r in rows], dtype=float) for k in (2, 3))
        np.add.at(total, (fi, ci), rate)
        np.add.at(premium_sum, (fi, ci), premium)
        np.add.at(count, (fi, ci), 1)
        on_close = np.array([(r[1] - start) % step == 0 for r in rows])
        last[fi[on_close], ci[on_close]] = premium[on_close]
    premium_mean = np.divide(premium_sum, count, out=np.full(shape, np.nan), where=count > 0)

    listed = np.array([first_funding[c] + SETTLE_IN_MS for c in coins])
    alive = (times[:, None] >= listed) & np.isfinite(close) & (volume > 0) & np.isfinite(last)
    return Panel(times, open_, high, low, close, volume, last, premium_mean, total, alive, coins)


def benchmark_series(paths: list[Path], day_ends: np.ndarray) -> np.ndarray:
    """S&P 500 total return index at each day end (midnight UTC after the close)."""
    rows: list[tuple[int, float]] = []
    for path in paths:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows += db.execute("SELECT t,close FROM benchmark").fetchall()
        db.close()
    rows.sort()
    stamps = np.array([r[0] for r in rows]) + 24 * HOUR_MS
    index = np.searchsorted(stamps, day_ends, side="right") - 1
    if (index < 0).any():
        raise ValueError("benchmark history does not reach back far enough")
    return np.array([r[1] for r in rows])[index]
