"""What a trade costs. Used by the simulator; the paper trader uses real order books instead.

Slippage is fitted to recorded order books (`python -m gauntlet.engine.calibrate`) and errs high:
it uses a pessimistic quantile, and rises when the market has just been unusually volatile.
"""

import tomllib
from dataclasses import dataclass, replace

import numpy as np

from gauntlet.config import REPO, settings

STRESS_CAP = 5.0


@dataclass(frozen=True)
class CostModel:
    fee_bps: float
    spread_at_1m: float     # half spread in bps for a coin trading $1m a day
    spread_power: float     # how fast the spread shrinks as volume grows
    impact_scale: float     # bps paid for an order equal to 1% of daily volume
    impact_power: float
    floor_bps: float
    multiplier: float = 1.0

    def times(self, factor: float) -> "CostModel":
        return replace(self, multiplier=self.multiplier * factor)

    def rate(self, notional, day_volume, stress=1.0):
        """Cost as a fraction of notional for one side of a trade, fee included."""
        volume = np.maximum(day_volume, 1.0)
        spread = np.maximum(self.spread_at_1m * (volume / 1e6) ** -self.spread_power, self.floor_bps)
        impact = self.impact_scale * (np.abs(notional) / (0.01 * volume)) ** self.impact_power
        slippage = (spread + impact) * np.clip(stress, 1.0, STRESS_CAP)
        return self.multiplier * (self.fee_bps + slippage) / 1e4


def load() -> CostModel:
    fitted = tomllib.loads((REPO / "config" / "costs.toml").read_text())["slippage"]
    return CostModel(fee_bps=settings()["costs"]["taker_fee_bps"], **fitted)
