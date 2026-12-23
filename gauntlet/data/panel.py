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
MAX_BENCHMARK_GAP_MS = 5 * 24 * HOUR_MS  # longest market closure, with some room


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

    def columns(self, order: np.ndarray) -> "Panel":
        names = (f.name for f in fields(self) if f.name not in ("t", "coins"))
        cut = {name: getattr(self, name)[:, order] for name in names}
        return replace(self, **cut, coins=tuple(self.coins[i] for i in order))

    def day_volume(self) -> np.ndarray:
        """Dollar volume over the trailing 24 hours, including the current bar."""
        total = np.cumsum(np.vstack([np.zeros(self.shape[1]), np.nan_to_num(self.volume)]), axis=0)
        first = np.maximum(np.arange(1, len(total)) - BARS_PER_DAY, 0)
        return total[1:] - total[first]


def _read(paths: list[Path], query: str, arguments: tuple) -> list[tuple]:
    rows = []
    for path in paths:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows += db.execute(query, arguments).fetchall()
        db.close()
    return rows


def _fill(rows: list[tuple], column: dict[str, int], shape: tuple[int, int]) -> np.ndarray:
    """Turn rows of (coin, bar number, value, value, ...) into one array per value."""
    rows = [r for r in rows if r[0] in column]
    out = np.full((len(rows[0]) - 2 if rows else 0, *shape), np.nan)
    if rows:
        bars = np.array([r[1] for r in rows])
        coins = np.array([column[r[0]] for r in rows])
        if len(set(zip(bars.tolist(), coins.tolist(), strict=True))) != len(rows):
            raise ValueError("the same bar is stored in more than one database")
        out[:, bars, coins] = np.array([r[2:] for r in rows], dtype=float).T
    return out


def build(paths: list[Path], start: int, end: int) -> Panel:
    """Panel for bars opening in [start, end), reading rows from one or more market databases."""
    step = bar_ms()
    times = np.arange(start, end, step, dtype=np.int64)
    candles = _read(paths, "SELECT coin, (t-?)/?, o, h, l, c, v FROM candles "
                           "WHERE bar='4h' AND t>=? AND t<?", (start, step, start, end))
    # A settlement at hour T belongs to the bar whose close is at or after T: (open, open + 4h].
    funding = _read(paths, "SELECT coin, (t-?-1)/?, SUM(rate), AVG(premium), "
                           "MAX(CASE WHEN (t-?)%?=0 THEN premium END) FROM funding "
                           "WHERE t>? AND t<=? GROUP BY 1, 2", (start, step, start, step, start, end))
    first_funding: dict[str, int] = {}
    for coin, t in _read(paths, "SELECT coin, MIN(t) FROM funding GROUP BY coin", ()):
        first_funding[coin] = min(t, first_funding.get(coin, t))
    coins = tuple(sorted({r[0] for r in candles} & set(first_funding)))
    column = {c: i for i, c in enumerate(coins)}
    shape = (len(times), len(coins))
    if not coins:
        raise ValueError("no market data in this period")
    open_, high, low, close, base_volume = _fill(candles, column, shape)
    volume = base_volume * (high + low + close) / 3
    empty = np.full((3, *shape), np.nan)
    total, premium_mean, last = _fill(funding, column, shape) if funding else empty

    listed = np.array([first_funding[c] + SETTLE_IN_MS for c in coins])
    alive = (times[:, None] >= listed) & np.isfinite(close) & (volume > 0) & np.isfinite(last)
    paid = np.nan_to_num(total)
    return Panel(times, open_, high, low, close, volume, last, premium_mean, paid, alive, coins)


def index_returns(start: np.ndarray, end: np.ndarray) -> np.ndarray:
    """Equal-weight return from each row of `start` to the next row of `end`; missing coins are left out."""
    change = end[1:] / start[:-1] - 1
    count = np.isfinite(change).sum(axis=1)
    return np.nansum(change, axis=1) / np.maximum(count, 1)


def benchmark_series(paths: list[Path], day_ends: np.ndarray) -> np.ndarray:
    """S&P 500 total return index at each day end (midnight UTC after the close)."""
    rows = sorted(_read(paths, "SELECT t, close FROM benchmark", ()))
    stamps = np.array([r[0] for r in rows]) + 24 * HOUR_MS
    index = np.searchsorted(stamps, day_ends, side="right") - 1
    if (index < 0).any():
        raise ValueError("benchmark history does not reach back far enough")
    if (np.asarray(day_ends) - stamps[index]).max() > MAX_BENCHMARK_GAP_MS:
        raise ValueError("benchmark history has a hole or has not been updated")
    return np.array([r[1] for r in rows])[index]
