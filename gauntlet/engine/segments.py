"""The periods a strategy is tested on.

Development history is everything outside the locked slice: before it, and the months after it
that earlier work had already looked at. The locked slice lives in the vault.
"""

from dataclasses import dataclass
from functools import cached_property

import numpy as np

from gauntlet.config import MARKET_DB, VAULT_DB, bar_ms, day_ms, locked_range, settings
from gauntlet.data import panel as panels
from gauntlet.data import store
from gauntlet.data.panel import Panel
from gauntlet.engine.simulate import stress


@dataclass
class Segment:
    name: str
    panel: Panel
    first: int                 # first bar that may trade; earlier bars are warm-up
    benchmark_paths: list

    @cached_property
    def stress(self) -> np.ndarray:
        return stress(self.panel)

    @cached_property
    def day_index(self) -> np.ndarray:
        """Simulated bars that close at midnight UTC."""
        ends = self.panel.t[self.first :] + bar_ms()
        return np.flatnonzero(ends % (24 * 3_600_000) == 0)

    @cached_property
    def day_ends(self) -> np.ndarray:
        return self.panel.t[self.first :][self.day_index] + bar_ms()

    @cached_property
    def sp500(self) -> np.ndarray:
        """Daily S&P 500 total returns over the same days."""
        starts = np.concatenate([[self.day_ends[0] - 24 * 3_600_000], self.day_ends])
        values = panels.benchmark_series(self.benchmark_paths, starts)
        return values[1:] / values[:-1] - 1

    @cached_property
    def btc(self) -> np.ndarray:
        column = self.panel.close[:, self.panel.coins.index("BTC")]
        path = np.concatenate([[column[self.first - 1]], column[self.first :][self.day_index]])
        return path[1:] / path[:-1] - 1

    @cached_property
    def alts(self) -> np.ndarray:
        """Daily return of an equal-weight index of every live coin except BTC."""
        rows = np.concatenate([[self.first - 1], self.first + self.day_index])
        close = np.delete(self.panel.close[rows], self.panel.coins.index("BTC"), axis=1)
        alive = np.delete(self.panel.alive[rows], self.panel.coins.index("BTC"), axis=1)
        return panels.index_returns(np.where(alive, close, np.nan), close)

    @cached_property
    def factors(self) -> np.ndarray:
        """The markets whose exposure does not count as skill, one column each."""
        return np.column_stack([self.btc, self.sp500, self.alts])

    def without(self, coin: str) -> "Segment":
        """The same period in a world where one coin never existed."""
        if coin not in self.panel.coins:
            return self
        keep = np.array([i for i, c in enumerate(self.panel.coins) if c != coin])
        smaller = Segment(self.name, self.panel.columns(keep), self.first, self.benchmark_paths)
        smaller.__dict__.update(stress=self.stress[:, keep], factors=self.factors)
        return smaller


class NotSealed(RuntimeError):
    pass


def require_sealed() -> None:
    db = store.connect(MARKET_DB)
    rows = store.locked_rows(db)
    db.close()
    if rows or not VAULT_DB.exists():
        raise NotSealed("the locked slice must be in the vault, and only there, before anything is tested")


def development() -> list[Segment]:
    require_sealed()
    lock_start, lock_end = locked_range()
    start = day_ms(settings()["data"]["history_start"])
    end = day_ms(settings()["locked"]["development_end"])
    spans = [("before the locked slice", start, lock_start), ("after the locked slice", lock_end, end)]
    out = []
    for name, a, b in spans:
        panel = panels.build([MARKET_DB], a, b)
        if panel.alive.any(axis=1).mean() < 0.95:
            raise ValueError(f"the market history {name} is not complete")
        out.append(Segment(name, panel, 6, [MARKET_DB]))
    return out


def locked() -> Segment:
    """Only `gauntlet.research.judge` may call this. Includes warm-up bars from before the slice."""
    require_sealed()
    start, end = locked_range()
    warmup = settings()["engine"]["lookback_bars"]
    panel = panels.build([MARKET_DB, VAULT_DB], start - warmup * bar_ms(), end)
    return Segment("locked slice", panel, warmup, [MARKET_DB])
