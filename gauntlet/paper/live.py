"""Fresh market data for the paper trader."""

import time
from dataclasses import dataclass

from gauntlet import config
from gauntlet.config import HOUR_MS, bar_ms, settings
from gauntlet.data import panel as panels
from gauntlet.data import store
from gauntlet.data.backfill import update_candles, update_funding
from gauntlet.data.client import Hyperliquid
from gauntlet.data.vault import is_sealed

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
        {u["name"]: u["szDecimals"] for u, _ in rows},
        {u["name"] for u in universe if u.get("isDelisted")},
    )


def refresh_history(api: Hyperliquid, coins: list[str]) -> None:
    """Fetch the bars and funding settled since the last refresh."""
    db = store.connect()
    sealed = is_sealed()
    for coin in coins:
        update_funding(db, api, coin, int(time.time() * 1000), sealed)
        update_candles(db, api, coin, "4h", int(time.time() * 1000), sealed)
    db.close()


def recent_panel(last_bar: int, live_coins: list[str]) -> panels.Panel:
    """The history a strategy sees when bar `last_bar` has just closed."""
    lookback = settings()["engine"]["lookback_bars"]
    end = last_bar + bar_ms()
    panel = panels.build([config.MARKET_DB], end - lookback * bar_ms(), end)
    known = [c for c in live_coins if c in panel.coins]
    ready = sum(bool(panel.close[-1, panel.coins.index(c)] > 0) for c in known)
    if ready < MIN_COVERAGE * len(live_coins):
        raise IncompleteData(f"only {ready} of {len(live_coins)} coins have data for the last bar")
    return panel


def funding_records(api: Hyperliquid, coin: str, since: int, now: int) -> list[tuple[int, float]]:
    rows = api.funding(coin, since + 1, now)
    return [(round(r["time"] / HOUR_MS) * HOUR_MS, float(r["fundingRate"])) for r in rows]
