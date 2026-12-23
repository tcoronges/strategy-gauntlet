"""Small hand-made markets for tests."""

import json

import numpy as np

from gauntlet.config import bar_ms, day_ms
from gauntlet.data.panel import Panel
from gauntlet.engine.costs import CostModel

FREE = CostModel(fee_bps=0, spread_at_1m=0, spread_power=0, impact_scale=0, impact_power=1, floor_bps=0)
START = day_ms("2025-01-01")


def make_panel(close, open_=None, high=None, low=None, funding=None, premium=None, volume=1e9, coins=None):
    close = np.asarray(close, dtype=float)
    if close.ndim == 1:
        close = close[:, None]
    bars, n = close.shape

    def column(x, default):
        return default if x is None else np.asarray(x, dtype=float).reshape(bars, n)

    open_ = column(open_, np.vstack([close[:1], close[:-1]]))
    high = column(high, np.fmax(open_, close))
    low = column(low, np.fmin(open_, close))
    zero = np.zeros((bars, n))
    names = coins or ("BTC", *(f"C{i}" for i in range(1, n)))
    volumes = np.where(np.isfinite(close), volume, np.nan)
    return Panel(
        START + np.arange(bars) * bar_ms(), open_, high, low, close, volumes,
        column(premium, zero), column(premium, zero), column(funding, zero), np.isfinite(close), tuple(names),
    )


def open_account(db, name="s", started=1_800_000_000_000, expected=()):
    row = (name, "trial", "code", "strategy", started, 300.0, 300.0, 300.0, started // 86_400_000, 300.0,
           "active", "", None, json.dumps({"trade_returns": list(expected)}))
    with db:
        db.execute(f"INSERT INTO accounts VALUES({','.join('?' * 14)})", row)
