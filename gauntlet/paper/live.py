"""Fresh market data for the paper trader."""

import time
from dataclasses import dataclass

import numpy as np

from gauntlet import config
from gauntlet.config import HOUR_MS, bar_ms, settings
from gauntlet.data import panel as panels
from gauntlet.data import store
from gauntlet.data.backfill import update_candles, update_funding
from gauntlet.data.client import ApiError, Hyperliquid

MIN_COVERAGE = 0.8  # share of live coins that must have a complete last bar


class IncompleteData(RuntimeError):
    pass


@dataclass
class Snapshot:
    """The state of every market at one moment."""

    t: int
    mark: dict[str, float]
    oracle: dict[str, float]
    day_volume: dict[str, float]
    decimals: dict[str, int]
    funding: dict[str, float]
    delisted: set[str]

    @property
    def live(self) -> list[str]:
        return [c for c in self.mark if c not in self.delisted]


def snapshot(api: Hyperliquid) -> Snapshot:
    universe, contexts = api.contexts()
    rows = [(u, c) for u, c in zip(universe, contexts, strict=True) if c.get("markPx")]
    return Snapshot(
        int(time.time() * 1000),
        {u["name"]: float(c["markPx"]) for u, c in rows},
        {u["name"]: float(c["oraclePx"]) for u, c in rows},
        {u["name"]: float(c["dayNtlVlm"]) for u, c in rows},
        {u["name"]: u["szDecimals"] for u in universe},
        {u["name"]: float(c.get("funding") or 0.0) for u, c in rows},
        {u["name"] for u in universe if u.get("isDelisted")},
    )


def refresh_history(api: Hyperliquid, coins: list[str], deadline: float) -> list[str]:
    """Fetch newly settled bars and funding, one coin at a time. Returns the coins still to do.

    The rate limit makes a full refresh take minutes, so the caller works through it in slices and
    keeps marking positions and enforcing kill rules in between. `deadline` is on the monotonic clock. A
    coin that cannot be fetched is skipped; `recent_panel` refuses to go on if too many are missing.
    """
    db = store.connect()
    left = list(coins)
    while left and time.monotonic() < deadline:
        coin = left.pop(0)
        try:
            update_funding(db, api, coin, int(time.time() * 1000))
            update_candles(db, api, coin, "4h", int(time.time() * 1000))
        except ApiError as e:
            print(f"no history for {coin}: {e}", flush=True)
    db.close()
    return left


def recent_panel(last_bar: int, live_coins: list[str]) -> panels.Panel:
    """The history a strategy sees when bar `last_bar` has just closed."""
    lookback = settings()["engine"]["lookback_bars"]
    end = last_bar + bar_ms()
    panel = panels.build([config.MARKET_DB], end - lookback * bar_ms(), end)
    known = [c for c in live_coins if c in panel.coins]
    complete = np.isfinite(panel.close[-1]) & np.isfinite(panel.premium[-1])
    ready = sum(bool(complete[panel.coins.index(c)]) for c in known)
    if ready < MIN_COVERAGE * len(live_coins):
        raise IncompleteData(f"only {ready} of {len(live_coins)} coins have data for the last bar")
    return panel


def funding_records(
    api: Hyperliquid, coin: str, since: int, now: int, retries: int | None = None
) -> list[tuple[int, float]]:
    rows = api.funding(coin, since + 1, now, retries)
    return [(round(r["time"] / HOUR_MS) * HOUR_MS, float(r["fundingRate"])) for r in rows]
