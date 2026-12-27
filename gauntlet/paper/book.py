"""Simulated market orders against a real order book."""

import math
import time
from dataclasses import dataclass

from gauntlet.config import settings


@dataclass
class Fill:
    units: float               # signed
    price: float
    mid: float
    age_ms: int
    partial: bool = False

    @property
    def usd(self) -> float:
        return abs(self.units) * self.price

    @property
    def slippage_bps(self) -> float:
        return math.copysign(1, self.units) * (self.price / self.mid - 1) * 1e4


@dataclass
class Refusal:
    reason: str
    age_ms: int = -1
    hopeless: bool = False     # the order itself is too small, so trying again cannot help


def round_down(units: float, decimals: int) -> float:
    """Round towards zero to the venue's lot size."""
    step = 10**decimals
    return math.copysign(math.floor(abs(units) * step + 1e-9) / step, units)


def fill(
    book: dict, units: float, decimals: int, day_volume: float, closing: bool, now_ms: int | None = None
) -> Fill | Refusal:
    """Fill a market order for `units` (signed) or explain why it cannot be filled.

    A book is refused if it is old, one-sided, too wide, or from a market nobody is trading. Only a
    fraction of the visible depth is taken, because others are after the same quotes.
    """
    cfg = settings()["paper"]
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    age = now_ms - book["time"]
    if abs(age) > cfg["max_quote_age_seconds"] * 1000:
        return Refusal(f"quote is {age / 1000:.1f} s old", age)
    bids, asks = book["levels"]
    if not bids or not asks:
        return Refusal("one side of the book is empty", age)
    bid, ask = float(bids[0]["px"]), float(asks[0]["px"])
    mid = (bid + ask) / 2
    if not 0 < bid < ask:
        return Refusal("crossed book", age)
    if day_volume < cfg["min_day_volume_usd"] and not closing:
        return Refusal(f"dead market: ${day_volume:,.0f} traded in 24 hours", age)
    if (ask - bid) / mid * 1e4 > cfg["max_spread_bps"] and not closing:
        return Refusal(f"spread is {(ask - bid) / mid * 1e4:.0f} bps", age)

    levels = asks if units > 0 else bids
    depth = sum(float(x["sz"]) for x in levels)
    wanted = round(units, decimals)  # to the nearest lot: a coin's lot can be worth several dollars
    size = round_down(math.copysign(min(abs(wanted), depth * cfg["max_depth_fraction"]), units), decimals)
    minimum = settings()["costs"]["min_order_usd"]
    if size == 0:
        return Refusal("order is smaller than one lot or than the depth allows", age, hopeless=wanted == 0)
    whole_position = closing and size == wanted
    if abs(size) * mid < minimum and not whole_position:
        too_small = abs(wanted) * mid < minimum and not closing
        return Refusal("order is below the venue's minimum", age, hopeless=too_small)
    left, paid = abs(size), 0.0
    for level in levels:
        take = min(left, float(level["sz"]))
        paid += take * float(level["px"])
        left -= take
        if left <= 1e-12:
            break
    return Fill(size, paid / abs(size), mid, age, partial=abs(size) < abs(wanted))
